"""Physical layout and passive layer inference for the rotated macropad.

The pad is used with the vendor manual's layout rotated 90 degrees
counterclockwise:

    [Knob 1 small] [Knob 2 small] [Knob 3 BIG]
    [Key 1]        [Key 2]        [Key 3]
    [Key 4]        [Key 5]        [Key 6]
    [Key 7]        [Key 8]        [Key 9]
    [Key 10]       [Key 11]       [Key 12]

Firmware slot names stay in the vendor's canonical (unrotated) orientation.
The mapping from visible positions to firmware slots is KEY_ROWS below.
"""

from __future__ import annotations

from typing import Dict, Iterable, Optional

import mpad
import tray_actions

# Visible top-to-bottom, left-to-right; values are firmware control names.
KEY_ROWS: tuple[tuple[str, str, str], ...] = (
    ("k4", "k8", "k12"),
    ("k3", "k7", "k11"),
    ("k2", "k6", "k10"),
    ("k1", "k5", "k9"),
)

KEY_DESCRIPTIONS = (
    "top-left", "top-middle", "top-right",
    "second-row left", "second-row middle", "second-row right",
    "third-row left", "third-row middle", "third-row right",
    "bottom-left", "bottom-middle", "bottom-right",
)

# (control prefix, display name, is_big, descriptive size)
KNOBS = (
    ("knob1", "Knob 1", False, "small"),
    ("knob2", "Knob 2", False, "small"),
    ("knob3", "Knob 3", True, "big"),
)

KNOB_ACTIONS = ("ccw", "press", "cw")
KNOB_ACTION_GLYPH = {"ccw": "↺", "press": "●", "cw": "↻"}


def key_positions() -> list[dict]:
    """Reading-order positions (Key 1..12) with firmware slots and labels."""
    out = []
    n = 0
    for row in KEY_ROWS:
        for control in row:
            out.append({
                "number": n + 1,
                "control": control,
                "slot": mpad.NAME_TO_SLOT[control],
                "description": KEY_DESCRIPTIONS[n],
            })
            n += 1
    return out


def display_key_number(control: str) -> int:
    for pos in key_positions():
        if pos["control"] == control:
            return pos["number"]
    raise KeyError(control)


def display_key_position(control: str) -> str:
    for pos in key_positions():
        if pos["control"] == control:
            return pos["description"]
    raise KeyError(control)


# ---------------------------------------------------------------------------
# Passive layer inference
# ---------------------------------------------------------------------------

# Raw Input keyboard modifier VK -> mpad modifier bitmask. Both the generic
# and the left/right specific VK are accepted.
RAW_MOD_BITS: Dict[int, int] = {
    0xA2: 0x01, 0x11: 0x01,  # LeftCtrl
    0xA0: 0x02, 0x10: 0x02,  # LeftShift
    0xA4: 0x04, 0x12: 0x04,  # LeftAlt / generic Menu
    0x5B: 0x08,              # LeftWin
    0xA3: 0x10,              # RightCtrl
    0xA1: 0x20,              # RightShift
    0xA5: 0x40,              # RightAlt
    0x5C: 0x80,              # RightWin
}

# If Windows presents consumer keys as keyboard VKs instead of a raw HID
# report, map them back to consumer usages so inference still works.
VK_TO_CONSUMER: Dict[int, int] = {
    0xAD: 0xE2, 0xAF: 0xE9, 0xAE: 0xEA, 0xB3: 0xCD,
    0xB0: 0xB5, 0xB1: 0xB6, 0xB2: 0xB7,
    0xA6: 0x224, 0xA7: 0x225, 0xA8: 0x227, 0xAC: 0x223,
    0xAA: 0x221, 0xAB: 0x22A, 0xB4: 0x18A,
    0xB7: 0x192, 0xB6: 0x196,
}


def build_signatures(normalized_layers: Iterable[dict]) -> Dict[tuple, frozenset[int]]:
    """Map observable input signatures to the set of layers that use them.

    Only single-step keyboard bindings and media bindings are considered.
    Mouse actions and multi-step macros are ignored for layer inference.
    """
    sigs: Dict[tuple, set[int]] = {}
    for layer_no, layer in enumerate(normalized_layers, start=1):
        for binding in layer.get("bindings", {}).values():
            if not isinstance(binding, dict):
                continue
            typ = binding.get("type")
            if typ == "key":
                steps = binding.get("steps", [])
                if len(steps) != 1:
                    continue
                mods, code = steps[0]
                if code == 0:
                    continue
                vk = tray_actions.HID_TO_VK.get(code)
                if vk is None:
                    continue
                sig = ("key", int(mods) & 0xFF, vk)
                sigs.setdefault(sig, set()).add(layer_no)
            elif typ == "media":
                usage = binding.get("usage")
                if usage:
                    sigs.setdefault(("media", int(usage)), set()).add(layer_no)
    return {sig: frozenset(layers) for sig, layers in sigs.items()}


class LayerTracker:
    """Track pad modifier state and infer the active hardware layer."""

    def __init__(self, normalized_layers: Iterable[dict]):
        self.signatures = build_signatures(normalized_layers)
        self.mods = 0

    def rebuild(self, normalized_layers: Iterable[dict]) -> None:
        self.signatures = build_signatures(normalized_layers)
        self.mods = 0

    def lookup(self, sig: tuple) -> Optional[int]:
        layers = self.signatures.get(sig)
        if layers and len(layers) == 1:
            return next(iter(layers))
        return None

    def on_key(self, vk: int, down: bool) -> Optional[int]:
        bit = RAW_MOD_BITS.get(vk)
        if bit is not None:
            if down:
                self.mods |= bit
            else:
                self.mods &= ~bit & 0xFF
            return None
        if not down:
            return None
        layer = self.lookup(("key", self.mods, vk))
        if layer is not None:
            return layer
        consumer = VK_TO_CONSUMER.get(vk)
        if consumer is not None:
            return self.lookup(("media", consumer))
        return None

    def on_consumer(self, usage: int) -> Optional[int]:
        if not usage:
            return None
        return self.lookup(("media", int(usage)))

    def reset_modifiers(self) -> None:
        self.mods = 0
