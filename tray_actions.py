"""Turn host keymap bindings into Windows input.

The tray agent owns the layer mapping; the pad only emits phantom F-keys.
This module compiles a normalized mpad binding into executable steps and fires
them with SendInput (plus DDC/CI for monitor brightness).

No global hooks are used. SendInput never feeds back into the pad's Raw Input
events because the listener filters to the pad's HID device paths.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import time
from typing import Iterable, Optional

import mpad

log = logging.getLogger("macropad.actions")

user32 = ctypes.WinDLL("user32", use_last_error=True)
ULONG_PTR = ctypes.c_size_t


# ---------------------------------------------------------------------------
# Win32 input structures
# ---------------------------------------------------------------------------

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT


# ---------------------------------------------------------------------------
# Virtual key codes
# ---------------------------------------------------------------------------

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
XBUTTON1 = 0x0001
XBUTTON2 = 0x0002

# Modifier bits (mpad's HID-style bitmask) -> SendInput virtual-key code.
MOD_VK = {
    0x01: 0xA2,  # LeftCtrl
    0x02: 0xA0,  # LeftShift
    0x04: 0xA4,  # LeftAlt / Menu
    0x08: 0x5B,  # LeftWin
    0x10: 0xA3,  # RightCtrl
    0x20: 0xA1,  # RightShift
    0x40: 0xA5,  # RightAlt
    0x80: 0x5C,  # RightWin
}

# VKs that need KEYEVENTF_EXTENDEDKEY when synthesized.
EXTENDED_VKS = {
    0x21,  # PageUp
    0x22,  # PageDown
    0x23,  # End
    0x24,  # Home
    0x25,  # Left
    0x26,  # Up
    0x27,  # Right
    0x28,  # Down
    0x2C,  # PrintScreen
    0x2D,  # Insert
    0x2E,  # Delete
    0x5D,  # Apps
    0x6F,  # Divide
    0x90,  # NumLock
    0xA3,  # RightCtrl
    0xA5,  # RightAlt
}

# HID keyboard usage -> Windows virtual-key code.
HID_TO_VK: dict[int, int] = {}
for _i in range(26):
    HID_TO_VK[0x04 + _i] = 0x41 + _i
for _i in range(1, 10):
    HID_TO_VK[0x1D + _i] = 0x30 + _i
HID_TO_VK[0x27] = 0x30
HID_TO_VK.update({
    0x28: 0x0D,  # Enter
    0x29: 0x1B,  # Esc
    0x2A: 0x08,  # Backspace
    0x2B: 0x09,  # Tab
    0x2C: 0x20,  # Space
    0x2D: 0xBD,  # -
    0x2E: 0xBB,  # =
    0x2F: 0xDB,  # [
    0x30: 0xDD,  # ]
    0x31: 0xDC,  # \
    0x32: 0xDC,  # non-US # (best effort)
    0x33: 0xBA,  # ;
    0x34: 0xDE,  # '
    0x35: 0xC0,  # `
    0x36: 0xBC,  # ,
    0x37: 0xBE,  # .
    0x38: 0xBF,  # /
    0x39: 0x14,  # CapsLock
    # Numpad
    0x53: 0x90,  # NumLock
    0x54: 0x6F,  # KP /
    0x55: 0x6A,  # KP *
    0x56: 0x6D,  # KP -
    0x57: 0x6B,  # KP +
    0x58: 0x0D,  # KP Enter
    0x59: 0x60,  # KP 1
    0x5A: 0x61,  # KP 2
    0x5B: 0x62,  # KP 3
    0x5C: 0x63,  # KP 4
    0x5D: 0x64,  # KP 5
    0x5E: 0x65,  # KP 6
    0x5F: 0x66,  # KP 7
    0x60: 0x67,  # KP 8
    0x61: 0x68,  # KP 9
    0x62: 0x69,  # KP 0
    0x63: 0x6E,  # KP .
    0x64: 0xDC,  # Non-US \ (best effort)
    0x65: 0x5D,  # Application / Menu
})
for _i in range(1, 13):
    HID_TO_VK[0x39 + _i] = 0x6F + _i  # F1..F12 -> VK_F1..VK_F12
for _i in range(13, 25):
    HID_TO_VK[0x68 + (_i - 13)] = 0x7C + (_i - 13)  # F13..F24
HID_TO_VK.update({
    0x46: 0x2C,  # PrintScreen
    0x47: 0x91,  # ScrollLock
    0x48: 0x13,  # Pause
    0x49: 0x2D,  # Insert
    0x4A: 0x24,  # Home
    0x4B: 0x21,  # PageUp
    0x4C: 0x2E,  # Delete
    0x4D: 0x23,  # End
    0x4E: 0x22,  # PageDown
    0x4F: 0x27,  # Right
    0x50: 0x25,  # Left
    0x51: 0x28,  # Down
    0x52: 0x26,  # Up
})

# Consumer-page usage -> Windows virtual-key code. Brightness is handled via
# DDC/CI in ActionExecutor, not here.
CONSUMER_TO_VK = {
    0xE2: 0xAD,  # mute
    0xE9: 0xAF,  # volume up
    0xEA: 0xAE,  # volume down
    0xCD: 0xB3,  # play/pause
    0xB5: 0xB0,  # next track
    0xB6: 0xB1,  # previous track
    0xB7: 0xB2,  # stop
    0x224: 0xA6,  # browser back
    0x225: 0xA7,  # browser forward
    0x227: 0xA8,  # browser refresh
    0x223: 0xAC,  # browser home
    0x221: 0xAA,  # browser search
    0x22A: 0xAB,  # browser favorites
    0x192: 0xB7,  # launch app 2 (Calculator on stock Windows)
    0x18A: 0xB4,  # launch mail
    0x196: 0xB6,  # launch app 1 (browser)
}
BRIGHTNESS_USAGE = {0x6F: 1, 0x70: -1}

MOUSE_BUTTONS = {
    0x01: ("left", MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    0x02: ("right", MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    0x04: ("middle", MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    0x08: ("back", MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
    0x10: ("forward", MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
}


class UnsupportedBinding(ValueError):
    pass


def _mod_vks(mods: int) -> list[int]:
    return [vk for bit, vk in MOD_VK.items() if mods & bit]


def hid_to_vk(code: int) -> int:
    try:
        return HID_TO_VK[code]
    except KeyError as exc:
        raise UnsupportedBinding(f"key HID usage 0x{code:02x} has no Windows VK mapping") from exc


def compile_binding(binding: Optional[dict]) -> dict:
    """Compile a normalized mpad binding into primitive SendInput ops."""
    if binding is None or binding.get("type") == "none":
        return {"type": "none"}
    typ = binding["type"]
    if typ == "key":
        steps = []
        for mods, code in binding.get("steps", []):
            vk = hid_to_vk(code) if code else None
            steps.append({"mods": mods, "vk": vk, "hid": code})
        if not steps:
            return {"type": "none"}
        return {"type": "key", "steps": steps, "delay_ms": int(binding.get("delay_ms", 0))}
    if typ == "media":
        usage = binding["usage"]
        if usage in BRIGHTNESS_USAGE:
            return {"type": "brightness", "direction": BRIGHTNESS_USAGE[usage]}
        vk = CONSUMER_TO_VK.get(usage)
        if vk is None:
            raise UnsupportedBinding(f"consumer usage 0x{usage:04x} has no SendInput mapping")
        return {"type": "key", "steps": [{"mods": 0, "vk": vk, "hid": 0}], "delay_ms": 0}
    if typ == "mouse":
        action = binding["action"]
        if action == "click":
            return {"type": "mouse", "action": "click", "buttons": binding.get("buttons", 1),
                    "mods": binding.get("mods", 0)}
        if action == "wheel":
            return {"type": "mouse", "action": "wheel", "delta": binding.get("delta", 0),
                    "mods": binding.get("mods", 0)}
        if action == "move":
            return {"type": "mouse", "action": "move", "buttons": binding.get("buttons", 0),
                    "dx": binding.get("dx", 0), "dy": binding.get("dy", 0),
                    "mods": binding.get("mods", 0)}
        raise UnsupportedBinding(f"unknown mouse action {action!r}")
    if typ == "raw":
        raise UnsupportedBinding("raw/undecoded bindings cannot be executed")
    raise UnsupportedBinding(f"unsupported binding type {typ!r}")


# ---------------------------------------------------------------------------
# Pretty labels (for grid, cheat sheet, menu)
# ---------------------------------------------------------------------------

_MOD_LABEL = {
    0x01: "Ctrl", 0x02: "Shift", 0x04: "Alt", 0x08: "Win",
    0x10: "RCtrl", 0x20: "RShift", 0x40: "RAlt", 0x80: "RWin",
}

_KEY_LABEL_OVERRIDE = {
    "esc": "Esc", "escape": "Esc", "enter": "Enter", "tab": "Tab",
    "space": "Space", "backspace": "Backspace", "delete": "Delete",
    "insert": "Insert", "home": "Home", "end": "End",
    "pageup": "PgUp", "pagedown": "PgDn", "pgup": "PgUp", "pgdn": "PgDn",
    "left": "←", "right": "→", "up": "↑", "down": "↓",
    "capslock": "Caps Lock", "printscreen": "PrtSc", "prtsc": "PrtSc",
    "scrolllock": "Scroll Lock", "pause": "Pause", "menu": "Menu",
    "minus": "−", "equal": "=", "comma": ",", "period": ".",
    "slash": "/", "backslash": "\\", "semicolon": ";", "apostrophe": "'",
    "grave": "`", "leftbracket": "[", "rightbracket": "]",
}

_MEDIA_LABEL = {
    0xE2: "Mute", 0xE9: "Volume +", 0xEA: "Volume −",
    0xCD: "Play/Pause", 0xB5: "Next track", 0xB6: "Previous track",
    0xB7: "Stop", 0x6F: "Brightness +", 0x70: "Brightness −",
    0x224: "Browser back", 0x225: "Browser forward",
    0x227: "Browser refresh", 0x223: "Browser home",
    0x221: "Browser search", 0x22A: "Favourites",
    0x192: "Calculator", 0x18A: "Mail", 0x196: "Browser",
    0xB3: "Fast forward", 0xB4: "Rewind", 0xB2: "Record",
    0xB8: "Eject", 0x32: "Sleep", 0x30: "Power",
}


def _pretty_key_name(name: str) -> str:
    lower = name.lower()
    if lower in _KEY_LABEL_OVERRIDE:
        return _KEY_LABEL_OVERRIDE[lower]
    if len(lower) == 1:
        return lower.upper()
    if lower.startswith("f") and lower[1:].isdigit():
        return lower.upper()
    if lower.startswith("kp"):
        return "Num " + lower[2:]
    if len(lower) > 1:
        return lower[:1].upper() + lower[1:]
    return name


def pretty_step(mods: int, code: int) -> str:
    parts = [label for bit, label in _MOD_LABEL.items() if mods & bit]
    if code:
        # mpad's label generator gives a stable name; split the key part out.
        label = mpad.step_label(0, code)
        parts.append(_pretty_key_name(label))
    return "+".join(parts) if parts else "—"


def pretty_binding(binding: Optional[dict]) -> str:
    if binding is None or binding.get("type") == "none":
        return "—"
    typ = binding["type"]
    if typ == "key":
        steps = [pretty_step(m, c) for m, c in binding.get("steps", [])]
        return " → ".join(steps) if steps else "—"
    if typ == "media":
        return _MEDIA_LABEL.get(binding["usage"], f"Media 0x{binding['usage']:04x}")
    if typ == "mouse":
        action = binding["action"]
        mods = [label for bit, label in _MOD_LABEL.items() if binding.get("mods", 0) & bit]
        prefix = "+".join(mods) + " " if mods else ""
        if action == "click":
            bits = binding.get("buttons", 1)
            names = [meta[0].title() for bit, meta in MOUSE_BUTTONS.items() if bits & bit]
            return prefix + " ".join(names or ["?"]) + " click"
        if action == "wheel":
            delta = binding.get("delta", 0)
            if delta > 0:
                return f"{prefix}Wheel ↑ +{delta}"
            if delta < 0:
                return f"{prefix}Wheel ↓ {delta}"
            return f"{prefix}Wheel 0"
        if action == "move":
            buttons = binding.get("buttons", 0)
            what = "Drag" if buttons else "Move"
            return f"{prefix}{what} ({binding.get('dx', 0):+d}, {binding.get('dy', 0):+d})"
    if typ == "raw":
        return "Unknown"
    return str(typ)


# ---------------------------------------------------------------------------
# DDC/CI brightness for external monitors
# ---------------------------------------------------------------------------

class _PHYSICAL_MONITOR(ctypes.Structure):
    _fields_ = [
        ("hPhysicalMonitor", wt.HANDLE),
        ("szPhysicalMonitorDescription", wt.WCHAR * 128),
    ]


class DdcBrightness:
    """Adjust monitor brightness with DDC/CI (external monitors)."""

    def __init__(self):
        self.dxva2 = ctypes.WinDLL("dxva2", use_last_error=True)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [wt.HMONITOR, ctypes.POINTER(wt.DWORD)]
        self.dxva2.GetPhysicalMonitorsFromHMONITOR.argtypes = [wt.HMONITOR, wt.DWORD, ctypes.POINTER(_PHYSICAL_MONITOR)]
        self.dxva2.GetMonitorBrightness.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD)]
        self.dxva2.SetMonitorBrightness.argtypes = [wt.HANDLE, wt.DWORD]
        self.dxva2.DestroyPhysicalMonitor.argtypes = [wt.HANDLE]
        self._enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_int, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    def _monitors(self) -> list[tuple[int, int, int, int]]:
        result = []

        def cb(hmon, _hdc, _rect, _lparam):
            count = wt.DWORD(0)
            if self.dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) and count.value:
                arr = (_PHYSICAL_MONITOR * count.value)()
                if self.dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, arr):
                    for pm in arr:
                        mn = wt.DWORD(0)
                        cur = wt.DWORD(0)
                        mx = wt.DWORD(0)
                        if self.dxva2.GetMonitorBrightness(pm.hPhysicalMonitor, ctypes.byref(mn), ctypes.byref(cur), ctypes.byref(mx)):
                            handle = int(pm.hPhysicalMonitor or 0)
                            result.append((handle, int(mn.value), int(cur.value), int(mx.value)))
                        else:
                            self.dxva2.DestroyPhysicalMonitor(pm.hPhysicalMonitor)
            return 1

        self.user32.EnumDisplayMonitors(None, None, self._enum_proc_type(cb), 0)
        return result

    def adjust(self, direction: int, steps: int = 10) -> int:
        """Adjust every DDC-capable monitor; return how many were changed."""
        changed = 0
        for handle, mn, cur, mx in self._monitors():
            try:
                span = max(1, mx - mn)
                step = max(1, round(span * (steps / 100.0)))
                new = cur + direction * step
                new = max(mn, min(mx, new))
                if self.dxva2.SetMonitorBrightness(ctypes.c_void_p(handle), new):
                    changed += 1
            finally:
                self.dxva2.DestroyPhysicalMonitor(ctypes.c_void_p(handle))
        return changed


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class ActionExecutor:
    def __init__(self):
        self._brightness: Optional[DdcBrightness] = None

    # -- low-level senders -------------------------------------------------

    @staticmethod
    def _send(inputs: Iterable[INPUT]) -> None:
        items = list(inputs)
        if not items:
            return
        arr = (INPUT * len(items))(*items)
        sent = user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
        if sent != len(items):
            log.warning("SendInput sent %s of %s events (err %s)", sent, len(items), ctypes.get_last_error())

    @staticmethod
    def _key_event(vk: int, up: bool = False) -> INPUT:
        inp = INPUT()
        inp.type = 1
        inp.ki.wVk = vk
        inp.ki.wScan = user32.MapVirtualKeyW(vk, 0)
        flags = KEYEVENTF_KEYUP if up else 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        inp.ki.dwFlags = flags
        return inp

    @staticmethod
    def _mouse_event(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
        inp = INPUT()
        inp.type = 0
        inp.mi.dx = dx
        inp.mi.dy = dy
        inp.mi.mouseData = data & 0xFFFFFFFF
        inp.mi.dwFlags = flags
        return inp

    def tap_vk(self, vk: int) -> None:
        self._send([self._key_event(vk), self._key_event(vk, True)])

    def _run_mouse(self, plan: dict) -> None:
        mods = plan.get("mods", 0)
        mod_vks = _mod_vks(mods)
        self._send(self._key_event(v) for v in mod_vks)
        try:
            action = plan["action"]
            if action == "click":
                bits = plan.get("buttons", 1)
                downs, ups = [], []
                for bit, (_name, dflag, uflag, data) in MOUSE_BUTTONS.items():
                    if bits & bit:
                        downs.append(self._mouse_event(dflag, data=data))
                        ups.append(self._mouse_event(uflag, data=data))
                self._send(downs)
                self._send(reversed(ups))
            elif action == "wheel":
                self._send([self._mouse_event(MOUSEEVENTF_WHEEL, data=plan.get("delta", 0) * 120)])
            elif action == "move":
                bits = plan.get("buttons", 0)
                dx, dy = plan.get("dx", 0), plan.get("dy", 0)
                if bits:
                    downs, ups = [], []
                    for bit, (_name, dflag, uflag, data) in MOUSE_BUTTONS.items():
                        if bits & bit:
                            downs.append(self._mouse_event(dflag, data=data))
                            ups.append(self._mouse_event(uflag, data=data))
                    self._send(downs)
                    self._send([self._mouse_event(MOUSEEVENTF_MOVE, dx, dy)])
                    self._send(reversed(ups))
                else:
                    self._send([self._mouse_event(MOUSEEVENTF_MOVE, dx, dy)])
        finally:
            if mod_vks:
                self._send(self._key_event(v, True) for v in reversed(mod_vks))

    def _run_key(self, plan: dict) -> None:
        delay = max(0, min(6000, int(plan.get("delay_ms", 0)))) / 1000.0
        steps = plan.get("steps", [])
        for idx, step in enumerate(steps):
            mods = step.get("mods", 0)
            vk = step.get("vk")
            mod_vks = _mod_vks(mods)
            self._send(self._key_event(v) for v in mod_vks)
            if vk:
                self.tap_vk(vk)
            else:
                # A lone modifier step (e.g. "alt") is a quick press/release.
                pass
            if mod_vks:
                self._send(self._key_event(v, True) for v in reversed(mod_vks))
            if delay and idx + 1 < len(steps):
                time.sleep(delay)

    def _adjust_brightness(self, direction: int) -> None:
        try:
            if self._brightness is None:
                self._brightness = DdcBrightness()
            changed = self._brightness.adjust(direction)
            if not changed:
                log.info("brightness %s: no DDC/CI-capable monitor responded", direction)
        except Exception as exc:  # pragma: no cover - hardware specific
            log.warning("brightness adjustment failed: %s", exc)

    def execute(self, compiled: dict) -> None:
        typ = compiled.get("type")
        if typ == "none":
            return
        if typ == "key":
            self._run_key(compiled)
        elif typ == "mouse":
            self._run_mouse(compiled)
        elif typ == "brightness":
            self._adjust_brightness(compiled.get("direction", 1))
        else:
            raise UnsupportedBinding(f"no executor for {typ!r}")
