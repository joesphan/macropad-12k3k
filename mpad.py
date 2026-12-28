#!/usr/bin/env python3
"""Configure a 12-key / 3-knob MINI_KEYBOARD macropad over USB HID.

Verified hardware:
    USB     1189:8840  (HID config interface: usage page 0xFF00, usage 0x0001)
    BT      05ac:022c  "MINI_KEYBOARD"  (typing only; no config channel)

The USB interface speaks the "ch57x-1" (standard) protocol:
    report id 0x03, 64-byte payloads
    0xFB FB FB     identify -> 0xFB <keys> <knobs>
    0xFA k n layer read records (same layout as a 0xFE write, 0xFA in byte 0)
    0xFE ...       write one record
    0xAA AA        separator
    0xFD FE FF     commit
    0xEF           enter bootloader -- this tool never sends it
    0xFC           change declared hardware geometry -- never sent here

Configuration only works over the USB-C data connection. Bluetooth is for
typing/macros, not for programming.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
import time
from pathlib import Path

try:
    import hid
except ImportError:  # pragma: no cover - exercised only on a missing install
    hid = None

# ---------------------------------------------------------------------------
# Device / protocol constants
# ---------------------------------------------------------------------------

VENDOR_ID = 0x1189
PRODUCT_ID = 0x8840
CONFIG_USAGE_PAGE = 0xFF00
CONFIG_USAGE = 0x0001
REPORT_ID = 0x03
REPORT_SIZE = 64

KEYS = 12
KNOBS = 3
N_LAYERS = 3
MAX_STEPS = 18
MAX_DELAY_MS = 6000

KNOB_BASE = 16
KNOB_ACTIONS = ("ccw", "press", "cw")

# Physical numbering follows the vendor manual (keys are held with the knobs
# on the right): 1 2 3 4 / 5 6 7 8 / 9 10 11 12, top to bottom, left to right.
SLOT_NAMES = {slot: f"k{slot}" for slot in range(1, KEYS + 1)}
for _k in range(1, KNOBS + 1):
    for _off, _action in enumerate(KNOB_ACTIONS):
        SLOT_NAMES[KNOB_BASE + 3 * (_k - 1) + _off] = f"knob{_k}_{_action}"
NAME_TO_SLOT = {name: slot for slot, name in SLOT_NAMES.items()}
EXPECTED_SLOTS = tuple(SLOT_NAMES)

# ---------------------------------------------------------------------------
# Key names / HID usages
# ---------------------------------------------------------------------------

MOD_BITS = {
    "ctrl": 0x01, "control": 0x01, "lctrl": 0x01,
    "shift": 0x02, "lshift": 0x02,
    "alt": 0x04, "option": 0x04, "lalt": 0x04,
    "win": 0x08, "gui": 0x08, "super": 0x08, "cmd": 0x08, "command": 0x08, "lgui": 0x08,
    "rctrl": 0x10, "rcontrol": 0x10,
    "rshift": 0x20,
    "ralt": 0x40, "altgr": 0x40,
    "rwin": 0x80, "rgui": 0x80,
}
MOD_CANON = (
    (0x01, "ctrl"), (0x02, "shift"), (0x04, "alt"), (0x08, "win"),
    (0x10, "rctrl"), (0x20, "rshift"), (0x40, "ralt"), (0x80, "rwin"),
)

KEY_CODE_NAMES = {}


def _key_alias(code: int, *names: str) -> None:
    for name in names:
        KEY_CODE_NAMES[name.lower()] = code


def _build_key_table() -> None:
    for i in range(26):
        _key_alias(0x04 + i, chr(ord("a") + i))
    for i in range(1, 10):
        _key_alias(0x1E + i - 1, str(i))
    _key_alias(0x27, "0", "zero")
    _key_alias(0x28, "enter", "return")
    _key_alias(0x29, "esc", "escape")
    _key_alias(0x2A, "backspace", "back")
    _key_alias(0x2B, "tab")
    _key_alias(0x2C, "space", "spacebar")
    _key_alias(0x2D, "minus", "-")
    _key_alias(0x2E, "equal", "equals", "=")
    _key_alias(0x2F, "leftbracket", "[")
    _key_alias(0x30, "rightbracket", "]")
    _key_alias(0x31, "backslash", "\\")
    _key_alias(0x32, "nonushash", "hash", "#")
    _key_alias(0x33, "semicolon", ";")
    _key_alias(0x34, "apostrophe", "quote", "'")
    _key_alias(0x35, "grave", "backtick", "`")
    _key_alias(0x36, "comma", ",")
    _key_alias(0x37, "period", "dot", ".")
    _key_alias(0x38, "slash", "/")
    _key_alias(0x39, "capslock", "caps")
    for i in range(1, 13):
        _key_alias(0x3A + i - 1, f"f{i}")
    _key_alias(0x46, "printscreen", "prtsc", "prtscr")
    _key_alias(0x47, "scrolllock")
    _key_alias(0x48, "pause")
    _key_alias(0x49, "insert", "ins")
    _key_alias(0x4A, "home")
    _key_alias(0x4B, "pageup", "pgup")
    _key_alias(0x4C, "delete", "del")
    _key_alias(0x4D, "end")
    _key_alias(0x4E, "pagedown", "pgdn", "pgdown")
    _key_alias(0x4F, "right", "rightarrow")
    _key_alias(0x50, "left", "leftarrow")
    _key_alias(0x51, "down", "downarrow")
    _key_alias(0x52, "up", "uparrow")
    _key_alias(0x53, "numlock")
    _key_alias(0x54, "kpdivide", "kp/")
    _key_alias(0x55, "kpmultiply", "kp*")
    _key_alias(0x56, "kpsubtract", "kp-")
    _key_alias(0x57, "kpadd", "kp+")
    _key_alias(0x58, "kpenter")
    for i in range(10):
        _key_alias(0x59 + i, f"kp{i}")
    _key_alias(0x63, "kpdecimal", "kp.")
    _key_alias(0x65, "menu", "apps", "contextmenu")
    for i in range(13, 25):
        _key_alias(0x68 + i - 13, f"f{i}")


_build_key_table()
# Preferred display name for each keycode (first name registered above wins,
# except punctuation where the written name is nicer than the character).
_CANON_KEY_NAMES = {
    0x28: "enter", 0x29: "esc", 0x2A: "backspace", 0x2B: "tab", 0x2C: "space",
    0x2D: "minus", 0x2E: "equal", 0x2F: "leftbracket", 0x30: "rightbracket",
    0x31: "backslash", 0x33: "semicolon", 0x34: "apostrophe", 0x35: "grave",
    0x36: "comma", 0x37: "period", 0x38: "slash", 0x39: "capslock",
    0x46: "printscreen", 0x47: "scrolllock", 0x48: "pause", 0x49: "insert",
    0x4A: "home", 0x4B: "pageup", 0x4C: "delete", 0x4D: "end",
    0x4E: "pagedown", 0x4F: "right", 0x50: "left", 0x51: "down", 0x52: "up",
    0x53: "numlock", 0x54: "kpdivide", 0x55: "kpmultiply", 0x56: "kpsubtract",
    0x57: "kpadd", 0x58: "kpenter", 0x63: "kpdecimal", 0x65: "menu",
}
for _i in range(1, 13):
    _CANON_KEY_NAMES[0x3A + _i - 1] = f"f{_i}"
for _i in range(13, 25):
    _CANON_KEY_NAMES[0x68 + _i - 13] = f"f{_i}"

# HID Consumer Page (0x0C) usages.
MEDIA_CODES = {
    "mute": 0xE2,
    "volume_up": 0xE9, "vol_up": 0xE9, "volumeup": 0xE9,
    "volume_down": 0xEA, "vol_down": 0xEA, "volumedown": 0xEA,
    "play_pause": 0xCD, "playpause": 0xCD,
    "next": 0xB5, "next_track": 0xB5, "track_next": 0xB5,
    "previous": 0xB6, "prev": 0xB6, "prev_track": 0xB6, "track_previous": 0xB6,
    "stop": 0xB7,
    "fast_forward": 0xB3,
    "rewind": 0xB4,
    "record": 0xB2,
    "eject": 0xB8,
    "brightness_up": 0x6F,
    "brightness_down": 0x70,
    "browser_back": 0x224,
    "browser_forward": 0x225,
    "browser_refresh": 0x227,
    "browser_home": 0x223,
    "browser_search": 0x221,
    "browser_favorites": 0x22A,
    "calculator": 0x192,
    "email": 0x18A,
    "internet_browser": 0x196,
    "sleep": 0x32,
    "power": 0x30,
}
_MEDIA_CANON = {
    0xE2: "mute", 0xE9: "volume_up", 0xEA: "volume_down",
    0xCD: "play_pause", 0xB5: "next", 0xB6: "previous", 0xB7: "stop",
    0xB3: "fast_forward", 0xB4: "rewind", 0xB2: "record", 0xB8: "eject",
    0x6F: "brightness_up", 0x70: "brightness_down",
    0x224: "browser_back", 0x225: "browser_forward", 0x227: "browser_refresh",
    0x223: "browser_home", 0x221: "browser_search", 0x22A: "browser_favorites",
    0x192: "calculator", 0x18A: "email", 0x196: "internet_browser",
    0x32: "sleep", 0x30: "power",
}

BUTTON_BITS = {"left": 0x01, "right": 0x02, "middle": 0x04, "back": 0x08, "forward": 0x10}
BUTTON_NAMES = {v: k for k, v in BUTTON_BITS.items()}

LED_MODES = {
    "off": 0,
    "steady": 1, "on": 1, "backlight": 1,
    "wave": 2, "wave_forward": 2,
    "wave_reverse": 3, "reverse_wave": 3,
    "press": 4,
    "steady_white": 5, "white": 5,
}
LED_COLORS = {
    "white": 0, "red": 1, "orange": 2, "yellow": 3,
    "green": 4, "cyan": 5, "blue": 6, "purple": 7,
}

# US-layout characters for text: macros (same assumption as the keypad:
# scancodes are interpreted by the target OS layout).
_TEXT_MAP = {}
for _i in range(26):
    _TEXT_MAP[chr(ord("a") + _i)] = (0, 0x04 + _i)
    _TEXT_MAP[chr(ord("A") + _i)] = (0x02, 0x04 + _i)
for _i, _ch in enumerate("1234567890"):
    _code = 0x1E + _i if _ch != "0" else 0x27
    _TEXT_MAP[_ch] = (0, _code)
for _i, _ch in enumerate("!@#$%^&*()"):
    _code = 0x1E + _i if _ch != ")" else 0x27
    _TEXT_MAP[_ch] = (0x02, _code)
for _ch, _code in {
    " ": 0x2C, "\t": 0x2B, "\n": 0x28, "\r": 0x28,
    "-": 0x2D, "=": 0x2E, "[": 0x2F, "]": 0x30, "\\": 0x31,
    ";": 0x33, "'": 0x34, "`": 0x35, ",": 0x36, ".": 0x37, "/": 0x38,
}.items():
    _TEXT_MAP[_ch] = (0, _code)
for _ch, _code in {
    "_": 0x2D, "+": 0x2E, "{": 0x2F, "}": 0x30, "|": 0x31,
    ":": 0x33, '"': 0x34, "~": 0x35, "<": 0x36, ">": 0x37, "?": 0x38,
}.items():
    _TEXT_MAP[_ch] = (0x02, _code)


class MpadError(Exception):
    """A user-facing error."""


# ---------------------------------------------------------------------------
# Key parsing / labels
# ---------------------------------------------------------------------------


def _parse_key_token(token: str) -> int:
    if token in KEY_CODE_NAMES:
        return KEY_CODE_NAMES[token]
    if token.startswith("0x") or token.startswith("code:"):
        try:
            code = int(token.replace("code:", ""), 16)
        except ValueError as exc:
            raise ValueError(f"bad key code {token!r}") from exc
        if not 0x00 <= code <= 0xFF:
            raise ValueError(f"key code out of range: {token!r}")
        return code
    raise ValueError(f"unknown key name {token!r}")


def parse_step(expr: str) -> tuple[int, int]:
    """Parse 'ctrl+shift+esc' or a lone modifier such as 'alt'."""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("key step must be a non-empty string")
    tokens = [t.strip().lower() for t in expr.split("+")]
    if any(not t for t in tokens):
        raise ValueError(f"empty key name in {expr!r} (write 'plus', or use shift+equal)")
    mods = 0
    code = 0
    for i, token in enumerate(tokens):
        last = i == len(tokens) - 1
        if token in MOD_BITS:
            mods |= MOD_BITS[token]
        elif last:
            code = _parse_key_token(token)
        else:
            raise ValueError(
                f"{token!r} in {expr!r} is not a modifier; put the key last"
            )
    if code == 0 and mods == 0:
        raise ValueError(f"empty key step {expr!r}")
    return mods, code


def _display_key(code: int) -> str:
    if code in _CANON_KEY_NAMES:
        return _CANON_KEY_NAMES[code]
    if 0x04 <= code <= 0x1D:
        return chr(ord("a") + code - 0x04)
    if 0x1E <= code <= 0x26:
        return str(code - 0x1E + 1)
    if code == 0x27:
        return "0"
    if 0x59 <= code <= 0x62:
        return f"kp{code - 0x59}"
    return f"0x{code:02x}"


def step_label(mods: int, code: int) -> str:
    names = [name for bit, name in MOD_CANON if mods & bit]
    if code:
        names.append(_display_key(code))
    return "+".join(names) if names else "none"


def text_to_steps(text: str) -> list[list[int]]:
    steps = []
    for i, ch in enumerate(text):
        if ch not in _TEXT_MAP:
            raise ValueError(f"text macro character {ch!r} at position {i + 1} has no US-layout key")
        mods, code = _TEXT_MAP[ch]
        steps.append([mods, code])
        if len(steps) > MAX_STEPS:
            raise MpadError(f"text macro is longer than {MAX_STEPS} steps")
    if not steps:
        raise ValueError("text macro is empty")
    return steps


# ---------------------------------------------------------------------------
# Bindings: normalize (config -> canonical) / encode / decode / present (JSON)
# ---------------------------------------------------------------------------


def _as_uint(value, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if not lo <= value <= hi:
        raise ValueError(f"{name} must be in {lo}..{hi} (got {value})")
    return value


def _parse_buttons(value) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError("button must be a name or integer")
    if isinstance(value, int):
        return _as_uint(value, "buttons", 0, 0xFF)
    if isinstance(value, str):
        parts = [p.strip().lower() for p in value.replace("+", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        parts = [str(p).strip().lower() for p in value]
    else:
        raise ValueError("button must be a name, list of names, or integer bitmask")
    mask = 0
    for part in parts:
        if part in BUTTON_BITS:
            mask |= BUTTON_BITS[part]
        elif part.isdigit():
            mask |= _as_uint(int(part), "button bit", 0, 0xFF)
        else:
            raise ValueError(f"unknown mouse button {part!r}")
    return mask


def _parse_mods(value) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError("mods must be a modifier name or list of names")
    if isinstance(value, int):
        return _as_uint(value, "mods", 0, 0xFF)
    if isinstance(value, str):
        parts = [p.strip().lower() for p in value.replace("+", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        parts = [str(p).strip().lower() for p in value]
    else:
        raise ValueError("mods must be a modifier name or list of names")
    mods = 0
    for part in parts:
        if part not in MOD_BITS:
            raise ValueError(f"unknown modifier {part!r}")
        mods |= MOD_BITS[part]
    return mods


def _norm_key_binding(steps_value, delay_ms) -> dict:
    if isinstance(steps_value, str):
        exprs = [steps_value]
    elif isinstance(steps_value, (list, tuple)):
        exprs = list(steps_value)
    else:
        raise ValueError("key binding needs a string or a list of step strings")
    if not exprs:
        raise ValueError("a key binding needs at least one step")
    if len(exprs) > MAX_STEPS:
        raise ValueError(f"a key binding holds at most {MAX_STEPS} steps (got {len(exprs)})")
    if isinstance(delay_ms, bool) or not isinstance(delay_ms, int):
        raise ValueError("delay_ms must be an integer")
    if not 0 <= delay_ms <= MAX_DELAY_MS:
        raise ValueError(f"delay_ms must be in 0..{MAX_DELAY_MS}")
    steps = [list(parse_step(expr)) for expr in exprs]
    return {"type": "key", "steps": steps, "delay_ms": delay_ms}


def _norm_media_binding(value) -> dict:
    if isinstance(value, bool):
        raise ValueError("media usage must be a name or integer")
    if isinstance(value, int):
        usage = _as_uint(value, "media usage", 0, 0xFFFF)
    elif isinstance(value, str):
        key = value.strip().lower().replace("-", "_").replace(" ", "_")
        if key in MEDIA_CODES:
            usage = MEDIA_CODES[key]
        elif key.startswith("0x"):
            usage = _as_uint(int(key, 16), "media usage", 0, 0xFFFF)
        else:
            raise ValueError(f"unknown media action {value!r}")
    else:
        raise ValueError("media binding needs an action name or usage code")
    return {"type": "media", "usage": usage}


def _norm_mouse_binding(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("mouse binding must be an object")
    action = str(value.get("action", "")).lower()
    mods = _parse_mods(value.get("mods"))
    if action == "click":
        buttons = _parse_buttons(value.get("buttons", value.get("button", "left")))
        return {"type": "mouse", "action": "click", "buttons": buttons, "mods": mods}
    if action == "wheel":
        delta = _as_uint(value.get("delta", value.get("wheel")), "wheel delta", -128, 127)
        return {"type": "mouse", "action": "wheel", "delta": delta, "mods": mods}
    if action in ("move", "drag"):
        dx = _as_uint(value.get("dx", 0), "dx", -128, 127)
        dy = _as_uint(value.get("dy", 0), "dy", -128, 127)
        if action == "drag":
            buttons = _parse_buttons(value.get("buttons", value.get("button", "left")))
        else:
            buttons = _parse_buttons(value.get("buttons", value.get("button")))
        return {"type": "mouse", "action": "move", "buttons": buttons, "dx": dx, "dy": dy, "mods": mods}
    raise ValueError("mouse action must be click, wheel, move or drag")


def normalize_binding(value) -> dict:
    """Turn a config value into the canonical binding dict."""
    if value is None:
        return {"type": "none"}
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("empty binding string")
        lower = text.lower()
        if lower == "none":
            return {"type": "none"}
        if lower.startswith("media:"):
            return _norm_media_binding(text.split(":", 1)[1])
        if lower.startswith("text:"):
            return {"type": "key", "steps": text_to_steps(text[5:]), "delay_ms": 0}
        return _norm_key_binding(text, 0)
    if isinstance(value, (list, tuple)):
        return _norm_key_binding(value, 0)
    if isinstance(value, dict):
        typ = str(value.get("type", "")).lower()
        if not typ:
            if "media" in value:
                typ = "media"
            elif "action" in value and "type" not in value:
                typ = "mouse"
            else:
                raise ValueError("binding object needs a 'type'")
        if typ == "none":
            return {"type": "none"}
        if typ in ("key", "macro"):
            steps = value.get("keys", value.get("steps"))
            return _norm_key_binding(steps, value.get("delay_ms", 0))
        if typ == "media":
            return _norm_media_binding(value.get("action", value.get("usage", value.get("media"))))
        if typ == "mouse":
            return _norm_mouse_binding(value)
        if typ == "text":
            if value.get("delay_ms", 0):
                raise ValueError("delay_ms is not supported on text bindings")
            return {"type": "key", "steps": text_to_steps(str(value.get("text", ""))), "delay_ms": 0}
        raise ValueError(f"unknown binding type {typ!r}")
    raise ValueError(f"unsupported binding value {value!r}")


def _media_label(usage: int) -> str:
    if usage in _MEDIA_CANON:
        return f"media:{_MEDIA_CANON[usage]}"
    return None


def binding_to_json(binding):
    """Present a canonical binding as the JSON value accepted by configs."""
    if binding is None or binding.get("type") == "none":
        return None
    typ = binding["type"]
    if typ == "key":
        steps = binding["steps"]
        labels = [step_label(mods, code) for mods, code in steps]
        delay = binding.get("delay_ms", 0)
        if len(labels) == 1 and not delay:
            return labels[0]
        out = {"type": "key", "keys": labels}
        if delay:
            out["delay_ms"] = delay
        return out
    if typ == "media":
        usage = binding["usage"]
        if usage in _MEDIA_CANON:
            return f"media:{_MEDIA_CANON[usage]}"
        return {"type": "media", "usage": usage}
    if typ == "mouse":
        action = binding["action"]
        mods = [name for bit, name in MOD_CANON if binding.get("mods", 0) & bit]
        if action == "click":
            buttons = binding["buttons"]
            out = {"type": "mouse", "action": "click"}
            if buttons in BUTTON_NAMES:
                out["button"] = BUTTON_NAMES[buttons]
            else:
                out["buttons"] = buttons
            if mods:
                out["mods"] = mods
            return out
        if action == "wheel":
            out = {"type": "mouse", "action": "wheel", "delta": binding["delta"]}
            if mods:
                out["mods"] = mods
            return out
        if action == "move":
            buttons = binding.get("buttons", 0)
            if buttons:
                out = {"type": "mouse", "action": "drag"}
                if buttons in BUTTON_NAMES:
                    out["button"] = BUTTON_NAMES[buttons]
                else:
                    out["buttons"] = buttons
            else:
                out = {"type": "mouse", "action": "move"}
            out["dx"] = binding.get("dx", 0)
            out["dy"] = binding.get("dy", 0)
            if mods:
                out["mods"] = mods
            return out
    return binding


def encode_record(slot: int, layer: int, binding: dict) -> list[int]:
    """Build the 0xFE record payload (unpadded; transport pads to 64)."""
    if slot not in SLOT_NAMES:
        raise ValueError(f"slot {slot} is not part of the 12-key/3-knob layout")
    if layer not in (1, 2, 3):
        raise ValueError(f"layer must be 1..3 (got {layer})")
    head = [0xFE, slot, layer]
    typ = binding.get("type")
    if typ == "none":
        # An unbound key is stored as type 1, one step, pair (0, 0).
        return head + [1, 0, 0, 0, 0, 0, 1, 0, 0]
    if typ == "key":
        steps = binding["steps"]
        if not steps:
            raise ValueError("key binding has no steps")
        if len(steps) > MAX_STEPS:
            raise ValueError(f"too many steps ({len(steps)} > {MAX_STEPS})")
        count = 0 if (len(steps) == 1 and steps[0][1] == 0) else len(steps)
        out = head + [1, 0, 0, 0, 0, 0, count]
        for mods, code in steps:
            out += [mods & 0xFF, code & 0xFF]
        if len(out) > REPORT_SIZE:
            raise ValueError("key record does not fit in 64 bytes")
        return out
    if typ == "media":
        usage = binding["usage"]
        return head + [2, 0, 0, 0, 0, 0, 0, usage & 0xFF, (usage >> 8) & 0xFF]
    if typ == "mouse":
        action = binding["action"]
        mods = binding.get("mods", 0) & 0xFF
        if action == "click":
            return head + [3, 0, 0, 0, 0, 0, 0x01, mods, binding.get("buttons", 1) & 0xFF]
        if action == "wheel":
            return head + [3, 0, 0, 0, 0, 0, 0x03, mods, 0, 0, 0, binding["delta"] & 0xFF]
        if action == "move":
            return head + [3, 0, 0, 0, 0, 0, 0x05, mods, binding.get("buttons", 0) & 0xFF,
                           binding.get("dx", 0) & 0xFF, binding.get("dy", 0) & 0xFF]
    raise ValueError(f"cannot encode binding type {typ!r}")


def encode_delay_record(slot: int, layer: int, delay_ms: int) -> list[int]:
    if not 0 < delay_ms <= MAX_DELAY_MS:
        raise ValueError(f"delay must be 1..{MAX_DELAY_MS} ms")
    return [0xFE, slot, layer, 5, delay_ms & 0xFF, (delay_ms >> 8) & 0xFF]


def _signed(b: int) -> int:
    return b - 256 if b & 0x80 else b


def decode_record(payload) -> dict | None:
    """Decode a 64-byte 0xFA/0xFE payload into a canonical binding (or None)."""
    data = bytes(payload)
    if len(data) < REPORT_SIZE:
        data = data + bytes(REPORT_SIZE - len(data))
    if data[0] not in (0xFA, 0xFE):
        raise ValueError(f"not a config record (first byte 0x{data[0]:02x})")
    typ = data[3]
    if typ == 1:
        count = data[9]
        n = count if count else 1
        n = min(n, MAX_STEPS)
        steps = []
        for i in range(n):
            mods, code = data[10 + 2 * i], data[11 + 2 * i]
            if mods == 0 and code == 0:
                continue
            steps.append([mods, code])
        if not steps:
            return None
        return {"type": "key", "steps": steps, "delay_ms": 0}
    if typ == 2:
        usage = data[10] | (data[11] << 8)
        if not usage:
            return None
        return {"type": "media", "usage": usage}
    if typ == 3:
        action = data[9]
        mods = data[10]
        buttons = data[11]
        if action == 0x01:
            return {"type": "mouse", "action": "click", "buttons": buttons, "mods": mods}
        if action == 0x03:
            return {"type": "mouse", "action": "wheel", "delta": _signed(data[14]), "mods": mods}
        if action == 0x04:
            # Firmware quirk observed on this 2025 unit: both click and wheel
            # records read back with action byte 0x04, though writes accept
            # 0x01 for click and 0x03 for wheel. Tell them apart by the payload:
            # click keeps the button mask at [11], wheel keeps the signed delta
            # at [14].
            if _signed(data[14]) != 0 or buttons == 0:
                return {"type": "mouse", "action": "wheel", "delta": _signed(data[14]), "mods": mods}
            return {"type": "mouse", "action": "click", "buttons": buttons, "mods": mods}
        if action == 0x05:
            return {"type": "mouse", "action": "move", "buttons": buttons,
                    "dx": _signed(data[12]), "dy": _signed(data[13]), "mods": mods}
        return {"type": "raw", "record": data.hex()}
    if typ == 0:
        return None
    return {"type": "raw", "record": data.hex()}


def binding_matches(desired: dict | None, current: dict | None) -> bool:
    """Compare canonical bindings, ignoring inter-step delay (not readable)."""
    def strip(b):
        if b is None or b.get("type") == "none":
            return None
        if b.get("type") == "raw":
            return b
        return {k: v for k, v in b.items() if k != "delay_ms"}
    return strip(desired) == strip(current)


def led_code(mode: str, color: str = "white") -> int:
    mkey = str(mode).lower()
    if mkey not in LED_MODES:
        raise ValueError(f"unknown LED mode {mode!r} (use {', '.join(sorted(LED_MODES))})")
    mode_code = LED_MODES[mkey]
    ckey = str(color).lower()
    if ckey not in LED_COLORS:
        raise ValueError(f"unknown LED color {color!r} (use {', '.join(LED_COLORS)})")
    color_code = LED_COLORS[ckey]
    if mode_code == 0:
        return 0
    if mode_code == 5:
        return 5
    if mode_code == 1 and color_code == 0:
        return 5
    return ((color_code & 0x0F) << 4) | mode_code


def normalize_led(value) -> dict:
    if isinstance(value, str):
        code = led_code(value, "white")
        return {"mode": value, "color": "white", "code": code}
    if not isinstance(value, dict):
        raise ValueError("led must be an object like {\"mode\": \"steady\", \"color\": \"blue\"}")
    mode = str(value.get("mode", "off"))
    color = str(value.get("color", "white"))
    code = led_code(mode, color)
    return {"mode": mode, "color": color, "code": code}


# ---------------------------------------------------------------------------
# USB transport
# ---------------------------------------------------------------------------


class Macropad:
    def __init__(self, dev, info: dict):
        self.dev = dev
        self.info = info
        self.serial = info.get("serial_number") or None
        self.path = info.get("path")

    @classmethod
    def open(cls, vid: int = VENDOR_ID, pid: int = PRODUCT_ID) -> "Macropad":
        if hid is None:
            raise MpadError("Python package 'hidapi' is not installed. Run: python -m pip install hidapi")
        try:
            candidates = list(hid.enumerate(vid, pid))
        except Exception as exc:  # pragma: no cover - OS-specific
            raise MpadError(f"HID enumeration failed: {exc}") from exc
        configs = [d for d in candidates
                   if d.get("usage_page") == CONFIG_USAGE_PAGE and d.get("usage") == CONFIG_USAGE]
        if not configs:
            hint = ""
            if any(d.get("product_string") == "MINI_KEYBOARD" for d in hid.enumerate()):
                hint = " The Bluetooth keyboard is visible, but configuration needs the USB-C data cable."
            raise MpadError(
                f"Macropad USB config interface {vid:04x}:{pid:04x} not found "
                f"(usage {CONFIG_USAGE_PAGE:04x}/{CONFIG_USAGE:04x}).{hint}"
            )
        configs.sort(key=lambda d: d.get("interface_number", 0))
        info = configs[0]
        dev = hid.device()
        try:
            dev.open_path(info["path"])
        except Exception as exc:
            raise MpadError(
                f"Could not open HID interface {info['path']!r}: {exc}. "
                "Close the vendor MINI_KEYBOARD app if it is running."
            ) from exc
        return cls(dev, info)

    def close(self) -> None:
        try:
            self.dev.close()
        except Exception:
            pass

    def __enter__(self) -> "Macropad":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- low level ---------------------------------------------------------

    def _write(self, payload) -> None:
        data = bytes(payload)
        if len(data) > REPORT_SIZE:
            raise MpadError(f"report payload is {len(data)} bytes, limit is {REPORT_SIZE}")
        data = data.ljust(REPORT_SIZE, b"\x00")
        try:
            n = self.dev.write(bytes([REPORT_ID]) + data)
        except Exception as exc:
            raise MpadError(f"HID write failed: {exc}") from exc
        if not n or n < 0:
            raise MpadError("HID write returned an error")
        time.sleep(0.006)

    def _read(self, timeout_ms: int) -> bytes | None:
        try:
            raw = self.dev.read(REPORT_SIZE + 1, timeout_ms)
        except Exception as exc:
            raise MpadError(f"HID read failed: {exc}") from exc
        if not raw:
            return None
        raw = bytes(raw)
        if len(raw) == REPORT_SIZE + 1 and raw[0] == REPORT_ID:
            return raw[1:]
        if len(raw) == REPORT_SIZE:
            return raw
        return None

    def drain(self) -> None:
        # NOTE: hidapi on Windows blocks forever when read() is called with a
        # zero timeout (observed with hidapi 0.15.0). 1 ms is effectively
        # non-blocking here and returns immediately when the queue is empty.
        for _ in range(256):
            if self._read(1) is None:
                break

    # -- protocol ----------------------------------------------------------

    def identify(self) -> tuple[int, int]:
        self.drain()
        self._write([0xFB, 0xFB, 0xFB])
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            resp = self._read(150)
            if resp is not None and resp[0] == 0xFB:
                keys, knobs = resp[1], resp[2]
                if not (1 <= keys <= 15 and 1 <= knobs <= 3):
                    raise MpadError(f"implausible layout from 0xFB: {keys} keys, {knobs} knobs")
                return keys, knobs
        raise MpadError("device did not answer the identify command (0xFB); is it really a ch57x-1 pad?")

    def read_layer(self, keys: int, knobs: int, layer: int) -> dict[int, bytes]:
        want_slots = set(range(1, keys + 1)) | {
            KNOB_BASE + 3 * k + a for k in range(knobs) for a in range(3)
        }
        self.drain()
        self._write([0xFA, keys, knobs, layer])
        records: dict[int, bytes] = {}
        deadline = time.monotonic() + 2.5
        quiet_since = None
        while time.monotonic() < deadline and len(records) < len(want_slots):
            resp = self._read(120)
            if resp is None:
                if records:
                    if quiet_since is None:
                        quiet_since = time.monotonic()
                    elif time.monotonic() - quiet_since > 0.5:
                        break
                continue
            quiet_since = None
            if resp[0] != 0xFA or resp[2] != layer:
                continue
            slot = resp[1]
            if slot in want_slots:
                records[slot] = resp
        if len(records) != len(want_slots):
            missing = sorted(want_slots - set(records))
            raise MpadError(
                f"read layer {layer}: got {len(records)}/{len(want_slots)} records; missing slots {missing}"
            )
        return records

    def read_all(self, keys: int, knobs: int) -> list[dict[int, bytes]]:
        return [self.read_layer(keys, knobs, layer) for layer in (1, 2, 3)]

    def write_binding(self, slot: int, layer: int, binding: dict, include_delay: bool = True) -> None:
        record = encode_record(slot, layer, binding)
        self._write(record)
        delay = binding.get("delay_ms", 0) if binding.get("type") == "key" else 0
        if include_delay and delay:
            self._write(encode_delay_record(slot, layer, delay))
        self._write([0xAA, 0xAA])
        self._write([0xFD, 0xFE, 0xFF])
        self._write([0xAA, 0xAA])

    def write_led(self, layer: int, code: int) -> None:
        self._write([0xFE, 0xB0, layer, 0x08, 0, 0, 0, 0, 0, 0x01, 0x00, code & 0xFF])
        self._write([0xFD, 0xFE, 0xFF])


# ---------------------------------------------------------------------------
# Config / device-operation helpers
# ---------------------------------------------------------------------------


def load_config(path: str | Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise MpadError(f"cannot read config {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise MpadError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("layers"), list):
        raise MpadError("config needs a top-level 'layers' array")
    return data


def normalize_layers(data: dict) -> list[dict]:
    layers_in = data.get("layers")
    if not isinstance(layers_in, list):
        raise MpadError("config needs a 'layers' array with 1..3 layers")
    if not 1 <= len(layers_in) <= N_LAYERS:
        raise MpadError(f"config has {len(layers_in)} layers; the pad has {N_LAYERS}")
    out = []
    for idx, layer in enumerate(layers_in, start=1):
        if not isinstance(layer, dict):
            raise MpadError(f"layer {idx} must be an object")
        raw_bindings = layer.get("bindings", {})
        if not isinstance(raw_bindings, dict):
            raise MpadError(f"layer {idx} 'bindings' must be an object")
        bindings = {}
        for name, value in raw_bindings.items():
            key = str(name).strip().lower()
            if key not in NAME_TO_SLOT:
                raise MpadError(
                    f"layer {idx}: unknown control {name!r}; use k1..k{KEYS} or "
                    f"knob1..{KNOBS}_{{ccw,press,cw}}"
                )
            try:
                bindings[NAME_TO_SLOT[key]] = normalize_binding(value)
            except (ValueError, MpadError) as exc:
                raise MpadError(f"layer {idx}, {key}: {exc}") from exc
        led = None
        if layer.get("led") is not None:
            try:
                led = normalize_led(layer["led"])
            except ValueError as exc:
                raise MpadError(f"layer {idx}, led: {exc}") from exc
        out.append({"layer": idx, "name": layer.get("name", f"Layer {idx}"),
                    "bindings": bindings, "led": led})
    return out


def decode_layers(raw_layers: list[dict[int, bytes]]) -> tuple[list[dict], list[list[tuple[int, bytes]]]]:
    decoded = []
    raw_list = []
    for records in raw_layers:
        layer_bindings = {}
        raw_entries = []
        for slot in EXPECTED_SLOTS:
            payload = records[slot]
            raw_entries.append((slot, payload))
            try:
                layer_bindings[slot] = decode_record(payload)
            except ValueError as exc:
                layer_bindings[slot] = {"type": "raw", "record": payload.hex(), "error": str(exc)}
        decoded.append(layer_bindings)
        raw_list.append(raw_entries)
    return decoded, raw_list


def _read_device_layers(dev: Macropad) -> tuple[list[dict], list[list[tuple[int, bytes]]], tuple[int, int]]:
    keys, knobs = dev.identify()
    if (keys, knobs) != (KEYS, KNOBS):
        raise MpadError(
            f"pad reports {keys} keys / {knobs} knobs; this tool is for the 12-key/3-knob layout"
        )
    raw_layers = dev.read_all(keys, knobs)
    decoded, raw_list = decode_layers(raw_layers)
    return decoded, raw_list, (keys, knobs)


def _slot_label(slot: int) -> str:
    return SLOT_NAMES.get(slot, f"slot {slot}")


def _binding_label(binding) -> str:
    j = binding_to_json(binding)
    if j is None:
        return "none"
    if isinstance(j, str):
        return j
    return json.dumps(j, separators=(",", ":"))


def _describe_binding(binding) -> str:
    if binding is None or binding.get("type") == "none":
        return "none"
    typ = binding["type"]
    if typ == "key":
        steps = [step_label(m, c) for m, c in binding["steps"]]
        text = ",".join(steps)
        if binding.get("delay_ms"):
            text += f" (delay {binding['delay_ms']} ms)"
        return text
    if typ == "media":
        return f"media:{_MEDIA_CANON.get(binding['usage'], hex(binding['usage']))}"
    if typ == "mouse":
        a = binding["action"]
        if a == "click":
            b = binding.get("buttons", 0)
            return f"mouse click {BUTTON_NAMES.get(b, b)}"
        if a == "wheel":
            return f"mouse wheel {binding['delta']:+d}"
        if a == "move":
            b = binding.get("buttons", 0)
            return f"mouse {'drag' if b else 'move'} dx={binding.get('dx', 0)} dy={binding.get('dy', 0)}"
    return _binding_label(binding)


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------


def _open_and_identify() -> tuple[Macropad, int, int]:
    dev = Macropad.open()
    try:
        keys, knobs = dev.identify()
    except Exception:
        dev.close()
        raise
    if (keys, knobs) != (KEYS, KNOBS):
        dev.close()
        raise MpadError(
            f"pad reports {keys} keys / {knobs} knobs; this tool is for 12 keys / 3 knobs"
        )
    return dev, keys, knobs


def cmd_info(_args) -> int:
    dev, keys, knobs = _open_and_identify()
    try:
        print(f"Device:     USB {VENDOR_ID:04x}:{PRODUCT_ID:04x}  ({dev.info.get('product_string') or 'USB Composite Device'})")
        print(f"Serial:     {dev.serial or 'n/a'}")
        print(f"Config HID: path={dev.path!r}")
        print(f"Geometry:   {keys} keys, {knobs} knobs, {N_LAYERS} hardware layers")
        print(f"Protocol:   ch57x-1 (report id 0x03, 64-byte payloads)")
        print(f"Controls:   {', '.join(f'{s}={n}' for s, n in sorted(SLOT_NAMES.items()))}")
    finally:
        dev.close()
    return 0


def cmd_read(args) -> int:
    dev, keys, knobs = _open_and_identify()
    try:
        decoded, _raw, _ = _read_device_layers(dev)
    finally:
        dev.close()
    out = {
        "device": {"vendor_id": VENDOR_ID, "product_id": PRODUCT_ID,
                   "serial_number": dev.serial, "keys": keys, "knobs": knobs},
        "layers": [],
    }
    for idx, layer in enumerate(decoded, start=1):
        bindings = {}
        for slot in EXPECTED_SLOTS:
            b = layer.get(slot)
            if b is not None and b.get("type") != "none":
                name = _slot_label(slot)
                bindings[name] = binding_to_json(b) if b.get("type") != "raw" else b
        out["layers"].append({"name": f"Layer {idx}", "bindings": bindings})
    text = json.dumps(out, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_backup(args) -> int:
    dev, keys, knobs = _open_and_identify()
    try:
        decoded, raw_layers, _ = _read_device_layers(dev)
        serial = dev.serial or "unknown"
    finally:
        dev.close()
    now = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    out = {
        "format": 1,
        "captured": now,
        "device": {
            "vendor_id": VENDOR_ID, "product_id": PRODUCT_ID,
            "serial_number": serial, "keys": keys, "knobs": knobs,
            "protocol": "ch57x-1", "report_id": 0x03, "report_size": REPORT_SIZE,
            "note": "raw records are 64-byte 0xFA payloads without the 0x03 report id; "
                    "LED state and inter-step delays are not reported by 0xFA",
        },
        "layers": [],
    }
    for idx in range(N_LAYERS):
        raw = {str(slot): payload.hex() for slot, payload in raw_layers[idx]}
        decoded_here = {}
        for slot in EXPECTED_SLOTS:
            b = decoded[idx].get(slot)
            if b is not None and b.get("type") not in (None, "none"):
                decoded_here[SLOT_NAMES[slot]] = binding_to_json(b) if b.get("type") != "raw" else b
        out["layers"].append({"layer": idx + 1, "bindings": decoded_here, "raw_records": raw})
    text = json.dumps(out, indent=2) + "\n"
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"Backed up {N_LAYERS} layers ({sum(len(x) for x in raw_layers)} records) to {path}")
    else:
        sys.stdout.write(text)
    return 0


def _plan_apply(device_decoded: list[dict], config_layers: list[dict], force: bool):
    """Return (writes, led_writes, unchanged count)."""
    writes = []
    led_writes = []
    unchanged = 0
    for layer_cfg in config_layers:
        li = layer_cfg["layer"] - 1
        current_layer = device_decoded[li]
        for slot, desired in layer_cfg["bindings"].items():
            cur = current_layer.get(slot)
            # A delay is not readable; if desired asks for one, always write it.
            needs_delay = desired.get("type") == "key" and desired.get("delay_ms", 0) > 0
            same = binding_matches(desired, cur) and not needs_delay
            if same and not force:
                unchanged += 1
                continue
            writes.append((li + 1, slot, cur, desired))
        if layer_cfg["led"] is not None:
            led_writes.append((layer_cfg["layer"], layer_cfg["led"]))
    return writes, led_writes, unchanged


def cmd_apply(args) -> int:
    data = load_config(args.config)
    layers_cfg = normalize_layers(data)
    dev, keys, knobs = _open_and_identify()
    try:
        decoded, _raw_layers, _ = _read_device_layers(dev)
        writes, led_writes, unchanged = _plan_apply(decoded, layers_cfg, args.force)
        if not writes and not led_writes:
            print(f"Nothing to do: {unchanged} configured binding(s) already match the device.")
            return 0
        for layer, slot, cur, desired in writes:
            print(f"  L{layer} {_slot_label(slot):<11} {_describe_binding(cur)} -> {_describe_binding(desired)}")
        for layer, led in led_writes:
            print(f"  L{layer} LED         -> {led['mode']}/{led['color']} (code 0x{led['code']:02x})")
        if unchanged:
            print(f"  ({unchanged} binding(s) already up to date, left untouched)")
        if args.dry_run:
            print(f"Dry run: {len(writes)} binding(s), {len(led_writes)} LED setting(s) would be written.")
            return 0
        for layer, slot, _cur, desired in writes:
            dev.write_binding(slot, layer, desired)
        for layer, led in led_writes:
            dev.write_led(layer, led["code"])
        time.sleep(0.15)
        if args.no_verify:
            print(f"Wrote {len(writes)} binding(s) and {len(led_writes)} LED setting(s); verification skipped.")
            return 0
        # Read back and verify everything this run wrote.
        decoded_after, _raw_after, _ = _read_device_layers(dev)
        failures = []
        for layer, slot, _cur, desired in writes:
            cur = decoded_after[layer - 1].get(slot)
            if cur is not None and cur.get("type") == "raw":
                failures.append((layer, slot, desired, cur))
            elif not binding_matches(desired, cur):
                failures.append((layer, slot, desired, cur))
        if failures:
            print("VERIFY FAILED:", file=sys.stderr)
            for layer, slot, desired, cur in failures:
                print(f"  L{layer} {_slot_label(slot)}: wanted {_describe_binding(desired)}, read back {_describe_binding(cur)}",
                      file=sys.stderr)
            return 1
        print(f"Wrote {len(writes)} binding(s), {len(led_writes)} LED setting(s); "
              f"bindings verified by reading the device back.")
        if led_writes:
            print("Note: LED settings are write-only and cannot be verified by read-back.")
        if any(d.get("type") == "key" and d.get("delay_ms", 0) > 0 for _l, _s, _c, d in writes):
            print("Note: inter-step delays were written but cannot be read back (0xFA does not report them).")
        return 0
    finally:
        dev.close()


def cmd_verify(args) -> int:
    data = load_config(args.config)
    layers_cfg = normalize_layers(data)
    dev, keys, knobs = _open_and_identify()
    try:
        decoded, _raw_layers, _ = _read_device_layers(dev)
    finally:
        dev.close()
    failures = 0
    checked = 0
    for layer_cfg in layers_cfg:
        layer = layer_cfg["layer"]
        for slot, desired in layer_cfg["bindings"].items():
            checked += 1
            cur = decoded[layer - 1].get(slot)
            if cur is not None and cur.get("type") == "raw":
                ok = False
            else:
                ok = binding_matches(desired, cur)
            if not ok:
                failures += 1
                print(f"MISMATCH L{layer} {_slot_label(slot)}: wanted {_describe_binding(desired)}, "
                      f"device has {_describe_binding(cur)}")
    if any(c["led"] is not None for c in layers_cfg):
        print("Note: LED settings are write-only on this firmware and were not verified.")
    if failures:
        print(f"FAILED: {failures} of {checked} configured binding(s) differ.")
        return 1
    print(f"OK: all {checked} configured binding(s) match the device.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mpad.py",
        description="Configure a 12-key / 3-knob MINI_KEYBOARD macropad (USB 1189:8840, ch57x-1 protocol).",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("info", help="identify the USB device and its geometry")
    sp.set_defaults(func=cmd_info)

    sp = sub.add_parser("read", help="read the current keymap as JSON")
    sp.add_argument("-o", "--output", help="write JSON to this file instead of stdout")
    sp.set_defaults(func=cmd_read)

    sp = sub.add_parser("backup", help="read and save a raw backup of all three layers")
    sp.add_argument("-o", "--output", help="output JSON path (default: stdout)")
    sp.set_defaults(func=cmd_backup)

    sp = sub.add_parser("apply", help="apply a JSON keymap (writes changed bindings, then verifies)")
    sp.add_argument("config", help="path to keymap JSON")
    sp.add_argument("--dry-run", action="store_true", help="show what would change without writing")
    sp.add_argument("--force", action="store_true", help="rewrite every binding listed in the config")
    sp.add_argument("--no-verify", action="store_true", help="skip the read-back check")
    sp.set_defaults(func=cmd_apply)

    sp = sub.add_parser("verify", help="compare a JSON keymap against the device (read-only)")
    sp.add_argument("config", help="path to keymap JSON")
    sp.set_defaults(func=cmd_verify)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except MpadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
