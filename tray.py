#!/usr/bin/env python3
"""Windows tray companion and key/macro editor for the 12-key / 3-knob macropad.

The pad itself owns the three hardware layers and its side Layer button; the
3 layer LED indicators and the RGB backlight (blue/cyan/purple) are the truth.
The firmware does not report the active layer to the PC, so the tray starts as
"?" and follows the hardware layer as soon as it sees a key / knob action.

The tray:
  * shows the last observed layer (coloured circle with its number);
  * shows a cheat sheet on hover, laid out like the physical pad (manual
    layout rotated 90 degrees counter-clockwise: 3 knobs over a 4x3 key grid);
  * opens Settings to reassign keys and knob actions. Edits are written to the
    pad over the USB config channel and saved to keymap.json;
  * can write the full keymap to the pad from the menu.

The pad is oriented like this:

    [Knob 1 small] [Knob 2 small] [Knob 3 BIG]
    [Key 1]        [Key 2]        [Key 3]
    [Key 4]        [Key 5]        [Key 6]
    [Key 7]        [Key 8]        [Key 9]
    [Key 10]       [Key 11]       [Key 12]

Firmware slot names follow the unrotated vendor manual; tray_layers.KEY_ROWS
maps positions to slot names.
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
import tray_layers

ROOT = Path(__file__).resolve().parent
KEYMAP_PATH = ROOT / "keymap.json"
LOG_PATH = ROOT / "tray.log"
ICON_DIR = ROOT / ".tray-icons"

APP_NAME = "Macropad Tray"
APP_MUTEX = "Local\\MacropadTrayAgentV1"

LAYER_COLORS = {1: "#2f81f7", 2: "#17b3c6", 3: "#a855f7"}
UNKNOWN_COLOR = "#7b8794"
DEFAULT_LAYER_NAMES = {1: "Shortcuts", 2: "Media", 3: "Navigation"}

# Window / tray constants
WM_APP = 0x8000
WM_TRAY = WM_APP + 10
WM_UPDATE_TRAY = WM_APP + 11
WM_SHOW_SETTINGS = WM_APP + 12
WM_INPUT = 0x00FF
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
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
NOTIFYICON_VERSION_4 = 4
MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
WM_NULL = 0x0000
MENU_SHOW_CHEAT = 1
MENU_SETTINGS = 2
MENU_WRITE_KEYMAP = 3
MENU_STARTUP = 4
MENU_QUIT = 5
RIDEV_INPUTSINK = 0x00000100
RIDI_DEVICENAME = 0x20000007
RID_INPUT = 0x10000003
RIM_TYPEKEYBOARD = 1
RIM_TYPEHID = 2
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101

SPI_GETWORKAREA = 0x0030
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20

# ---------------------------------------------------------------------------
# Win32 bindings
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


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
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.AppendMenuW.restype = wt.BOOL
user32.TrackPopupMenuEx.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p]
user32.TrackPopupMenuEx.restype = wt.UINT
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.DestroyMenu.restype = wt.BOOL
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL
kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE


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
    logging.getLogger("macropad").setLevel(logging.DEBUG if verbose else logging.INFO)


log = logging.getLogger("macropad.tray")


# ---------------------------------------------------------------------------
# Keymap store + device writes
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
        for control in mpad.NAME_TO_SLOT:
            bindings.setdefault(control, "none")


class KeymapStore:
    def __init__(self, path: Path = KEYMAP_PATH):
        self.path = Path(path)
        self.cfg = mpad.load_config(self.path)
        _ensure_three_layers(self.cfg)
        self.normalized = self._normalize()

    def _normalize(self) -> list[dict]:
        layers = mpad.normalize_layers(self.cfg)
        out = [{"name": layer["name"], "bindings": dict(layer["bindings"])} for layer in layers[:3]]
        while len(out) < 3:
            idx = len(out) + 1
            out.append({"name": DEFAULT_LAYER_NAMES.get(idx, f"Layer {idx}"), "bindings": {}})
        return out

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
        self.cfg = cfg
        self.normalized = self._normalize()


def write_binding_to_device(layer: int, control: str, binding: dict) -> None:
    """Write one binding to the pad over USB and verify it by reading back."""
    if control not in mpad.NAME_TO_SLOT:
        raise mpad.MpadError(f"unknown control {control!r}")
    slot = mpad.NAME_TO_SLOT[control]
    try:
        dev, keys, knobs = mpad._open_and_identify()
    except mpad.MpadError as exc:
        raise mpad.MpadError(
            "Connect the pad with the USB data cable to change bindings "
            "(the firmware has no config channel over Bluetooth).\n\n" + str(exc)
        ) from exc
    try:
        dev.write_binding(slot, layer, binding)
        time.sleep(0.12)
        try:
            raw = dev.read_layer(keys, knobs, layer)
        except mpad.MpadError as exc:
            raise mpad.MpadError(f"Binding was written, but read-back failed: {exc}") from exc
        got = mpad.decode_record(raw[slot])
        if binding.get("type") == "none":
            if got is not None:
                raise mpad.MpadError(f"Read-back mismatch for {control}: expected empty, got {got!r}")
        elif got is None or not mpad.binding_matches(binding, got):
            raise mpad.MpadError(
                f"Read-back mismatch for {control}: wanted {mpad.binding_to_json(binding)!r}, "
                f"got {mpad.binding_to_json(got) if got else None!r}"
            )
    finally:
        dev.close()


def write_full_keymap() -> str:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "mpad.py"), "apply", str(KEYMAP_PATH)],
        cwd=str(ROOT), capture_output=True, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        raise mpad.MpadError(f"mpad.py apply failed (exit {proc.returncode}):\n{output[-1800:]}")
    return output[-1800:]


# ---------------------------------------------------------------------------
# Tray icon images
# ---------------------------------------------------------------------------

def _make_icons() -> dict[int, Path]:
    from PIL import Image, ImageDraw, ImageFont

    ICON_DIR.mkdir(exist_ok=True)
    font = None
    for fp, size in (
        (r"C:\Windows\Fonts\segoeuib.ttf", 150),
        (r"C:\Windows\Fonts\arialbd.ttf", 150),
        (r"C:\Windows\Fonts\segoeui.ttf", 150),
    ):
        if Path(fp).exists():
            try:
                font = ImageFont.truetype(fp, size)
                break
            except OSError:
                pass
    specs = {0: ("?", UNKNOWN_COLOR)}
    for layer, color in LAYER_COLORS.items():
        specs[layer] = (str(layer), color)
    result = {}
    for layer, (text, color) in specs.items():
        size = 256
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((10, 10, size - 10, size - 10), fill=color, outline=(255, 255, 255, 255), width=14)
        if font is not None:
            bbox = d.textbbox((0, 0), text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            d.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]), text, font=font, fill=(255, 255, 255, 255))
        path = ICON_DIR / f"layer{layer}.ico"
        img.save(path, format="ICO", sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (48, 48), (64, 64)])
        result[layer] = path
    return result


# ---------------------------------------------------------------------------
# Win32 tray + Raw Input worker
# ---------------------------------------------------------------------------

class WinTray(threading.Thread):
    """Dedicated Win32 message-loop thread: tray icon and Raw Input."""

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

    def wait_ready(self, timeout: float = 3.0) -> bool:
        return self._ready.wait(timeout)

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
            icon = user32.LoadImageW(None, str(path), 1, 0, 0, 0x10)
            if icon:
                self._icons[layer] = int(icon)
        self._wndproc_cb = WNDPROC(self._wndproc)
        cls = WNDCLASSEXW()
        cls.cbSize = ctypes.sizeof(WNDCLASSEXW)
        cls.lpfnWndProc = self._wndproc_cb
        cls.hInstance = hinst
        cls.lpszClassName = "MacropadTrayHiddenWndV1"
        if not user32.RegisterClassExW(ctypes.byref(cls)):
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
        self._ready.set()
        self._update_tray()
        self.app.post_ui(("worker_ready",))
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._remove_tray()
        log.info("tray worker loop ended")

    def notify_tray(self) -> None:
        hwnd = self.hwnd
        if hwnd:
            user32.PostMessageW(hwnd, WM_UPDATE_TRAY, 0, 0)

    def request_close(self) -> None:
        hwnd = self.hwnd
        if hwnd:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

    def _tip_text(self) -> str:
        layer = self.app.layer
        if layer is None:
            return "Macropad · press any pad key to sync layer · click for cheat sheet"[:127]
        name = self.app.layer_name(layer)
        return f"Macropad · Layer {layer}: {name} (last pad key) · click: cheat sheet"[:127]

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
        nid.hIcon = self._icons.get(self.app.layer or 0, self._icons.get(0))
        nid.szTip = self._tip_text()
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            log.error("Shell_NotifyIconW(NIM_ADD) failed: %s", ctypes.get_last_error())
            return
        self._added = True
        nid.uVersion = NOTIFYICON_VERSION_4
        if not shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(nid)):
            log.warning("Shell_NotifyIconW(NIM_SETVERSION 4) failed: %s", ctypes.get_last_error())

    def _update_tray(self) -> None:
        if not self._added:
            return
        nid = self._make_nid()
        nid.uFlags = NIF_ICON | NIF_TIP | NIF_SHOWTIP
        nid.hIcon = self._icons.get(self.app.layer or 0, self._icons.get(0))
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

    def _register_raw_input(self) -> None:
        registrations = (
            ("keyboard", RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, self.hwnd)),
            ("consumer", RAWINPUTDEVICE(0x0C, 0x01, RIDEV_INPUTSINK, self.hwnd)),
        )
        for label, rid in registrations:
            ok = user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE))
            if not ok:
                log.warning("RegisterRawInputDevices(%s) failed: %s", label, ctypes.get_last_error())
            else:
                log.info("Raw Input %s listener registered", label)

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
        if not self._is_pad_device(int(header.hDevice or 0)):
            return
        raw = buf.raw
        if header.dwType == RIM_TYPEKEYBOARD:
            kb = ctypes.cast(ctypes.byref(buf, header_size), ctypes.POINTER(RAWKEYBOARD)).contents
            down = (kb.Flags & 0x01) == 0
            self.app.on_raw_key_vk(int(kb.VKey), down)
        elif header.dwType == RIM_TYPEHID:
            self._handle_consumer_report(raw)

    def _handle_consumer_report(self, raw: bytes) -> None:
        if len(raw) < 32:
            return
        size_hid = int.from_bytes(raw[24:28], "little")
        count = int.from_bytes(raw[28:32], "little")
        if not size_hid or not count:
            return
        base = 32
        for i in range(count):
            rep = raw[base + i * size_hid: base + (i + 1) * size_hid]
            if len(rep) >= 3:
                # Report ID + 16-bit consumer usage little-endian.
                usage = rep[1] | (rep[2] << 8)
            elif len(rep) == 2:
                usage = rep[0] | (rep[1] << 8)
            else:
                continue
            log.debug("consumer report %s -> usage 0x%04x", rep.hex(), usage)
            if usage:
                self.app.on_raw_consumer(usage)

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
            if msg == WM_SHOW_SETTINGS:
                self.app.post_ui(("open_settings",))
                return 0
            if msg == WM_CLOSE:
                self._remove_tray()
                user32.PostQuitMessage(0)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("window procedure error")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_context_menu(self, x: int, y: int) -> None:
        """Native Win32 popup menu; dismisses reliably when clicking away."""
        self.app.post_ui(("hover_hide",))
        startup_enabled = is_startup_enabled()
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            log.warning("CreatePopupMenu failed: %s", ctypes.get_last_error())
            return
        try:
            if self.app.layer is None:
                status = "Active layer: press a pad key to sync"
            else:
                status = f"Active layer: {self.app.layer} — {self.app.layer_name(self.app.layer)} (last pad key)"
            user32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, 0, status)
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, MENU_SHOW_CHEAT, "Show cheat sheet")
            user32.AppendMenuW(hmenu, MF_STRING, MENU_SETTINGS, "Open settings…")
            user32.AppendMenuW(hmenu, MF_STRING, MENU_WRITE_KEYMAP, "Write keymap.json to pad (USB)…")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING | (MF_CHECKED if startup_enabled else 0),
                               MENU_STARTUP, "Start with Windows")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, MENU_QUIT, "Quit")
            if not user32.SetForegroundWindow(self.hwnd):
                log.debug("SetForegroundWindow before menu failed: %s", ctypes.get_last_error())
            cmd = int(user32.TrackPopupMenuEx(
                hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD, int(x), int(y), self.hwnd, None))
            user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(hmenu)
        if cmd == MENU_SHOW_CHEAT:
            self.app.post_ui(("show_cheat",))
        elif cmd == MENU_SETTINGS:
            self.app.post_ui(("open_settings",))
        elif cmd == MENU_WRITE_KEYMAP:
            self.app.post_ui(("write_keymap",))
        elif cmd == MENU_STARTUP:
            self.app.post_ui(("toggle_startup", not startup_enabled))
        elif cmd == MENU_QUIT:
            self.app.post_ui(("quit",))

    def _on_tray_callback(self, lparam: int) -> None:
        event = int(lparam) & 0xFFFF
        log.debug("tray callback event %#x", event)
        if event in (WM_LBUTTONUP, NIN_SELECT, NIN_KEYSELECT):
            self.app.post_ui(("show_cheat",))
        elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
            x, y = _cursor_pos()
            self._show_context_menu(x, y)
        elif event == NIN_POPUPOPEN:
            self.app.post_ui(("hover_show",))
        elif event == NIN_POPUPCLOSE:
            self.app.post_ui(("hover_hide",))


# ---------------------------------------------------------------------------
# Cheat sheet popup (Tk main thread)
# ---------------------------------------------------------------------------

def _binding_for(mapping: dict, control: str) -> dict:
    return mapping.get(mpad.NAME_TO_SLOT[control], {"type": "none"})


class CheatSheet:
    def __init__(self, app: "TrayApp"):
        self.app = app
        self.win: Optional[tk.Toplevel] = None
        self._hide_job = None
        self._visible = False

    def _build_unknown(self, win: tk.Toplevel) -> None:
        header = tk.Frame(win, bg=UNKNOWN_COLOR, padx=14, pady=8)
        header.pack(fill="x")
        tk.Label(header, text="Layer not synced yet", bg=UNKNOWN_COLOR, fg="white",
                 font=("Segoe UI", 12, "bold")).pack(side="left")
        body = tk.Frame(win, bg="#12161a", padx=18, pady=18)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Press any key or turn a knob on the pad.\n"
                            "The tray will sync to the active hardware layer\n"
                            "and remember it until you use the pad again.",
                 bg="#12161a", fg="#e5eaef", font=("Segoe UI", 10), justify="left",
                 wraplength=420).pack(anchor="w")
        footer = tk.Frame(win, bg="#0f1316", padx=12, pady=6)
        footer.pack(fill="x")
        tk.Label(footer, text="The pad's own layer LEDs are the source of truth",
                 bg="#0f1316", fg="#8b98a5", font=("Segoe UI", 8)).pack(side="left")

    def _build(self, layer: Optional[int]) -> None:
        win = self.win
        assert win is not None
        for child in win.winfo_children():
            child.destroy()
        win.configure(bg="#12161a")
        if layer is None:
            self._build_unknown(win)
            return

        color = LAYER_COLORS.get(layer, UNKNOWN_COLOR)
        header = tk.Frame(win, bg=color, padx=14, pady=8)
        header.pack(fill="x")
        tk.Label(header, text=f"Layer {layer} — {self.app.layer_name(layer)}", bg=color, fg="white",
                 font=("Segoe UI", 12, "bold")).pack(side="left")
        tk.Label(header, text="pad Layer button changes the mode", bg=color, fg="white",
                 font=("Segoe UI", 8)).pack(side="right")

        body = tk.Frame(win, bg="#12161a", padx=12, pady=10)
        body.pack(fill="both", expand=True)
        mapping = self.app.mapping[layer - 1] if self.app.mapping else {}

        knobs = tk.Frame(body, bg="#12161a")
        knobs.pack(fill="x", pady=(0, 8))
        for c, (prefix, title, is_big, size) in enumerate(tray_layers.KNOBS):
            panel = tk.Frame(knobs, bg="#1e252c", padx=10 if not is_big else 16,
                             pady=6 if not is_big else 10)
            panel.grid(row=0, column=c, padx=3, sticky="nsew")
            tk.Label(panel, text=title, bg="#1e252c", fg="#8f9ba8",
                     font=("Segoe UI", 9 if not is_big else 11, "bold")).pack(anchor="w")
            for action in tray_layers.KNOB_ACTIONS:
                control = f"{prefix}_{action}"
                label = tray_actions.pretty_binding(_binding_for(mapping, control))
                glyph = tray_layers.KNOB_ACTION_GLYPH[action]
                tk.Label(panel, text=f"{glyph} {label}", bg="#1e252c", fg="#f3f6f9",
                         font=("Segoe UI", 8 if not is_big else 9), anchor="w",
                         justify="left", wraplength=150).pack(fill="x")
        for c in range(3):
            knobs.columnconfigure(c, weight=1, uniform="knobcols")

        grid = tk.Frame(body, bg="#12161a")
        grid.pack(anchor="center")
        for r, row in enumerate(tray_layers.KEY_ROWS):
            for c, control in enumerate(row):
                number = r * 3 + c + 1
                label = tray_actions.pretty_binding(_binding_for(mapping, control))
                cell = tk.Frame(grid, bg="#1e252c", padx=9, pady=5)
                cell.grid(row=r, column=c, padx=3, pady=3, sticky="nsew")
                tk.Label(cell, text=f"Key {number}", bg="#1e252c", fg="#8b98a5",
                         font=("Segoe UI", 7, "bold"), anchor="w").pack(fill="x")
                tk.Label(cell, text=label, bg="#1e252c", fg="#f3f6f9",
                         font=("Segoe UI", 9, "bold"), anchor="w", justify="left",
                         wraplength=125).pack(fill="x")
        for c in range(3):
            grid.columnconfigure(c, minsize=140, weight=1)

        footer = tk.Frame(win, bg="#0f1316", padx=12, pady=6)
        footer.pack(fill="x")
        tk.Label(footer, text="Right-click tray: menu · Settings reassigns keys (USB)",
                 bg="#0f1316", fg="#8b98a5", font=("Segoe UI", 8)).pack(side="left")

    def show(self, layer: Optional[int], auto_hide_ms: int = 15000) -> None:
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

_MOUSE_BUTTONS = ("left", "right", "middle", "back", "forward")


def _tk_keysym_to_name(keysym: str) -> Optional[str]:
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

        self.f_shortcut = ttk.Frame(self.fields)
        ttk.Label(self.f_shortcut, text="Shortcut").pack(anchor="w")
        row = ttk.Frame(self.f_shortcut); row.pack(fill="x", pady=2)
        self.shortcut_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.shortcut_var, width=28).pack(side="left", fill="x", expand=True)
        self.record_btn = ttk.Button(row, text="Record…", command=self._toggle_record, width=9)
        self.record_btn.pack(side="left", padx=(6, 0))
        ttk.Label(self.f_shortcut, text="e.g. ctrl+c, win+shift+s, ctrl+shift+esc",
                  foreground="#666").pack(anchor="w")

        self.f_macro = ttk.Frame(self.fields)
        ttk.Label(self.f_macro, text="Steps (comma-separated shortcuts)").pack(anchor="w")
        self.macro_var = tk.StringVar()
        ttk.Entry(self.f_macro, textvariable=self.macro_var, width=38).pack(fill="x", pady=2)
        ttk.Label(self.f_macro, text="e.g. ctrl+a, backspace  —  up to 18 steps", foreground="#666").pack(anchor="w")
        row = ttk.Frame(self.f_macro); row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text="Delay between steps (ms)").pack(side="left")
        self.delay_var = tk.StringVar(value="0")
        ttk.Spinbox(row, from_=0, to=6000, increment=5, textvariable=self.delay_var, width=8).pack(side="left", padx=(6, 0))

        self.f_media = ttk.Frame(self.fields)
        ttk.Label(self.f_media, text="Media action").pack(anchor="w")
        self.media_var = tk.StringVar()
        self.media_box = ttk.Combobox(self.f_media, textvariable=self.media_var, state="readonly", width=38,
                                      values=[label for label, _name in MEDIA_CHOICES])
        self.media_box.pack(fill="x", pady=2)
        ttk.Label(self.f_media, text="Sent as the native HID consumer usage.", foreground="#666").pack(anchor="w")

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

        self.f_text = ttk.Frame(self.fields)
        ttk.Label(self.f_text, text="Text to type (US layout, max 18 characters)").pack(anchor="w")
        self.text_var = tk.StringVar()
        ttk.Entry(self.f_text, textvariable=self.text_var, width=38).pack(fill="x", pady=2)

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
                val = mpad.binding_to_json(b)
                self.shortcut_var.set(val if isinstance(val, str) else "")
            else:
                self._set_kind("Macro")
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
        self._set_kind("None")

    def _show_fields(self) -> None:
        for frame in (self.f_shortcut, self.f_macro, self.f_media, self.f_mouse, self.f_text, self.f_none):
            frame.pack_forget()
        frame = {
            "Shortcut": self.f_shortcut,
            "Macro": self.f_macro,
            "Media": self.f_media,
            "Mouse": self.f_mouse,
            "Text": self.f_text,
            "None": self.f_none,
        }.get(self.kind_var.get())
        if frame is not None:
            frame.pack(fill="x")
        if not self._recording:
            self.record_btn.configure(text="Record…")
        self.error_var.set("")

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

    def _build_binding(self) -> dict:
        kind = self.kind_var.get()
        if kind == "None":
            return mpad.normalize_binding(None)
        if kind == "Shortcut":
            if self._recording:
                raise ValueError("finish recording or press Esc to cancel recording")
            return mpad.normalize_binding(self.shortcut_var.get().strip())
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
            name = next((n for l, n in MEDIA_CHOICES if l == label), None)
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
        self.edit_layer = app.layer if app.layer is not None else 1
        self.win = tk.Toplevel(app.root)
        self.win.title(f"{APP_NAME} — Settings")
        self.win.geometry("900x560")
        self.win.minsize(820, 500)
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
        self.active_var = tk.StringVar()
        ttk.Label(top, textvariable=self.active_var, foreground="#555").pack(side="right")

        outer = ttk.Frame(self.win, padding=(10, 0))
        outer.pack(fill="both", expand=True)

        board = tk.Frame(outer)
        board.pack(fill="x", pady=(4, 8))
        for c in range(3):
            board.columnconfigure(c, weight=1, uniform="cols")

        # Knobs sit above the key field: Knob 1 (small) left, Knob 2 (small)
        # middle, Knob 3 (big) right.
        self._knob_panels = {}
        for c, (prefix, label, is_big, size) in enumerate(tray_layers.KNOBS):
            panel = tk.Frame(board, bg="#f3f6f9", highlightbackground=LAYER_COLORS[c + 1],
                             highlightthickness=3 if is_big else 1,
                             padx=10 if is_big else 6, pady=8 if is_big else 4)
            panel.grid(row=0, column=c, padx=3, pady=3, sticky="nsew")
            tk.Label(panel, text=f"{label} ({size})", bg="#f3f6f9", fg="#1c2430",
                     font=("Segoe UI", 12 if is_big else 9, "bold")).pack(anchor="w")
            for action in tray_layers.KNOB_ACTIONS:
                control = f"{prefix}_{action}"
                btn = tk.Button(panel, text=control, width=22 if is_big else 18, height=2,
                                justify="left", anchor="w", bg="#ffffff", activebackground="#e3ecf7",
                                command=lambda control=control: self._edit(control))
                btn.pack(fill="x", pady=1)
                self._buttons[control] = btn

        # Keys: 4 rows x 3 columns, reading order Key 1 (top-left) .. Key 12.
        for r, row in enumerate(tray_layers.KEY_ROWS):
            for c, control in enumerate(row):
                btn = tk.Button(board, text=control, width=18, height=2, justify="left", anchor="w",
                                wraplength=190, relief="raised", bg="#f3f6f9",
                                activebackground="#e3ecf7",
                                command=lambda control=control: self._edit(control))
                btn.grid(row=1 + r, column=c, padx=3, pady=3, sticky="nsew")
                self._buttons[control] = btn

        info = ttk.Frame(self.win, padding=10)
        info.pack(fill="x", side="bottom")
        ttk.Label(info, text="Changes are written to the pad over USB and saved to keymap.json. "
                             "Key/Macro/Media/Mouse bindings are read back and verified.",
                  foreground="#555", wraplength=660).pack(side="left")
        ttk.Button(info, text="Close", command=self.close).pack(side="right")
        ttk.Button(info, text="Reload", command=self._reload).pack(side="right", padx=(0, 6))

    def _on_layer_change(self) -> None:
        self.edit_layer = int(self.layer_var.get())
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
        if app.layer is None:
            self.active_var.set("Active: press a pad key to sync")
        else:
            self.active_var.set(f"Active: Layer {app.layer} — {app.layer_name(app.layer)} (last pad key)")

        for control, btn in self._buttons.items():
            slot = self._slot(control)
            binding = app.get_binding(self.edit_layer, slot)
            label = tray_actions.pretty_binding(binding)
            if control.startswith("k") and control[1:].isdigit():
                number = tray_layers.display_key_number(control)
                text = f"Key {number}\n{label}"
            else:
                _prefix, _, action = control.rpartition("_")
                glyph = tray_layers.KNOB_ACTION_GLYPH.get(action, "")
                text = f"{glyph} {action.upper()}\n{label}"
            btn.configure(text=text)
        self.win.lift()

    def _dialog_title(self, control: str) -> str:
        name = self.app.layer_name(self.edit_layer)
        if control.startswith("k") and control[1:].isdigit():
            n = tray_layers.display_key_number(control)
            desc = tray_layers.display_key_position(control)
            return f"Key {n} ({desc}) — Layer {self.edit_layer} {name}"
        prefix, _, action = control.rpartition("_")
        knob_label = next((lbl for p, lbl, _big, _size in tray_layers.KNOBS if p == prefix), prefix)
        return f"{knob_label} {action.upper()} — Layer {self.edit_layer} {name}"

    def _edit(self, control: str) -> None:
        slot = self._slot(control)
        current = self.app.get_binding(self.edit_layer, slot)
        dlg = BindingDialog(self.win, self._dialog_title(control), current)
        if dlg.result is None:
            return
        try:
            self.app.set_binding(self.edit_layer, control, dlg.result)
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not change {control}:\n{exc}", parent=self.win)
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
        self.layer: Optional[int] = None
        self.mapping = self.store.snapshot()
        self.tracker = tray_layers.LayerTracker(self.store.normalized)
        self.ui_queue: "queue.Queue[tuple]" = queue.Queue()
        self.cheat: Optional[CheatSheet] = None
        self.settings: Optional[SettingsWindow] = None
        self.win_tray: Optional[WinTray] = None
        self._closing = False
        self._menu_startup_var: Optional[tk.BooleanVar] = None
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.report_callback_exception = self._tk_error
        self.cheat = CheatSheet(self)
        self.win_tray = WinTray(self)
        self.win_tray.start()
        self.root.after(40, self._pump)

    def layer_name(self, index: int) -> str:
        return self.store.layer_name(index)

    def get_binding(self, layer: int, slot: int) -> dict:
        return self.store.binding(layer, slot)

    def set_binding(self, layer: int, control: str, binding: dict) -> None:
        # Validate before touching the device: KeymapStore would reject junk.
        write_binding_to_device(layer, control, binding)
        self.store.set_binding(layer, control, binding)
        with self._lock:
            self.mapping = self.store.snapshot()
            self.tracker = tray_layers.LayerTracker(self.store.normalized)
        if self.settings is not None and self.settings.win.winfo_exists():
            try:
                self.settings.refresh()
            except tk.TclError:
                pass
        if self.cheat is not None and self.cheat._visible and self.layer is not None:
            self.cheat.show(self.layer, auto_hide_ms=6000)

    def reload_keymap(self) -> None:
        self.store.reload()
        with self._lock:
            self.mapping = self.store.snapshot()
            self.tracker = tray_layers.LayerTracker(self.store.normalized)
        if self.settings is not None and self.settings.win.winfo_exists():
            self.settings.refresh()
        if self.cheat is not None and self.cheat._visible:
            self.cheat.show(self.layer, auto_hide_ms=6000)

    # -- layer inference (Raw Input thread) --------------------------------

    def _infer_layer(self, layer: Optional[int], source: str) -> None:
        if layer is None:
            return
        if layer == self.layer:
            return
        self.layer = layer
        log.info("pad %s -> layer %s (%s)", source, layer, self.layer_name(layer))
        if self.win_tray is not None:
            self.win_tray.notify_tray()
        self.post_ui(("layer_changed", layer))

    def on_raw_key_vk(self, vk: int, down: bool) -> None:
        tracker = self.tracker
        layer = tracker.on_key(vk, down)
        if layer is not None:
            self._infer_layer(layer, f"vk=0x{vk:02x}")

    def on_raw_consumer(self, usage: int) -> None:
        tracker = self.tracker
        layer = tracker.on_consumer(usage)
        if layer is not None:
            self._infer_layer(layer, f"consumer=0x{usage:04x}")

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
        if kind == "show_cheat":
            self.cheat.show(self.layer, auto_hide_ms=8000)
        elif kind == "hover_show":
            self.cheat.show(self.layer)
        elif kind == "hover_hide":
            self.cheat.hide()
        elif kind == "open_settings":
            self.open_settings()
        elif kind == "toggle_startup":
            self._toggle_startup(bool(event[1]))
        elif kind == "write_keymap":
            self.write_keymap_async()
        elif kind == "layer_changed":
            if self.cheat is not None and self.cheat._visible:
                self.cheat.show(self.layer, auto_hide_ms=6000)
            if self.settings is not None and self.settings.win.winfo_exists():
                try:
                    self.settings.refresh()
                except tk.TclError:
                    pass
        elif kind == "keymap_written":
            try:
                self.reload_keymap()
            except Exception:
                log.exception("reload after write failed")
            self._notify_info(event[1] or "Keymap written to the pad.")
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

    def _notify_info(self, text: str) -> None:
        parent = self.settings.win if self.settings is not None and self.settings.win.winfo_exists() else self.root
        messagebox.showinfo(APP_NAME, text, parent=parent)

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

    def _toggle_startup(self, enable: bool) -> None:
        try:
            set_startup(enable)
        except Exception as exc:
            self._notify_error(f"Could not update the Windows startup shortcut:\n{exc}")

    def write_keymap_async(self) -> None:
        def worker() -> None:
            try:
                output = write_full_keymap()
                self.post_ui(("keymap_written", output))
            except Exception as exc:
                self.post_ui(("error", str(exc)))
        threading.Thread(target=worker, name="macropad-write-keymap", daemon=True).start()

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
        if self.win_tray is not None:
            self.win_tray.request_close()
        self.root.after(120, self.root.destroy)

    def run(self) -> None:
        self.root.mainloop()


# ---------------------------------------------------------------------------
# Startup shortcut helpers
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


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _acquire_single_instance():
    handle = kernel32.CreateMutexW(None, False, APP_MUTEX)
    if not handle:
        return None
    if ctypes.get_last_error() == 183:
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
    log.info("started; layout rotated, layer unknown until first pad input")
    try:
        app.run()
    finally:
        log.info("exiting")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
