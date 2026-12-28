"""Phantom-key signal map for the 12-key / 3-knob macropad.

The CH57x firmware does not expose its live layer over USB, so the tray agent
owns the layers instead. Each hardware layer is programmed with the same
"signal" bindings: the pad emits phantom F-keys (F13-F24) and the agent turns
them back into real actions for the current software layer.

Signals
-------
* k1..k11 send F13..F23 directly (single keys, so hold/repeat still works).
* k12 and the nine knob actions send F24 followed by one token F13..F22.

The agent filters Raw Input to the pad's device paths, so it never reacts to
the same F-keys from a normal keyboard. The F-keys still reach the foreground
application unless suppressed; F13-F24 are unbound in virtually all Windows
software.
"""

from __future__ import annotations

import time
from typing import Dict, Optional

from mpad import (
    KNOB_ACTIONS,
    MAX_STEPS,
    N_LAYERS,
    normalize_binding,
)

# Windows virtual-key codes for F13..F24 (US layout).
VK_F13 = 0x7C
VK_F24 = 0x87
VK_FKEY = {13 + i: VK_F13 + i for i in range(12)}

SINGLE_SIGNALS: Dict[int, str] = {
    VK_FKEY[13 + (i - 1)]: f"k{i}" for i in range(1, 12)
}
PREFIX_VK = VK_FKEY[24]
# F24 <token> -> control
TOKEN_SIGNALS: Dict[int, str] = {
    VK_FKEY[13]: "k12",
    VK_FKEY[14]: "knob1_ccw",
    VK_FKEY[15]: "knob1_press",
    VK_FKEY[16]: "knob1_cw",
    VK_FKEY[17]: "knob2_ccw",
    VK_FKEY[18]: "knob2_press",
    VK_FKEY[19]: "knob2_cw",
    VK_FKEY[20]: "knob3_ccw",
    VK_FKEY[21]: "knob3_press",
    VK_FKEY[22]: "knob3_cw",
}

# The authority for what gets flashed to the pad. Keep keys in physical-UI
# order so generated files are readable.
CONTROL_ORDER = [
    "k1", "k2", "k3", "k4", "k5", "k6", "k7", "k8", "k9", "k10", "k11", "k12",
    "knob1_ccw", "knob1_press", "knob1_cw",
    "knob2_ccw", "knob2_press", "knob2_cw",
    "knob3_ccw", "knob3_press", "knob3_cw",
]

SIGNAL_BINDINGS: Dict[str, dict] = {}
for _i in range(1, 12):
    SIGNAL_BINDINGS[f"k{_i}"] = normalize_binding(f"f{12 + _i}")  # k1->f13 .. k11->f23
SIGNAL_BINDINGS["k12"] = normalize_binding(["f24", "f13"])
for _key_num in range(1, 4):
    for _j, _action in enumerate(KNOB_ACTIONS):
        SIGNAL_BINDINGS[f"knob{_key_num}_{_action}"] = normalize_binding(
            ["f24", f"f{13 + 1 + 3 * (_key_num - 1) + _j}"]
        )

assert set(SIGNAL_BINDINGS) == set(CONTROL_ORDER), "signal map must cover every control"
for _binding in SIGNAL_BINDINGS.values():
    assert _binding["type"] == "key" and len(_binding["steps"]) <= MAX_STEPS


class SignalDecoder:
    """Decode F13-F24 presses seen from the pad into a control name.

    F24 is an arming prefix; the next token keydown selects a control. Keyups
    are ignored. If the token does not arrive inside the timeout, the prefix is
    dropped.
    """

    def __init__(self, prefix_timeout: float = 1.0):
        self.prefix_timeout = prefix_timeout
        self._prefix_until = 0.0

    def reset(self) -> None:
        self._prefix_until = 0.0

    def feed(self, vk: int, down: bool, now: Optional[float] = None) -> Optional[str]:
        if not down:
            return None
        if now is None:
            now = time.monotonic()
        if vk == PREFIX_VK:
            self._prefix_until = now + self.prefix_timeout
            return None
        if self._prefix_until:
            if now <= self._prefix_until:
                control = TOKEN_SIGNALS.get(vk)
                self._prefix_until = 0.0
                if control is not None:
                    return control
            else:
                self._prefix_until = 0.0
        if vk in SINGLE_SIGNALS:
            return SINGLE_SIGNALS[vk]
        return None


def build_signal_keymap(led_color: str = "blue") -> dict:
    """The config that is written to the pad over USB for all 3 hardware layers.

    All layers are identical so the side Layer button cannot desynchronise
    anything; it becomes inert for mode selection.
    """
    layers = []
    for idx in range(1, N_LAYERS + 1):
        layers.append(
            {
                "name": f"Signals {idx}",
                "led": {"mode": "steady", "color": led_color},
                "bindings": {
                    control: _binding_to_json(SIGNAL_BINDINGS[control])
                    for control in CONTROL_ORDER
                },
            }
        )
    return {
        "layers": layers,
    }


def _binding_to_json(binding: dict):
    # Avoid importing the full mpad GUI-facing helper; signals are either a
    # plain F-key string or a two-key list.
    steps = binding["steps"]
    names = [_hid_to_fkey(code) for _mods, code in steps]
    if len(names) == 1:
        return names[0]
    return {"type": "key", "keys": names}


_FKEY_BY_HID = {0x68 + i: f"f{13 + i}" for i in range(12)}


def _hid_to_fkey(code: int) -> str:
    try:
        return _FKEY_BY_HID[code]
    except KeyError as exc:  # pragma: no cover - invariant guard
        raise ValueError(f"not a phantom F-key usage: 0x{code:02x}") from exc
