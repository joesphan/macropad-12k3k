#!/usr/bin/env python3
"""Windows tray agent + key/macro editor for the 12-key / 3-knob macropad.

Why this app exists
-------------------
The pad's firmware cannot be asked which hardware layer is live. Its side
Layer button only switches an internal index that is invisible to the PC.
So the pad is programmed once with phantom F-key signals (all three hardware
layers identical), and this tray agent owns the three modes:

* the tray icon shows the current mode (and changes colour with it);
* hovering the icon shows a cheat sheet;
* clicking the icon cycles modes (Ctrl+Alt+Space does too);
* right-click opens the menu and the title/macro editor;
* the editor writes keymap.json and changes take effect immediately.

If the pad still has its native keymap (hardware-keymap.json), run the tray
menu item "Reprogram pad for modes (USB)…" or:

    python mpad.py apply signal-keymap.json

The side Layer button no longer changes modes; all three hardware layers are
flashed with the same signal map. Run `python mpad.py apply hardware-keymap.json`
to restore native hardware layers (the tray agent then has no effect).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import logging.handlers
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import tkinter as tk
from tkinter import messagebox, ttk

import mpad
import tray_actions
import tray_signals

ROOT = Path(__file__).resolve().parent
KEYMAP_PATH = ROOT / "keymap.json"
SIGNAL_KEYMAP_PATH = ROOT / "signal-keymap.json"
HARDWARE_KEYMAP_PATH = ROOT / "hardware-keymap.json"
STATE_PATH = ROOT / ".tray-state.json"
LOG_PATH = ROOT / "tray.log"
ICON_DIR = ROOT / ".tray-icons"

APP_NAME = "Macropad Tray"
APP_MUTEX = "Local\\MacropadTrayAgentV1"
HOTKEY_CYCLE_ID = 1
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20

LAYER_COLORS = {1: "#2f81f7", 2: "#17b3c6", 3: "#a855f7"}
LAYER_HEX = {1: "#2f81f7", 2: "#17b3c6", 3: "#a855f7"}
DEFAULT_LAYER_NAMES = {1: "Shortcuts", 2: "Media", 3: "Navigation"}

# Window / tray constants
WM_APP = 0x8000
WM_TRAY = WM_APP + 10
WM_UPDATE_TRAY = WM_APP + 11
WM_SHOW_SETTINGS = WM_APP + 12
WM_INPUT = 0x00FF
WM_HOTKEY = 0x0312
WM_CLOSE = 0x0010
WM_USER = 0x0400
NIN_SELECT = WM_USER + 0
NIN_KEYSELECT = WM_USER + 1
NIN_POPUPOPEN = WM_USER + 6
NIN_POPUPCLOSE = WM_USER + 7
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIM_SETVERSION = 0x00000004
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_SHOWTIP = 0x00000080
NIF_STATE = 0x00000008
NIS_HIDDEN = 0x00000001
NOTIFYICON_VERSION_4 = 4
RIDEV_INPUTSINK = 0x00000100
RIDI_DEVICENAME = 0x20000007
RID_INPUT = 0x10000003
RIM_TYPEKEYBOARD = 1
HWND_MESSAGE = None
SPI_GETWORKAREA = 0x0030

# ---------------------------------------------------------------------------
# Win32 bindings
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wt.USHORT),
        ("usUsage", wt.USHORT),
        ("dwFlags", wt.DWORD),
        ("hwndTarget", wt.HWND),
    ]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wt.DWORD),
        ("dwSize", wt.DWORD),
        ("hDevice", wt.HANDLE),
        ("wParam", wt.WPARAM),
    ]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [
        ("MakeCode", wt.USHORT),
        ("Flags", wt.USHORT),
        ("Reserved", wt.USHORT),
        ("VKey", wt.USHORT),
        ("Message", wt.UINT),
        ("ExtraInformation", wt.ULONG),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", wt.BYTE * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wt.HICON),
    ]


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wt.ATOM
user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
user32.GetRawInputData.restype = wt.UINT
user32.GetRawInputDeviceInfoW.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT)]
user32.GetRawInputDeviceInfoW.restype = wt.UINT
user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wt.UINT, wt.UINT]
user32.RegisterRawInputDevices.restype = wt.BOOL
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wt.BOOL
user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
user32.SystemParametersInfoW.restype = wt.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.DestroyIcon.argtypes = [wt.HICON]
user32.DestroyIcon.restype = wt.BOOL
user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
user32.MessageBoxW.restype = ctypes.c_int
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL
kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.GetLastError.restype = wt.DWORD
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE
gdi32.GetDeviceCaps.argtypes = [wt.HDC, ctypes.c_int]
gdi32.GetDeviceCaps.restype = ctypes.c_int
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]


def _cursor_pos() -> tuple[int, int]:
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def _work_area() -> tuple[int, int, int, int]:
    r = RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
        return r.left, r.top, r.right, r.bottom
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def _message_box(text: str, title: str = APP_NAME, flags: int = 0x40) -> None:
    user32.MessageBoxW(None, text, title, flags)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging(verbose: bool = False) -> None:
    handlers: list[logging.Handler] = []
    try:
        handlers.append(logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=512 * 1024, backupCount=1, encoding="utf-8"))
    except OSError:
        pass
    if verbose and sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers or [logging.NullHandler()],
    )
    # Verbose applies to our loggers only; PIL/Tk are far too chatty at DEBUG.
    logging.getLogger("macropad").setLevel(logging.DEBUG if verbose else logging.INFO)


log = logging.getLogger("macropad.tray")


# ---------------------------------------------------------------------------
# Keymap store
# ---------------------------------------------------------------------------

def _ensure_three_layers(cfg: dict) -> None:
    layers = cfg.setdefault("layers", [])
    if not isinstance(layers, list):
        raise mpad.MpadError("keymap.json: 'layers' must be an array")
    while len(layers) < 3:
        idx = len(layers) + 1
        layers.append({"name": DEFAULT_LAYER_NAMES.get(idx, f"Layer {idx}"), "bindings": {}})
    if len(layers) > 3:
        del layers[3:]
    for idx, layer in enumerate(layers, start=1):
        if not isinstance(layer, dict):
            raise mpad.MpadError(f"layer {idx} must be an object")
        layer.setdefault("name", DEFAULT_LAYER_NAMES.get(idx, f"Layer {idx}"))
        bindings = layer.setdefault("bindings", {})
        if not isinstance(bindings, dict):
            raise mpad.MpadError(f"layer {idx} 'bindings' must be an object")
        for control in tray_signals.CONTROL_ORDER:
            bindings.setdefault(control, "none")


class KeymapStore:
    def __init__(self, path: Path = KEYMAP_PATH):
        self.path = Path(path)
        self.cfg = mpad.load_config(self.path)
        _ensure_three_layers(self.cfg)
        self.normalized = self._normalize()

    def _normalize(self) -> list[dict]:
        layers = mpad.normalize_layers(self.cfg)
        out = []
        for layer in layers:
            out.append({
                "name": layer["name"],
                "bindings": dict(layer["bindings"]),
            })
        # _ensure_three_layers already guarantees three entries; fill holes.
        while len(out) < 3:
            out.append({"name": f"Layer {len(out) + 1}", "bindings": {}})
        return out[:3]

    def snapshot(self) -> list[dict]:
        return [dict(layer["bindings"]) for layer in self.normalized]

    def layer_name(self, index: int) -> str:
        return str(self.normalized[index - 1]["name"])

    def binding(self, layer_index: int, slot: int) -> dict:
        return self.normalized[layer_index - 1]["bindings"].get(slot, {"type": "none"})

    def set_binding(self, layer_index: int, control: str, binding: dict) -> None:
        """Validate, persist and apply a binding. Raises MpadError on failure."""
        control = control.lower()
        if control not in mpad.NAME_TO_SLOT:
            raise mpad.MpadError(f"unknown control {control!r}")
        json_value = mpad.binding_to_json(binding)
        if json_value is None:
            json_value = "none"
        layer_obj = self.cfg["layers"][layer_index - 1]
        old = layer_obj["bindings"].get(control)
        layer_obj["bindings"][control] = json_value
        try:
            new_norm = self._normalize()
        except Exception:
            layer_obj["bindings"][control] = old
            raise
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.cfg, fh, indent=2)
                fh.write("\n")
            os.replace(tmp, self.path)
        except OSError:
            layer_obj["bindings"][control] = old
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        self.normalized = new_norm

    def reload(self) -> None:
        cfg = mpad.load_config(self.path)
        _ensure_three_layers(cfg)
        normalized = self._normalize_from(cfg)
        self.cfg = cfg
        self.normalized = normalized

    def _normalize_from(self, cfg: dict) -> list[dict]:
        layers = mpad.normalize_layers(cfg)
        out = []
        for layer in layers[:3]:
            out.append({"name": layer["name"], "bindings": dict(layer["bindings"])})
        while len(out) < 3:
            idx = len(out) + 1
            out.append({"name": DEFAULT_LAYER_NAMES.get(idx, f"Layer {idx}"), "bindings": {}})
        return out


# ---------------------------------------------------------------------------
# Tray icon images
# ---------------------------------------------------------------------------

def _make_icons() -> dict[int, Path]:
    """Create color-coded multi-size .ico files for the three layers."""
    from PIL import Image, ImageDraw, ImageFont

    ICON_DIR.mkdir(exist_ok=True)
    font_paths = [
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
    ]
    font = None
    for fp in font_paths:
        if Path(fp).exists():
            try:
                font = ImageFont.truetype(fp, 165)
                break
            except OSError:
                pass
    result = {}
    for layer, color in LAYER_COLORS.items():
        size = 256
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((10, 10, size - 10, size - 10), fill=color, outline=(255, 255, 255, 255), width=14)
        text = str(layer)
        if font is not None:
            bbox = d.textbbox((0, 0), text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            d.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]), text, font=font, fill=(255, 255, 255, 255))
        else:
            d.text((110, 80), text, fill=(255, 255, 255, 255))
        path = ICON_DIR / f"layer{layer}.ico"
        img.save(path, format="ICO", sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (48, 48), (64, 64)])
        result[layer] = path
    return result


# ---------------------------------------------------------------------------
# Win32 tray + Raw Input + hotkey worker
# ---------------------------------------------------------------------------

class WinTray(threading.Thread):
    """Dedicated Win32 message-loop thread: tray icon, Raw Input, hotkey."""

    def __init__(self, app: "TrayApp"):
        super().__init__(name="macropad-tray-win32", daemon=True)
        self.app = app
        self.hwnd: Optional[int] = None
        self._wndproc_cb = None
        self._icons: dict[int, int] = {}
        self._icon_paths: dict[int, Path] = {}
        self._added = False
        self._device_cache: dict[int, bool] = {}
        self._ready = threading.Event()
        self._hwnd_lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------

    def run(self) -> None:
        try:
            self._run()
        except Exception:
            log.exception("WinTray thread crashed")
            self.app.post_ui(("worker_error", "The tray thread stopped unexpectedly. See tray.log."))

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        self._icon_paths = _make_icons()
        for layer, path in self._icon_paths.items():
            icon = user32.LoadImageW(None, str(path), 1, 0, 0, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
            if icon:
                self._icons[layer] = int(icon)
        self._wndproc_cb = WNDPROC(self._wndproc)
        cls = WNDCLASSEXW()
        cls.cbSize = ctypes.sizeof(WNDCLASSEXW)
        cls.lpfnWndProc = self._wndproc_cb
        cls.hInstance = hinst
        cls.lpszClassName = "MacropadTrayHiddenWndV1"
        atom = user32.RegisterClassExW(ctypes.byref(cls))
        if not atom:
            log.error("RegisterClassExW failed: %s", ctypes.get_last_error())
            return
        hwnd = user32.CreateWindowExW(
            0, "MacropadTrayHiddenWndV1", "MacropadTrayHiddenWnd", 0, 0, 0, 0, 0,
            None, None, hinst, None,
        )
        if not hwnd:
            log.error("CreateWindowExW failed: %s", ctypes.get_last_error())
            return
        self.hwnd = int(hwnd)
        self._create_tray()
        self._register_raw_input()
        self._register_hotkey()
        self._ready.set()
        self._update_tray()
        self.app.post_ui(("worker_ready",))
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._remove_tray()
        log.info("tray worker loop ended")

    def wait_ready(self, timeout: float = 3.0) -> bool:
        return self._ready.wait(timeout)

    def notify_tray(self) -> None:
        hwnd = self.hwnd
        if hwnd:
            user32.PostMessageW(hwnd, WM_UPDATE_TRAY, 0, 0)

    def request_close(self) -> None:
        hwnd = self.hwnd
        if hwnd:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

    # -- tray icon ---------------------------------------------------------

    def _tip_text(self) -> str:
        layer = self.app.layer
        name = self.app.layer_name(layer)
        text = f"Macropad · Layer {layer}: {name} — click: next layer, right-click: menu"
        return text[:127]

    def _make_nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        return nid

    def _create_tray(self) -> None:
        nid = self._make_nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icons.get(self.app.layer) or self._icons.get(1)
        nid.szTip = self._tip_text()
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            log.error("Shell_NotifyIconW(NIM_ADD) failed: %s", ctypes.get_last_error())
            return
        self._added = True
        nid.uVersion = NOTIFYICON_VERSION_4
        if not shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(nid)):
            log.warning("Shell_NotifyIconW(NIM_SETVERSION 4) failed: %s", ctypes.get_last_error())
        # New tray icons are often parked in the Windows 11 overflow ("^").
        # Ask the shell to clear NIS_HIDDEN; shells that ignore this still
        # allow the user to drag the icon onto the taskbar once.
        state_nid = self._make_nid()
        state_nid.uFlags = NIF_STATE
        state_nid.dwState = 0
        state_nid.dwStateMask = NIS_HIDDEN
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(state_nid))

    def _update_tray(self) -> None:
        if not self._added:
            return
        nid = self._make_nid()
        nid.uFlags = NIF_ICON | NIF_TIP | NIF_SHOWTIP
        nid.hIcon = self._icons.get(self.app.layer) or self._icons.get(1)
        nid.szTip = self._tip_text()
        if not shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)):
            log.warning("Shell_NotifyIconW(NIM_MODIFY) failed: %s", ctypes.get_last_error())

    def _remove_tray(self) -> None:
        if self._added:
            nid = self._make_nid()
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            self._added = False
        for icon in self._icons.values():
            if icon:
                user32.DestroyIcon(icon)
        self._icons.clear()

    # -- raw input / hotkey ------------------------------------------------

    def _register_raw_input(self) -> None:
        rid = RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, self.hwnd)
        ok = user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE))
        if not ok:
            log.error("RegisterRawInputDevices failed: %s", ctypes.get_last_error())
        else:
            log.info("Raw Input keyboard listener registered")

    def _register_hotkey(self) -> None:
        ok = user32.RegisterHotKey(self.hwnd, HOTKEY_CYCLE_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE)
        if not ok:
            log.warning("RegisterHotKey Ctrl+Alt+Space failed: %s", ctypes.get_last_error())
        else:
            log.info("Global hotkey Ctrl+Alt+Space registered")

    def _device_name(self, hdevice: int) -> str:
        size = wt.UINT(0)
        user32.GetRawInputDeviceInfoW(hdevice, RIDI_DEVICENAME, None, ctypes.byref(size))
        if not size.value:
            return ""
        buf = ctypes.create_unicode_buffer(size.value + 1)
        user32.GetRawInputDeviceInfoW(hdevice, RIDI_DEVICENAME, buf, ctypes.byref(size))
        return buf.value

    def _is_pad_device(self, hdevice: int) -> bool:
        cached = self._device_cache.get(hdevice)
        if cached is not None:
            return cached
        name = self._device_name(hdevice).lower()
        is_pad = ("vid_1189&pid_8840" in name) or ("05ac" in name and "022c" in name)
        self._device_cache[hdevice] = is_pad
        return is_pad

    def _on_raw_input(self, lparam: int) -> None:
        size = wt.UINT(0)
        header_size = ctypes.sizeof(RAWINPUTHEADER)
        user32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(size), header_size)
        if not size.value:
            return
        buf = ctypes.create_string_buffer(size.value)
        copied = user32.GetRawInputData(lparam, RID_INPUT, buf, ctypes.byref(size), header_size)
        if not copied or copied == 0xFFFFFFFF:
            return
        header = ctypes.cast(buf, ctypes.POINTER(RAWINPUTHEADER)).contents
        if header.dwType != RIM_TYPEKEYBOARD:
            return
        if not self._is_pad_device(int(header.hDevice or 0)):
            return
        kb = ctypes.cast(ctypes.byref(buf, ctypes.sizeof(RAWINPUTHEADER)),
                         ctypes.POINTER(RAWKEYBOARD)).contents
        # RI_KEY_BREAK (0x01) marks a key-up. Auto-repeat arrives as more downs.
        down = (kb.Flags & 0x01) == 0
        self.app.on_raw_vk(int(kb.VKey), down)

    # -- message handler ---------------------------------------------------

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_INPUT:
                self._on_raw_input(lparam)
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
            if msg == WM_TRAY:
                self._on_tray_callback(lparam)
                return 0
            if msg == WM_UPDATE_TRAY:
                self._update_tray()
                return 0
            if msg == WM_HOTKEY:
                if int(wparam) == HOTKEY_CYCLE_ID:
                    self.app.post_ui(("cycle",))
                return 0
            if msg == WM_SHOW_SETTINGS:
                self.app.post_ui(("open_settings",))
                return 0
            if msg == WM_CLOSE:
                user32.UnregisterHotKey(hwnd, HOTKEY_CYCLE_ID)
                self._remove_tray()
                user32.PostQuitMessage(0)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("window procedure error")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_tray_callback(self, lparam: int) -> None:
        event = int(lparam) & 0xFFFF
        log.debug("tray callback event %#x", event)
        if event in (WM_LBUTTONUP, NIN_SELECT, NIN_KEYSELECT):
            self.app.post_ui(("cycle",))
        elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
            x, y = _cursor_pos()
            self.app.post_ui(("menu", x, y))
        elif event == NIN_POPUPOPEN:
            self.app.post_ui(("hover_show",))
        elif event == NIN_POPUPCLOSE:
            self.app.post_ui(("hover_hide",))


# ---------------------------------------------------------------------------
# Cheat sheet popup (Tk main thread)
# ---------------------------------------------------------------------------

class CheatSheet:
    def __init__(self, app: "TrayApp"):
        self.app = app
        self.win: Optional[tk.Toplevel] = None
        self._hide_job = None
        self._visible = False

    def _build(self, layer: int) -> None:
        app = self.app
        color = LAYER_COLORS.get(layer, "#6b7280")
        win = self.win
        assert win is not None
        for child in win.winfo_children():
            child.destroy()
        win.configure(bg="#12161a")

        header = tk.Frame(win, bg=color, padx=14, pady=8)
        header.pack(fill="x")
        tk.Label(header, text=f"Layer {layer} — {app.layer_name(layer)}", bg=color, fg="white",
                 font=("Segoe UI", 12, "bold")).pack(side="left")
        tk.Label(header, text="click tray: next layer  ·  Ctrl+Alt+Space", bg=color, fg="white",
                 font=("Segoe UI", 8)).pack(side="right")

        body = tk.Frame(win, bg="#12161a", padx=12, pady=10)
        body.pack(fill="both", expand=True)

        grid = tk.Frame(body, bg="#12161a")
        grid.pack(anchor="w")
        mapping = app.mapping[layer - 1]
        for i in range(1, 13):
            r, c = divmod(i - 1, 4)
            cell = tk.Frame(grid, bg="#1e252c", padx=8, pady=5)
            cell.grid(row=r, column=c, padx=3, pady=3, sticky="nsew")
            binding = mapping.get(i, {"type": "none"})
            tk.Label(cell, text=f"K{i}", bg="#1e252c", fg="#8b98a5",
                     font=("Segoe UI", 7, "bold"), anchor="w").pack(fill="x")
            tk.Label(cell, text=tray_actions.pretty_binding(binding), bg="#1e252c", fg="#f3f6f9",
                     font=("Segoe UI", 9, "bold"), anchor="w", justify="left", wraplength=128).pack(fill="x")
        for c in range(4):
            grid.columnconfigure(c, minsize=140, weight=1)

        knob_frame = tk.Frame(body, bg="#12161a", pady=8)
        knob_frame.pack(fill="x")
        for k in range(1, 4):
            row = tk.Frame(knob_frame, bg="#12161a")
            row.pack(fill="x", pady=1)
            tk.Label(row, text=f"Knob {k}{' (top)' if k == 1 else ''}", bg="#12161a", fg="#8b98a5",
                     font=("Segoe UI", 8, "bold"), width=11, anchor="w").pack(side="left")
            parts = []
            for action, label in (("ccw", "↺"), ("press", "●"), ("cw", "↻")):
                slot = mpad.NAME_TO_SLOT[f"knob{k}_{action}"]
                parts.append(f"{label} {tray_actions.pretty_binding(mapping.get(slot))}")
            tk.Label(row, text="    ".join(parts), bg="#12161a", fg="#e5eaef",
                     font=("Segoe UI", 8), anchor="w").pack(side="left")

        footer = tk.Frame(win, bg="#0f1316", padx=12, pady=6)
        footer.pack(fill="x")
        tk.Label(footer, text="Right-click tray: menu ·  Open Settings to reassign keys/macros",
                 bg="#0f1316", fg="#8b98a5", font=("Segoe UI", 8)).pack(side="left")

    def show(self, layer: int, auto_hide_ms: int = 15000) -> None:
        if self.win is None:
            self.win = tk.Toplevel(self.app.root)
            self.win.withdraw()
            self.win.overrideredirect(True)
            self.win.attributes("-topmost", True)
        self._build(layer)
        win = self.win
        win.deiconify()
        win.update_idletasks()
        left, top, right, bottom = _work_area()
        w = win.winfo_width()
        h = win.winfo_height()
        x = max(left, right - w - 12)
        y = max(top, bottom - h - 10)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.lift()
        self._visible = True
        if self._hide_job is not None:
            try:
                self.app.root.after_cancel(self._hide_job)
            except Exception:
                pass
        if auto_hide_ms:
            self._hide_job = self.app.root.after(auto_hide_ms, self.hide)

    def hide(self) -> None:
        self._visible = False
        if self._hide_job is not None:
            try:
                self.app.root.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None
        if self.win is not None:
            self.win.withdraw()


# ---------------------------------------------------------------------------
# Binding editor dialog
# ---------------------------------------------------------------------------

MEDIA_CHOICES = [
    ("Mute", "mute"),
    ("Volume up", "volume_up"),
    ("Volume down", "volume_down"),
    ("Play / Pause", "play_pause"),
    ("Next track", "next"),
    ("Previous track", "previous"),
    ("Stop", "stop"),
    ("Brightness up", "brightness_up"),
    ("Brightness down", "brightness_down"),
    ("Browser back", "browser_back"),
    ("Browser forward", "browser_forward"),
    ("Browser refresh", "browser_refresh"),
    ("Browser home", "browser_home"),
    ("Browser search", "browser_search"),
    ("Browser favourites", "browser_favorites"),
    ("Calculator", "calculator"),
    ("Email", "email"),
    ("Internet browser", "internet_browser"),
]
_MEDIA_NAME_BY_USAGE = {mpad.MEDIA_CODES[name]: name for _label, name in MEDIA_CHOICES}
_MEDIA_LABEL_BY_NAME = {name: label for label, name in MEDIA_CHOICES}

_MODIFIER_NAMES = ("ctrl", "shift", "alt", "win")
_MOUSE_BUTTONS = ("left", "right", "middle", "back", "forward")


def _tk_keysym_to_name(keysym: str) -> Optional[str]:
    """Map a Tk keysym (US layout) to a name mpad.parse_step understands."""
    special = {
        "Return": "enter", "Escape": "esc", "Tab": "tab", "BackSpace": "backspace",
        "ISO_Left_Tab": "tab",
        "Delete": "delete", "Insert": "insert", "Home": "home", "End": "end",
        "Prior": "pageup", "Next": "pagedown", "Left": "left", "Right": "right",
        "Up": "up", "Down": "down", "space": "space", "minus": "minus",
        "equal": "equal", "bracketleft": "leftbracket", "bracketright": "rightbracket",
        "backslash": "backslash", "semicolon": "semicolon", "apostrophe": "apostrophe",
        "grave": "grave", "comma": "comma", "period": "period", "slash": "slash",
        "Caps_Lock": "capslock", "Print": "printscreen", "Pause": "pause",
        "Menu": "menu", "KP_Decimal": "kpdecimal", "KP_Divide": "kpdivide",
        "KP_Multiply": "kpmultiply", "KP_Subtract": "kpsubtract", "KP_Add": "kpadd",
        "KP_Enter": "kpenter",
    }
    if keysym in special:
        return special[keysym]
    if len(keysym) == 1 and keysym.isalnum():
        return keysym.lower()
    if keysym.startswith("F") and keysym[1:].isdigit():
        n = int(keysym[1:])
        if 1 <= n <= 24:
            return f"f{n}"
    if keysym.startswith("KP_") and keysym[3:].isdigit():
        return "kp" + keysym[3:]
    return None


class BindingDialog:
    """Modal editor for one control binding."""

    def __init__(self, parent: tk.Misc, title: str, binding: dict):
        self.parent = parent
        self.result: Optional[dict] = None
        self._recording = False
        self._held_mods: set[str] = set()
        self.win = tk.Toplevel(parent)
        self.win.title(title)
        self.win.resizable(False, False)
        self.win.transient(parent.winfo_toplevel())
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.win.bind("<Escape>", lambda _e: self._cancel())

        frm = ttk.Frame(self.win, padding=12)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=title, font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(frm, text="Action type").grid(row=1, column=0, sticky="w", pady=3)
        self.kind_var = tk.StringVar()
        self.kind_box = ttk.Combobox(frm, textvariable=self.kind_var, state="readonly", width=30,
                                     values=["Shortcut", "Macro", "Media", "Mouse", "Text", "None"])
        self.kind_box.grid(row=1, column=1, sticky="ew", pady=3)
        self.kind_box.bind("<<ComboboxSelected>>", lambda _e: self._show_fields())

        self.fields = ttk.Frame(frm)
        self.fields.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=8)

        # Shortcut
        self.f_shortcut = ttk.Frame(self.fields)
        ttk.Label(self.f_shortcut, text="Shortcut").pack(anchor="w")
        row = ttk.Frame(self.f_shortcut); row.pack(fill="x", pady=2)
        self.shortcut_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.shortcut_var, width=28).pack(side="left", fill="x", expand=True)
        self.record_btn = ttk.Button(row, text="Record…", command=self._toggle_record, width=9)
        self.record_btn.pack(side="left", padx=(6, 0))
        ttk.Label(self.f_shortcut, text="e.g. ctrl+c, win+shift+s, ctrl+shift+esc",
                  foreground="#666").pack(anchor="w")

        # Macro
        self.f_macro = ttk.Frame(self.fields)
        ttk.Label(self.f_macro, text="Steps (comma-separated shortcuts)").pack(anchor="w")
        self.macro_var = tk.StringVar()
        ttk.Entry(self.f_macro, textvariable=self.macro_var, width=38).pack(fill="x", pady=2)
        ttk.Label(self.f_macro, text="e.g. ctrl+a, backspace  —  up to 18 steps", foreground="#666").pack(anchor="w")
        row = ttk.Frame(self.f_macro); row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text="Delay between steps (ms)").pack(side="left")
        self.delay_var = tk.StringVar(value="0")
        ttk.Spinbox(row, from_=0, to=6000, increment=5, textvariable=self.delay_var, width=8).pack(side="left", padx=(6, 0))

        # Media
        self.f_media = ttk.Frame(self.fields)
        ttk.Label(self.f_media, text="Media action").pack(anchor="w")
        self.media_var = tk.StringVar()
        self.media_box = ttk.Combobox(self.f_media, textvariable=self.media_var, state="readonly", width=38,
                                      values=[label for label, _name in MEDIA_CHOICES])
        self.media_box.pack(fill="x", pady=2)
        ttk.Label(self.f_media, text="Brightness uses DDC/CI on external monitors.", foreground="#666").pack(anchor="w")

        # Mouse
        self.f_mouse = ttk.Frame(self.fields)
        row = ttk.Frame(self.f_mouse); row.pack(fill="x")
        ttk.Label(row, text="Action").pack(side="left")
        self.mouse_action_var = tk.StringVar(value="click")
        ttk.Combobox(row, textvariable=self.mouse_action_var, state="readonly", width=10,
                     values=["click", "wheel", "move", "drag"]).pack(side="left", padx=(6, 12))
        ttk.Label(row, text="Button").pack(side="left")
        self.mouse_button_var = tk.StringVar(value="left")
        ttk.Combobox(row, textvariable=self.mouse_button_var, state="readonly", width=8,
                     values=list(_MOUSE_BUTTONS)).pack(side="left", padx=(6, 0))
        row2 = ttk.Frame(self.f_mouse); row2.pack(fill="x", pady=(6, 0))
        ttk.Label(row2, text="Wheel delta").pack(side="left")
        self.mouse_delta_var = tk.StringVar(value="3")
        ttk.Entry(row2, textvariable=self.mouse_delta_var, width=5).pack(side="left", padx=(4, 10))
        ttk.Label(row2, text="dx").pack(side="left")
        self.mouse_dx_var = tk.StringVar(value="0")
        ttk.Entry(row2, textvariable=self.mouse_dx_var, width=5).pack(side="left", padx=(4, 10))
        ttk.Label(row2, text="dy").pack(side="left")
        self.mouse_dy_var = tk.StringVar(value="0")
        ttk.Entry(row2, textvariable=self.mouse_dy_var, width=5).pack(side="left", padx=(4, 0))
        row3 = ttk.Frame(self.f_mouse); row3.pack(fill="x", pady=(6, 0))
        ttk.Label(row3, text="Modifiers (optional, e.g. ctrl,shift)").pack(side="left")
        self.mouse_mods_var = tk.StringVar()
        ttk.Entry(row3, textvariable=self.mouse_mods_var, width=14).pack(side="left", padx=(6, 0))

        # Text
        self.f_text = ttk.Frame(self.fields)
        ttk.Label(self.f_text, text="Text to type (US layout, max 18 characters)").pack(anchor="w")
        self.text_var = tk.StringVar()
        ttk.Entry(self.f_text, textvariable=self.text_var, width=38).pack(fill="x", pady=2)

        # None
        self.f_none = ttk.Frame(self.fields)
        ttk.Label(self.f_none, text="No action.").pack(anchor="w")

        self.error_var = tk.StringVar()
        ttk.Label(frm, textvariable=self.error_var, foreground="#b00020", wraplength=360).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(0, 6))

        btns = ttk.Frame(frm)
        btns.grid(row=4, column=0, columnspan=2, sticky="e")
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side="right")
        ttk.Button(btns, text="OK", command=self._ok).pack(side="right", padx=(0, 6))
        self.win.bind("<Return>", self._on_return)
        self.win.bind("<KeyPress>", self._on_key_press, add="+")
        self.win.bind("<KeyRelease>", self._on_key_release, add="+")

        self._load_binding(binding)
        self._show_fields()
        self.win.deiconify()
        self.win.grab_set()
        self.win.wait_window(self.win)

    # -- load / show fields -------------------------------------------------

    def _set_kind(self, kind: str) -> None:
        self.kind_var.set(kind)

    def _load_binding(self, b: dict) -> None:
        typ = b.get("type", "none")
        if typ == "none":
            self._set_kind("None")
            return
        if typ == "key":
            steps = b.get("steps", [])
            delay = b.get("delay_ms", 0)
            if len(steps) == 1 and not delay:
                self._set_kind("Shortcut")
                self.shortcut_var.set(mpad.binding_to_json(b) if isinstance(mpad.binding_to_json(b), str) else "")
            else:
                self._set_kind("Macro")
                # Use the canonical tokenizer spelling, not the pretty label.
                self.macro_var.set(", ".join(mpad.step_label(m, c) for m, c in steps))
                self.delay_var.set(str(delay))
            return
        if typ == "media":
            usage = b.get("usage")
            name = _MEDIA_NAME_BY_USAGE.get(usage)
            self._set_kind("Media")
            self.media_var.set(_MEDIA_LABEL_BY_NAME.get(name, MEDIA_CHOICES[0][0]))
            return
        if typ == "mouse":
            self._set_kind("Mouse")
            action = b.get("action", "click")
            self.mouse_action_var.set("drag" if action == "move" and b.get("buttons") else action)
            buttons = b.get("buttons", 1)
            names = [name for bit, (name, *_rest) in tray_actions.MOUSE_BUTTONS.items() if buttons & bit]
            if names and len(names) == 1:
                self.mouse_button_var.set(names[0])
            self.mouse_delta_var.set(str(b.get("delta", 3)))
            self.mouse_dx_var.set(str(b.get("dx", 0)))
            self.mouse_dy_var.set(str(b.get("dy", 0)))
            mods = [name for bit, name in ((1, "ctrl"), (2, "shift"), (4, "alt"), (8, "win")) if b.get("mods", 0) & bit]
            self.mouse_mods_var.set(",".join(mods))
            return
        # Unknown/raw: show as None but don't overwrite until OK.
        self._set_kind("None")

    def _show_fields(self) -> None:
        for frame in (self.f_shortcut, self.f_macro, self.f_media, self.f_mouse, self.f_text, self.f_none):
            frame.pack_forget()
        kind = self.kind_var.get()
        frame = {
            "Shortcut": self.f_shortcut,
            "Macro": self.f_macro,
            "Media": self.f_media,
            "Mouse": self.f_mouse,
            "Text": self.f_text,
            "None": self.f_none,
        }.get(kind)
        if frame is not None:
            frame.pack(fill="x")
        if not self._recording:
            self.record_btn.configure(text="Record…")
        self.error_var.set("")

    # -- keyboard recording -------------------------------------------------

    def _toggle_record(self) -> None:
        if self.kind_var.get() != "Shortcut":
            return
        self._recording = not self._recording
        self._held_mods.clear()
        self.record_btn.configure(text="Press keys… (Esc stops)" if self._recording else "Record…")
        if self._recording:
            self.shortcut_var.set("")
            self.win.focus_force()

    def _on_key_press(self, event):
        if not self._recording:
            return
        ks = event.keysym
        if ks == "Escape":
            self._recording = False
            self._held_mods.clear()
            self.record_btn.configure(text="Record…")
            return
        mod_map = {"Control_L": "ctrl", "Control_R": "rctrl", "Shift_L": "shift", "Shift_R": "rshift",
                   "Alt_L": "alt", "Alt_R": "ralt", "Win_L": "win", "Win_R": "rwin",
                   "Super_L": "win", "Super_R": "rwin"}
        if ks in mod_map:
            self._held_mods.add(mod_map[ks])
            return
        name = _tk_keysym_to_name(ks)
        if name is None:
            return
        order = ["ctrl", "shift", "alt", "win", "rctrl", "rshift", "ralt", "rwin"]
        mods = [m for m in order if m in self._held_mods]
        self.shortcut_var.set("+".join(mods + [name]))
        self._recording = False
        self._held_mods.clear()
        self.record_btn.configure(text="Record…")

    def _on_key_release(self, event):
        mod_map = {"Control_L": "ctrl", "Control_R": "rctrl", "Shift_L": "shift", "Shift_R": "rshift",
                   "Alt_L": "alt", "Alt_R": "ralt", "Win_L": "win", "Win_R": "rwin",
                   "Super_L": "win", "Super_R": "rwin"}
        self._held_mods.discard(mod_map.get(event.keysym, ""))

    # -- validation / ok ----------------------------------------------------

    def _build_binding(self) -> dict:
        kind = self.kind_var.get()
        if kind == "None":
            return mpad.normalize_binding(None)
        if kind == "Shortcut":
            value = self.shortcut_var.get().strip()
            if self._recording:
                raise ValueError("finish recording or press Esc to cancel recording")
            return mpad.normalize_binding(value)
        if kind == "Macro":
            raw = self.macro_var.get().strip()
            if not raw:
                raise ValueError("macro needs at least one step")
            steps = [part.strip() for part in raw.split(",") if part.strip()]
            if len(steps) > mpad.MAX_STEPS:
                raise ValueError(f"a macro can have at most {mpad.MAX_STEPS} steps")
            try:
                delay = int(self.delay_var.get().strip() or "0")
            except ValueError as exc:
                raise ValueError("delay must be an integer") from exc
            return mpad.normalize_binding({"type": "key", "keys": steps, "delay_ms": delay})
        if kind == "Media":
            label = self.media_var.get()
            name = None
            for _label, _name in MEDIA_CHOICES:
                if _label == label:
                    name = _name
                    break
            if name is None:
                raise ValueError("choose a media action")
            return mpad.normalize_binding(f"media:{name}")
        if kind == "Mouse":
            action = self.mouse_action_var.get()
            mods = self.mouse_mods_var.get().strip()
            mods_value = mods if mods else None
            if action == "click":
                return mpad.normalize_binding({"type": "mouse", "action": "click",
                                               "button": self.mouse_button_var.get(), "mods": mods_value})
            if action == "wheel":
                try:
                    delta = int(self.mouse_delta_var.get().strip())
                except ValueError as exc:
                    raise ValueError("wheel delta must be an integer") from exc
                return mpad.normalize_binding({"type": "mouse", "action": "wheel",
                                               "delta": delta, "mods": mods_value})
            try:
                dx = int(self.mouse_dx_var.get().strip())
                dy = int(self.mouse_dy_var.get().strip())
            except ValueError as exc:
                raise ValueError("dx and dy must be integers") from exc
            value = {"type": "mouse", "action": "move", "dx": dx, "dy": dy, "mods": mods_value}
            if action == "drag":
                value["button"] = self.mouse_button_var.get()
            return mpad.normalize_binding(value)
        if kind == "Text":
            return mpad.normalize_binding("text:" + self.text_var.get())
        raise ValueError(f"unknown action type {kind!r}")

    def _ok(self) -> None:
        try:
            binding = self._build_binding()
        except (ValueError, mpad.MpadError) as exc:
            self.error_var.set(str(exc))
            return
        self.result = binding
        self._close()

    def _on_return(self, _event):
        if not self._recording:
            self._ok()
            return "break"

    def _cancel(self) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        try:
            self.win.grab_release()
        except Exception:
            pass
        self.win.destroy()


# ---------------------------------------------------------------------------
# Settings window
# ---------------------------------------------------------------------------

class SettingsWindow:
    def __init__(self, app: "TrayApp"):
        self.app = app
        self.edit_layer = app.layer
        self.win = tk.Toplevel(app.root)
        self.win.title(f"{APP_NAME} — Settings")
        self.win.geometry("1000x620")
        self.win.minsize(900, 560)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._buttons: dict[str, tk.Button] = {}
        self._build()
        self.refresh()

    def _build(self) -> None:
        top = ttk.Frame(self.win, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="Editing layer:").pack(side="left")
        self.layer_var = tk.IntVar(value=self.edit_layer)
        for i in (1, 2, 3):
            ttk.Radiobutton(top, text=str(i), value=i, variable=self.layer_var,
                            command=self._on_layer_change).pack(side="left", padx=(4, 0))
        self.layer_name_var = tk.StringVar()
        ttk.Label(top, textvariable=self.layer_name_var, font=("Segoe UI", 10, "bold")).pack(side="left", padx=(10, 0))
        self.use_now_btn = ttk.Button(top, text="Use this layer now", command=self._use_now)
        self.use_now_btn.pack(side="left", padx=(12, 0))
        self.active_var = tk.StringVar()
        ttk.Label(top, textvariable=self.active_var, foreground="#555").pack(side="right")

        outer = ttk.Frame(self.win, padding=(10, 0))
        outer.pack(fill="both", expand=True)

        keys_frame = ttk.LabelFrame(outer, text="Keys", padding=8)
        keys_frame.pack(fill="x")
        for i in range(1, 13):
            r, c = divmod(i - 1, 4)
            btn = tk.Button(keys_frame, text=f"K{i}", width=13, height=2, justify="left", anchor="w",
                            wraplength=180, relief="raised", bg="#f3f6f9", activebackground="#e3ecf7",
                            command=lambda i=i: self._edit(f"k{i}"))
            btn.grid(row=r, column=c, padx=3, pady=3, sticky="nsew")
            self._buttons[f"k{i}"] = btn
        for c in range(4):
            keys_frame.columnconfigure(c, weight=1)

        knobs_frame = ttk.LabelFrame(outer, text="Knobs", padding=8)
        knobs_frame.pack(fill="x", pady=(8, 0))
        ttk.Label(knobs_frame, text="Knob", width=12).grid(row=0, column=0, sticky="w")
        for c, title in enumerate(("CCW", "Press", "CW"), start=1):
            ttk.Label(knobs_frame, text=title).grid(row=0, column=c, sticky="w")
        for k in range(1, 4):
            ttk.Label(knobs_frame, text=f"Knob {k} ({'top' if k == 1 else 'middle' if k == 2 else 'bottom'})",
                      width=16).grid(row=k, column=0, sticky="w")
            for c, action in enumerate(("ccw", "press", "cw"), start=1):
                control = f"knob{k}_{action}"
                btn = tk.Button(knobs_frame, text=control, width=15, height=2, justify="left", anchor="w",
                                wraplength=200, bg="#f3f6f9", activebackground="#e3ecf7",
                                command=lambda control=control: self._edit(control))
                btn.grid(row=k, column=c, padx=3, pady=3, sticky="ew")
                self._buttons[control] = btn
        for c in (1, 2, 3):
            knobs_frame.columnconfigure(c, weight=1)

        info = ttk.Frame(self.win, padding=10)
        info.pack(fill="x", side="bottom")
        ttk.Label(info, text="Changes save to keymap.json and take effect immediately. "
                             "The pad must be programmed with the phantom-signal layer map.",
                  foreground="#555", wraplength=850).pack(side="left")
        ttk.Button(info, text="Close", command=self.close).pack(side="right")
        ttk.Button(info, text="Reload", command=self._reload).pack(side="right", padx=(0, 6))

    def _on_layer_change(self) -> None:
        self.edit_layer = int(self.layer_var.get())
        self.refresh()

    def _use_now(self) -> None:
        self.app.set_layer(self.edit_layer)
        self.refresh()

    def _reload(self) -> None:
        try:
            self.app.reload_keymap()
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not reload keymap.json:\n{exc}", parent=self.win)
            return
        self.refresh()

    def _slot(self, control: str) -> int:
        return mpad.NAME_TO_SLOT[control]

    def refresh(self) -> None:
        app = self.app
        self.edit_layer = int(self.layer_var.get())
        name = app.layer_name(self.edit_layer)
        self.layer_name_var.set(f"Layer {self.edit_layer} — {name}")
        self.active_var.set(f"Active mode: Layer {app.layer} ({app.layer_name(app.layer)})")
        for control, btn in self._buttons.items():
            slot = self._slot(control)
            binding = app.get_binding(self.edit_layer, slot)
            label = tray_actions.pretty_binding(binding)
            if control.startswith("k") and control[1:].isdigit():
                caption = f"K{control[1:]}"
            else:
                parts = control.split("_")
                caption = f"Knob {parts[0][4:]} {parts[1].upper()}"
            btn.configure(text=f"{caption}\n{label}")
        self.win.lift()

    def _edit(self, control: str) -> None:
        slot = self._slot(control)
        current = self.app.get_binding(self.edit_layer, slot)
        title = f"{control} — Layer {self.edit_layer} ({self.app.layer_name(self.edit_layer)})"
        dlg = BindingDialog(self.win, title, current)
        if dlg.result is None:
            return
        try:
            self.app.set_binding(self.edit_layer, control, dlg.result)
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not save {control}:\n{exc}", parent=self.win)
            return
        self.refresh()

    def close(self) -> None:
        self.win.destroy()


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------

class TrayApp:
    def __init__(self, store: KeymapStore, open_settings_on_ready: bool = False):
        self.store = store
        self._open_settings_on_ready = open_settings_on_ready
        self._lock = threading.Lock()
        self.layer = self._load_state_layer()
        self.mapping = self.store.snapshot()
        self.ui_queue: "queue.Queue[tuple]" = queue.Queue()
        self.action_queue: "queue.Queue[Optional[dict]]" = queue.Queue()
        self.executor = tray_actions.ActionExecutor()
        self.decoder = tray_signals.SignalDecoder()
        self.cheat: Optional[CheatSheet] = None
        self.settings: Optional[SettingsWindow] = None
        self.win_tray: Optional[WinTray] = None
        self._closing = False
        self._menu_layer_var: Optional[tk.IntVar] = None
        self._last_vk: Optional[int] = None
        self._last_vk_time = 0.0
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.report_callback_exception = self._tk_error
        self.cheat = CheatSheet(self)
        self._start_action_worker()
        self.win_tray = WinTray(self)
        self.win_tray.start()
        self.root.after(40, self._pump)

    # -- state -------------------------------------------------------------

    def _load_state_layer(self) -> int:
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            layer = int(data.get("layer", 1))
            if layer in (1, 2, 3):
                return layer
        except Exception:
            pass
        return 1

    def _save_state(self) -> None:
        try:
            tmp = STATE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps({"layer": self.layer}), encoding="utf-8")
            os.replace(tmp, STATE_PATH)
        except OSError:
            log.debug("could not save tray state", exc_info=True)

    def layer_name(self, index: int) -> str:
        return self.store.layer_name(index)

    def get_binding(self, layer: int, slot: int) -> dict:
        return self.store.binding(layer, slot)

    def set_binding(self, layer: int, control: str, binding: dict) -> None:
        self.store.set_binding(layer, control, binding)
        with self._lock:
            self.mapping = self.store.snapshot()
        if self.win_tray is not None:
            self.win_tray.notify_tray()
        if self.settings is not None and self.settings.win.winfo_exists():
            # Keep the settings window's active label fresh.
            try:
                self.settings.refresh()
            except tk.TclError:
                pass
        if self.cheat is not None and self.cheat._visible:
            self.cheat.show(self.layer, auto_hide_ms=6000)

    def reload_keymap(self) -> None:
        self.store.reload()
        with self._lock:
            self.mapping = self.store.snapshot()
        if self.settings is not None and self.settings.win.winfo_exists():
            self.settings.refresh()
        if self.cheat is not None and self.cheat._visible:
            self.cheat.show(self.layer, auto_hide_ms=6000)

    def set_layer(self, layer: int) -> None:
        layer = ((int(layer) - 1) % 3) + 1
        if layer == self.layer:
            return
        self.layer = layer
        self._save_state()
        if self.win_tray is not None:
            self.win_tray.notify_tray()
        if self.cheat is not None and self.cheat._visible:
            self.cheat.show(self.layer, auto_hide_ms=6000)
        if self.settings is not None and self.settings.win.winfo_exists():
            self.settings.refresh()

    def cycle_layer(self) -> None:
        self.set_layer(self.layer + 1)

    # -- input dispatch ----------------------------------------------------

    def on_raw_vk(self, vk: int, down: bool) -> None:
        if down:
            # If the pad is visible over both USB and Bluetooth the same HID
            # report can arrive twice. Keep genuine auto-repeat (>= ~30 ms)
            # while dropping same-frame duplicates.
            now = time.monotonic()
            if self._last_vk == vk and now - self._last_vk_time < 0.015:
                return
            self._last_vk = vk
            self._last_vk_time = now
        control = self.decoder.feed(vk, down)
        if control is None:
            return
        slot = mpad.NAME_TO_SLOT[control]
        with self._lock:
            layer = self.layer
            binding = self.mapping[layer - 1].get(slot)
        if binding and binding.get("type") != "none":
            self.action_queue.put(binding)
            log.debug("pad %s (L%d) -> %s", control, layer, tray_actions.pretty_binding(binding))
        else:
            log.debug("pad %s (L%d) -> unbound", control, layer)

    def _start_action_worker(self) -> None:
        def run() -> None:
            while True:
                binding = self.action_queue.get()
                if binding is None:
                    return
                try:
                    plan = tray_actions.compile_binding(binding)
                    self.executor.execute(plan)
                except Exception:
                    log.exception("failed to execute binding %r", binding)
        threading.Thread(target=run, name="macropad-actions", daemon=True).start()

    # -- UI plumbing -------------------------------------------------------

    def post_ui(self, event: tuple) -> None:
        self.ui_queue.put(event)

    def _tk_error(self, exc, val, tb) -> None:
        log.exception("Tk callback error", exc_info=(exc, val, tb))

    def _pump(self) -> None:
        try:
            while True:
                event = self.ui_queue.get_nowait()
                self._handle_ui(event)
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(40, self._pump)

    def _handle_ui(self, event: tuple) -> None:
        kind = event[0]
        if kind == "cycle":
            self.cycle_layer()
        elif kind == "menu":
            self.show_menu(event[1], event[2])
        elif kind == "hover_show":
            self.cheat.show(self.layer)
        elif kind == "hover_hide":
            self.cheat.hide()
        elif kind == "open_settings":
            self.open_settings()
        elif kind == "quit":
            self.quit()
        elif kind == "worker_ready":
            log.info("tray worker ready")
            if self._open_settings_on_ready:
                self._open_settings_on_ready = False
                self.open_settings()
        elif kind == "worker_error":
            self._notify_error(event[1])
        elif kind == "info":
            title, text = event[1], event[2]
            parent = self.settings.win if self.settings is not None and self.settings.win.winfo_exists() else self.root
            messagebox.showinfo(APP_NAME, text, parent=parent)
        elif kind == "error":
            self._notify_error(event[1])

    def _notify_error(self, text: str) -> None:
        log.error(text)
        parent = self.settings.win if self.settings is not None and self.settings.win.winfo_exists() else self.root
        messagebox.showerror(APP_NAME, text, parent=parent)

    def open_settings(self) -> None:
        if self.settings is not None:
            try:
                if self.settings.win.winfo_exists():
                    self.settings.win.deiconify()
                    self.settings.win.lift()
                    self.settings.win.focus_force()
                    self.settings.refresh()
                    return
            except tk.TclError:
                pass
        self.settings = SettingsWindow(self)

    def show_menu(self, x: int, y: int) -> None:
        self.cheat.hide()
        menu = tk.Menu(self.root, tearoff=0)
        if self._menu_layer_var is None:
            self._menu_layer_var = tk.IntVar(value=self.layer)
        self._menu_layer_var.set(self.layer)
        for i in (1, 2, 3):
            menu.add_radiobutton(
                label=f"Layer {i} — {self.layer_name(i)}",
                variable=self._menu_layer_var, value=i,
                command=lambda i=i: self.set_layer(i),
            )
        menu.add_separator()
        menu.add_command(label="Next layer (Ctrl+Alt+Space)", command=self.cycle_layer)
        menu.add_command(label="Show cheat sheet", command=lambda: self.cheat.show(self.layer, auto_hide_ms=8000))
        menu.add_command(label="Open settings…", command=self.open_settings)
        menu.add_command(label="Reprogram pad for modes (USB)…", command=self.flash_signals_async)
        menu.add_separator()
        startup_var = tk.BooleanVar(value=is_startup_enabled())
        self._menu_startup_var = startup_var
        menu.add_checkbutton(label="Start with Windows", variable=startup_var,
                             command=lambda: self._toggle_startup(startup_var.get()))
        menu.add_separator()
        menu.add_command(label="Quit", command=self.quit)
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _toggle_startup(self, enable: bool) -> None:
        try:
            set_startup(enable)
        except Exception as exc:
            self._notify_error(f"Could not update the Windows startup shortcut:\n{exc}")

    # -- flash signals -----------------------------------------------------

    def flash_signals_async(self) -> None:
        def worker() -> None:
            try:
                write_signal_keymap_file()
                cmd = [sys.executable, str(ROOT / "mpad.py"), "apply", str(SIGNAL_KEYMAP_PATH)]
                proc = subprocess.run(
                    cmd, cwd=str(ROOT), capture_output=True, text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                output = (proc.stdout or "") + (proc.stderr or "")
                if proc.returncode == 0:
                    self.post_ui(("info", "Pad programmed", output.strip()[-1200:] or "Signal layer map written."))
                else:
                    self.post_ui(("error", f"Pad programming failed (exit {proc.returncode}):\n{output.strip()[-1500:]}"))
            except Exception as exc:
                self.post_ui(("error", f"Pad programming failed:\n{exc}"))
        threading.Thread(target=worker, name="macropad-flash", daemon=True).start()

    # -- shutdown ----------------------------------------------------------

    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.cheat.hide()
        except Exception:
            pass
        try:
            if self.settings is not None:
                self.settings.close()
        except Exception:
            pass
        self.action_queue.put(None)
        if self.win_tray is not None:
            self.win_tray.request_close()
        self.root.after(120, self.root.destroy)

    def run(self) -> None:
        self.root.mainloop()


# ---------------------------------------------------------------------------
# Startup shortcut + signal keymap writers
# ---------------------------------------------------------------------------

def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Macropad Tray.lnk"


def is_startup_enabled() -> bool:
    return startup_shortcut_path().exists()


def set_startup(enable: bool) -> None:
    lnk = startup_shortcut_path()
    if not enable:
        if lnk.exists():
            lnk.unlink()
        return
    pyw = Path(sys.executable).with_name("pythonw.exe")
    if not pyw.exists():
        pyw = Path(sys.executable)
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut({_ps_quote(str(lnk))}); "
        f"$sc.TargetPath = {_ps_quote(str(pyw))}; "
        f"$sc.Arguments = {_ps_quote(chr(34) + str(ROOT / 'tray.py') + chr(34))}; "
        f"$sc.WorkingDirectory = {_ps_quote(str(ROOT))}; "
        "$sc.Description = 'Macropad Tray'; "
        "$sc.Save()"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", script],
        capture_output=True, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not lnk.exists():
        raise RuntimeError((proc.stderr or proc.stdout or "PowerShell failed").strip())


def write_signal_keymap_file() -> Path:
    cfg = tray_signals.build_signal_keymap()
    tmp = SIGNAL_KEYMAP_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, SIGNAL_KEYMAP_PATH)
    return SIGNAL_KEYMAP_PATH


def flash_signals_cli() -> int:
    write_signal_keymap_file()
    print(f"Wrote {SIGNAL_KEYMAP_PATH.name}; applying to pad...", flush=True)
    proc = subprocess.run([sys.executable, str(ROOT / "mpad.py"), "apply", str(SIGNAL_KEYMAP_PATH)], cwd=str(ROOT))
    return proc.returncode


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _acquire_single_instance():
    handle = kernel32.CreateMutexW(None, False, APP_MUTEX)
    if not handle:
        return None
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    open_settings_on_ready = "--settings" in argv
    if open_settings_on_ready:
        hwnd = user32.FindWindowW("MacropadTrayHiddenWndV1", "MacropadTrayHiddenWnd")
        if hwnd:
            user32.PostMessageW(hwnd, WM_SHOW_SETTINGS, 0, 0)
            return 0
    if "--flash-signals" in argv:
        write_signal_keymap_file()
        proc = subprocess.run([sys.executable, str(ROOT / "mpad.py"), "apply", str(SIGNAL_KEYMAP_PATH)], cwd=str(ROOT))
        return proc.returncode
    setup_logging(verbose="--debug" in argv)
    mutex = _acquire_single_instance()
    if mutex is None:
        _message_box("Macropad Tray is already running.")
        return 0
    try:
        store = KeymapStore()
    except Exception as exc:
        log.exception("could not load keymap")
        _message_box(f"Could not load keymap.json:\n{exc}", flags=0x10)
        return 1
    app = TrayApp(store, open_settings_on_ready=open_settings_on_ready)
    log.info("started; layer %s", app.layer)
    try:
        app.run()
    finally:
        log.info("exiting")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
