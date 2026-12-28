"""Hardware-free tests for the tray signal map, action compiler and keymap store."""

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
import tray_signals as ts  # noqa: E402


class SignalMapTests(unittest.TestCase):
    def test_every_control_has_a_signal(self):
        self.assertEqual(set(ts.SIGNAL_BINDINGS), set(ts.CONTROL_ORDER))
        self.assertEqual(len(ts.CONTROL_ORDER), 21)

    def test_keys_k1_to_k11_are_single_phantom_keys(self):
        for i in range(1, 12):
            b = ts.SIGNAL_BINDINGS[f"k{i}"]
            self.assertEqual(b["type"], "key")
            self.assertEqual(len(b["steps"]), 1)
            self.assertEqual(b["steps"][0][0], 0)
            self.assertTrue(0x68 <= b["steps"][0][1] <= 0x73)

    def test_k12_and_knobs_use_f24_prefix(self):
        b = ts.SIGNAL_BINDINGS["k12"]
        self.assertEqual([c for _m, c in b["steps"]], [0x73, 0x68])
        seen = set()
        for name in ts.CONTROL_ORDER:
            if name.startswith("knob"):
                steps = ts.SIGNAL_BINDINGS[name]["steps"]
                self.assertEqual(len(steps), 2)
                self.assertEqual(steps[0][1], 0x73)  # F24
                self.assertEqual(steps[0][0], 0)
                seen.add(steps[1][1])
        self.assertEqual(len(seen), 9)

    def test_all_three_layers_identical_and_valid(self):
        cfg = ts.build_signal_keymap()
        layers = mpad.normalize_layers(cfg)
        self.assertEqual(len(layers), 3)
        sig = lambda l: {name: (l["bindings"][slot]["steps"])
                         for name, slot in mpad.NAME_TO_SLOT.items()}
        self.assertEqual(sig(layers[0]), sig(layers[1]))
        self.assertEqual(sig(layers[1]), sig(layers[2]))
        self.assertEqual(len(sig(layers[0])), 21)

    def test_signal_file_is_current(self):
        path = ROOT / "signal-keymap.json"
        self.assertTrue(path.exists(), "run the generator; signal-keymap.json missing")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), ts.build_signal_keymap())

    def test_no_duplicate_non_prefix_signals(self):
        from collections import Counter
        sigs = []
        for b in ts.SIGNAL_BINDINGS.values():
            sigs.append(tuple(c for _m, c in b["steps"]))
        dupes = [s for s, n in Counter(sigs).items() if n > 1]
        self.assertEqual(dupes, [])


class DecoderTests(unittest.TestCase):
    VK = ts.VK_FKEY

    def test_single_key_and_auto_repeat(self):
        d = ts.SignalDecoder()
        self.assertEqual(d.feed(self.VK[13], True, now=0.0), "k1")
        self.assertIsNone(d.feed(self.VK[13], False, now=0.1))
        # Auto-repeat sends more key-downs, not a key-up.
        self.assertEqual(d.feed(self.VK[13], True, now=0.5), "k1")

    def test_all_single_keys(self):
        d = ts.SignalDecoder()
        for i in range(1, 12):
            self.assertEqual(d.feed(self.VK[12 + i], True, now=1.0), f"k{i}")

    def test_prefix_token(self):
        d = ts.SignalDecoder()
        d.feed(self.VK[24], True, now=1.0)
        self.assertIsNone(d.feed(self.VK[24], False, now=1.01))
        self.assertEqual(d.feed(self.VK[14], True, now=1.02), "knob1_ccw")
        self.assertIsNone(d.feed(self.VK[14], False, now=1.03))

    def test_token_k12_is_not_k1(self):
        d = ts.SignalDecoder()
        d.feed(self.VK[24], True, now=1.0)
        self.assertEqual(d.feed(self.VK[13], True, now=1.02), "k12")
        # Without the prefix, F13 is k1 again.
        self.assertEqual(d.feed(self.VK[13], True, now=2.0), "k1")

    def test_token_timeout_falls_back_to_single(self):
        d = ts.SignalDecoder(prefix_timeout=0.2)
        d.feed(self.VK[24], True, now=1.0)
        # After the arming window, F14 is the single-key signal for k2.
        self.assertEqual(d.feed(self.VK[14], True, now=1.5), "k2")

    def test_every_token_maps_to_expected_control(self):
        expected = {
            13: "k12", 14: "knob1_ccw", 15: "knob1_press", 16: "knob1_cw",
            17: "knob2_ccw", 18: "knob2_press", 19: "knob2_cw",
            20: "knob3_ccw", 21: "knob3_press", 22: "knob3_cw",
        }
        for fn, control in expected.items():
            d = ts.SignalDecoder()
            d.feed(self.VK[24], True, now=1.0)
            self.assertEqual(d.feed(self.VK[fn], True, now=1.05), control)

    def test_unrelated_keys_ignored(self):
        d = ts.SignalDecoder()
        self.assertIsNone(d.feed(0x41, True, now=1.0))


class ActionCompilerTests(unittest.TestCase):
    def test_hid_to_vk(self):
        self.assertEqual(ta.hid_to_vk(0x04), 0x41)  # A
        self.assertEqual(ta.hid_to_vk(0x06), 0x43)  # C
        self.assertEqual(ta.hid_to_vk(0x50), 0x25)  # Left arrow
        self.assertEqual(ta.hid_to_vk(0x4C), 0x2E)  # Delete
        self.assertEqual(ta.hid_to_vk(0x68), 0x7C)  # F13
        with self.assertRaises(ta.UnsupportedBinding):
            ta.hid_to_vk(0xFE)

    def test_compile_shortcut(self):
        plan = ta.compile_binding(mpad.normalize_binding("ctrl+shift+esc"))
        self.assertEqual(plan["type"], "key")
        self.assertEqual(plan["steps"], [{"mods": 0x03, "vk": 0x1B, "hid": 0x29}])

    def test_compile_media_and_brightness(self):
        plan = ta.compile_binding(mpad.normalize_binding("media:volume_up"))
        self.assertEqual(plan, {"type": "key", "steps": [{"mods": 0, "vk": 0xAF, "hid": 0}], "delay_ms": 0})
        plan = ta.compile_binding(mpad.normalize_binding("media:brightness_down"))
        self.assertEqual(plan, {"type": "brightness", "direction": -1})
        with self.assertRaises(ta.UnsupportedBinding):
            ta.compile_binding(mpad.normalize_binding({"type": "media", "usage": 0xB2}))  # record: no VK

    def test_compile_mouse(self):
        click = ta.compile_binding(mpad.normalize_binding(
            {"type": "mouse", "action": "click", "button": "middle"}))
        self.assertEqual(click["buttons"], 0x04)
        wheel = ta.compile_binding(mpad.normalize_binding(
            {"type": "mouse", "action": "wheel", "delta": -3, "mods": "ctrl"}))
        self.assertEqual(wheel["delta"], -3)
        self.assertEqual(wheel["mods"], 0x01)
        drag = ta.compile_binding(mpad.normalize_binding(
            {"type": "mouse", "action": "drag", "button": "left", "dx": 5, "dy": -5}))
        self.assertEqual(drag["buttons"], 1)
        self.assertEqual((drag["dx"], drag["dy"]), (5, -5))

    def test_all_default_bindings_compile(self):
        store = tray.KeymapStore(ROOT / "keymap.json")
        for layer in store.normalized:
            for slot, binding in layer["bindings"].items():
                plan = ta.compile_binding(binding)
                self.assertIn(plan["type"], ("key", "mouse", "brightness", "none"),
                              f"slot {slot}: {binding!r}")

    def test_shortcut_macro_compiles(self):
        plan = ta.compile_binding(mpad.normalize_binding(
            {"type": "key", "keys": ["ctrl+a", "backspace"], "delay_ms": 15}))
        self.assertEqual(len(plan["steps"]), 2)
        self.assertEqual(plan["delay_ms"], 15)

    def test_pretty_labels(self):
        self.assertEqual(ta.pretty_binding(mpad.normalize_binding("ctrl+c")), "Ctrl+C")
        self.assertEqual(ta.pretty_binding(mpad.normalize_binding("win+shift+s")), "Shift+Win+S")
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
        # In-memory binding is normalized.
        self.assertEqual(self.store.binding(1, 1)["delay_ms"], 25)
        self.assertEqual(self.store.snapshot()[0][1]["steps"], [[0x01, 0x04], [0, 0x2A]])
        # The written file reloads identically.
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
            for control in ts.CONTROL_ORDER:
                self.assertIn(mpad.NAME_TO_SLOT[control], layer)


class MiscTrayTests(unittest.TestCase):
    def test_settings_shortcut_spots(self):
        self.assertEqual(tray._tk_keysym_to_name("Return"), "enter")
        self.assertEqual(tray._tk_keysym_to_name("F13"), "f13")
        self.assertEqual(tray._tk_keysym_to_name("ISO_Left_Tab"), "tab")
        self.assertIsNone(tray._tk_keysym_to_name("NotAKey"))

    def test_signal_keymap_writer_matches_builder(self):
        with tempfile.TemporaryDirectory() as d:
            old = tray.SIGNAL_KEYMAP_PATH
            try:
                tray.SIGNAL_KEYMAP_PATH = Path(d) / "signal-keymap.json"
                out = tray.write_signal_keymap_file()
                self.assertEqual(json.loads(out.read_text(encoding="utf-8")), ts.build_signal_keymap())
            finally:
                tray.SIGNAL_KEYMAP_PATH = old


if __name__ == "__main__":
    unittest.main()
