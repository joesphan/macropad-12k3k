"""Hardware-free tests for the tray, rotated layout, layer inference and keymap store."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import mpad  # noqa: E402
import tray  # noqa: E402
import tray_actions as ta  # noqa: E402
import tray_layers as tl  # noqa: E402


class LayoutTests(unittest.TestCase):
    def test_key_rows_follow_rotated_manual(self):
        # Manual layout rotated 90 degrees counter-clockwise:
        # K1..K4 (manual top row) becomes the left column bottom->top.
        self.assertEqual(tl.KEY_ROWS, (
            ("k4", "k8", "k12"),
            ("k3", "k7", "k11"),
            ("k2", "k6", "k10"),
            ("k1", "k5", "k9"),
        ))

    def test_key_positions_cover_every_physical_key_once(self):
        positions = tl.key_positions()
        self.assertEqual(len(positions), 12)
        self.assertEqual(len({p["control"] for p in positions}), 12)
        self.assertEqual(len({p["slot"] for p in positions}), 12)
        self.assertEqual([p["control"] for p in positions],
                         ["k4", "k8", "k12", "k3", "k7", "k11",
                          "k2", "k6", "k10", "k1", "k5", "k9"])

    def test_reading_order_labels(self):
        self.assertEqual(tl.display_key_number("k4"), 1)
        self.assertEqual(tl.display_key_position("k4"), "top-left")
        self.assertEqual(tl.display_key_number("k9"), 12)
        self.assertEqual(tl.display_key_position("k9"), "bottom-right")

    def test_knobs(self):
        self.assertEqual([k[0] for k in tl.KNOBS], ["knob1", "knob2", "knob3"])
        self.assertEqual([k[2] for k in tl.KNOBS], [False, False, True])
        self.assertEqual([k[3] for k in tl.KNOBS], ["small", "small", "big"])


# modifier bit -> Raw Input modifier VK used by the pad
MOD_BIT_VK = {0x01: 0xA2, 0x02: 0xA0, 0x04: 0xA4, 0x08: 0x5B,
              0x10: 0xA3, 0x20: 0xA1, 0x40: 0xA5, 0x80: 0x5C}


def _feed_key(tracker: tl.LayerTracker, mods: int, vk: int):
    down_vks = [MOD_BIT_VK[b] for b in sorted(MOD_BIT_VK) if mods & b]
    for m in down_vks:
        tracker.on_key(m, True)
    result = tracker.on_key(vk, True)
    tracker.on_key(vk, False)
    for m in reversed(down_vks):
        tracker.on_key(m, False)
    return result


class LayerTrackerTests(unittest.TestCase):
    def setUp(self):
        self.layers = tray.KeymapStore(ROOT / "keymap.json").normalized

    def test_every_main_key_identifies_its_layer(self):
        for layer_no, layer in enumerate(self.layers, start=1):
            for control in [c for row in tl.KEY_ROWS for c in row]:
                binding = layer["bindings"][mpad.NAME_TO_SLOT[control]]
                tracker = tl.LayerTracker(self.layers)
                if binding["type"] == "key":
                    steps = binding["steps"]
                    self.assertEqual(len(steps), 1)
                    mods, code = steps[0]
                    vk = ta.HID_TO_VK[code]
                    got = _feed_key(tracker, mods, vk)
                elif binding["type"] == "media":
                    got = tracker.on_consumer(binding["usage"])
                else:
                    self.skipTest(f"{control} has unsupported binding type {binding['type']}")
                    continue
                self.assertEqual(got, layer_no, f"layer {layer_no} {control}: {binding!r}")

    def test_expected_shortcuts(self):
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(_feed_key(tracker, 0x01, 0x43), 1)  # Ctrl+C layer 1
        self.assertEqual(tracker.mods, 0)
        # Ctrl+C is Layer 1 only; a plain C (no Ctrl) matches nothing.
        self.assertIsNone(tracker.on_key(0x43, True))

    def test_layer2_media_and_alt_arrow(self):
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(tracker.on_consumer(0xB5), 2)       # Previous track
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(_feed_key(tracker, 0x04, 0x25), 2)  # Alt+Left

    def test_layer3_navigation(self):
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(tracker.on_key(0x24, True), 3)  # Home
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(tracker.on_key(0x26, True), 3)  # Up
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(tracker.on_key(0x2E, True), 3)  # Delete
    def test_ctrl_pageup_is_layer3_knob(self):
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(_feed_key(tracker, 0x01, 0x21), 3)  # Ctrl+PgUp (knob1 ccw)

    def test_ambiguous_ctrl_tab_is_not_guessed(self):
        # Ctrl+Tab is a Layer 1 key; make sure no other layer uses it.
        tracker = tl.LayerTracker(self.layers)
        self.assertEqual(_feed_key(tracker, 0x01, 0x09), 1)

    def test_ambiguous_volume_is_ignored(self):
        tracker = tl.LayerTracker(self.layers)
        self.assertIsNone(tracker.on_consumer(0xE9))  # volume up in L1 & L2 knobs

    def test_modifiers_are_cleared_on_release(self):
        tracker = tl.LayerTracker(self.layers)
        tracker.on_key(0xA2, True)
        tracker.on_key(0xA2, False)
        self.assertEqual(tracker.mods, 0)
        # If the modifier state leaked, plain C would look like Ctrl+C.
        self.assertIsNone(tracker.on_key(0x43, True))
        self.assertEqual(_feed_key(tracker, 0x01, 0x43), 1)

    def test_media_not_present_in_layer1_keys(self):
        tracker = tl.LayerTracker(self.layers)
        # Browser home is a Layer 2 key only.
        self.assertEqual(tracker.on_consumer(0x223), 2)
        # Volume up is ambiguous (Layer 1 and Layer 2 knobs).
        self.assertIsNone(tracker.on_consumer(0xE9))
        # Stop is a Layer 2 key only.
        self.assertEqual(tracker.on_consumer(0xB7), 2)

    def test_unknown_key_returns_none(self):
        tracker = tl.LayerTracker(self.layers)
        self.assertIsNone(tracker.on_key(0x5A, True))  # Z without Ctrl
        self.assertIsNone(tracker.on_consumer(0x1234))


class ActionCompilerTests(unittest.TestCase):
    def test_hid_to_vk(self):
        self.assertEqual(ta.hid_to_vk(0x04), 0x41)  # A
        self.assertEqual(ta.hid_to_vk(0x50), 0x25)  # Left arrow
        self.assertEqual(ta.hid_to_vk(0x4C), 0x2E)  # Delete
        self.assertEqual(ta.hid_to_vk(0x68), 0x7C)  # F13
        with self.assertRaises(ta.UnsupportedBinding):
            ta.hid_to_vk(0xFE)

    def test_compile_shortcut(self):
        plan = ta.compile_binding(mpad.normalize_binding("ctrl+shift+esc"))
        self.assertEqual(plan["type"], "key")
        self.assertEqual(plan["steps"], [{"mods": 0x03, "vk": 0x1B, "hid": 0x29}])

    def test_compile_media_and_mouse(self):
        plan = ta.compile_binding(mpad.normalize_binding("media:volume_up"))
        self.assertEqual(plan, {"type": "key", "steps": [{"mods": 0, "vk": 0xAF, "hid": 0}], "delay_ms": 0})
        click = ta.compile_binding(mpad.normalize_binding(
            {"type": "mouse", "action": "click", "button": "middle"}))
        self.assertEqual(click["buttons"], 0x04)

    def test_all_default_bindings_compile(self):
        store = tray.KeymapStore(ROOT / "keymap.json")
        for layer in store.normalized:
            for slot, binding in layer["bindings"].items():
                plan = ta.compile_binding(binding)
                self.assertIn(plan["type"], ("key", "mouse", "brightness", "none"),
                              f"slot {slot}: {binding!r}")

    def test_pretty_labels(self):
        self.assertEqual(ta.pretty_binding(mpad.normalize_binding("ctrl+c")), "Ctrl+C")
        self.assertEqual(ta.pretty_binding(mpad.normalize_binding("media:volume_down")), "Volume −")
        self.assertEqual(ta.pretty_binding(mpad.normalize_binding(
            {"type": "mouse", "action": "click", "button": "middle"})), "Middle click")
        self.assertEqual(ta.pretty_binding(mpad.normalize_binding("none")), "—")


class KeymapStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "keymap.json"
        shutil.copyfile(ROOT / "keymap.json", self.path)
        self.store = tray.KeymapStore(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_roundtrip_and_persist(self):
        self.assertEqual(self.store.layer_name(1), "Shortcuts")
        b = mpad.normalize_binding({"type": "key", "keys": ["ctrl+a", "backspace"], "delay_ms": 25})
        self.store.set_binding(1, "k1", b)
        self.assertEqual(self.store.binding(1, 1)["delay_ms"], 25)
        self.assertEqual(self.store.snapshot()[0][1]["steps"], [[0x01, 0x04], [0, 0x2A]])
        cfg = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(cfg["layers"][0]["bindings"]["k1"]["delay_ms"], 25)
        again = tray.KeymapStore(self.path)
        self.assertEqual(again.binding(1, 1), b)

    def test_invalid_binding_leaves_file_untouched(self):
        before = self.path.read_bytes()
        with self.assertRaises(mpad.MpadError):
            self.store.set_binding(1, "k1", {"type": "key", "steps": [[0, 0xFF]], "delay_ms": 9999})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.binding(1, 1)["type"], "key")

    def test_clear_control(self):
        self.store.set_binding(2, "k3", mpad.normalize_binding(None))
        self.assertEqual(self.store.binding(2, 3), {"type": "none"})
        cfg = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(cfg["layers"][1]["bindings"]["k3"], "none")

    def test_all_controls_present(self):
        for layer in self.store.snapshot():
            for control in mpad.NAME_TO_SLOT:
                self.assertIn(mpad.NAME_TO_SLOT[control], layer)

    def test_default_keymap_uses_rotated_positions(self):
        # Key 1 (top-left) is firmware slot k4; value matches the documented
        # default shortcuts.
        self.assertEqual(self.store.binding(1, mpad.NAME_TO_SLOT["k4"]), mpad.normalize_binding("ctrl+c"))
        self.assertEqual(self.store.binding(1, mpad.NAME_TO_SLOT["k9"]), mpad.normalize_binding("win+l"))
        self.assertEqual(self.store.binding(2, mpad.NAME_TO_SLOT["k7"]), mpad.normalize_binding("media:browser_home"))


class MiscTrayTests(unittest.TestCase):
    def test_settings_shortcut_spots(self):
        self.assertEqual(tray._tk_keysym_to_name("Return"), "enter")
        self.assertEqual(tray._tk_keysym_to_name("F13"), "f13")
        self.assertEqual(tray._tk_keysym_to_name("ISO_Left_Tab"), "tab")
        self.assertIsNone(tray._tk_keysym_to_name("NotAKey"))

if __name__ == "__main__":
    unittest.main()
