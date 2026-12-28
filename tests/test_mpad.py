"""Unit tests for mpad.py (no hardware needed)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mpad  # noqa: E402


class KeyParsingTests(unittest.TestCase):
    def test_modifier_and_key(self):
        self.assertEqual(mpad.parse_step("ctrl+shift+esc"), (0x03, 0x29))
        self.assertEqual(mpad.parse_step("Ctrl+C"), (0x01, 0x06))
        self.assertEqual(mpad.parse_step("win+shift+s"), (0x0A, 0x16))
        self.assertEqual(mpad.parse_step("alt+left"), (0x04, 0x50))

    def test_lone_modifier(self):
        self.assertEqual(mpad.parse_step("alt"), (0x04, 0))
        self.assertEqual(mpad.step_label(0x04, 0), "alt")

    def test_labels_for_letters_digits_and_punctuation(self):
        self.assertEqual(mpad.step_label(0, 0x04), "a")
        self.assertEqual(mpad.step_label(0, 0x1E), "1")
        self.assertEqual(mpad.step_label(0, 0x27), "0")
        self.assertEqual(mpad.step_label(0x01, 0x2D), "ctrl+minus")
        self.assertEqual(mpad.step_label(0x02, 0x2E), "shift+equal")

    def test_unknown_names_raise(self):
        with self.assertRaises(ValueError):
            mpad.parse_step("ctrl+nosuchkey")
        with self.assertRaises(ValueError):
            mpad.parse_step("banana+c")
        with self.assertRaises(ValueError):
            mpad.parse_step("ctrl++")
        with self.assertRaises(ValueError):
            mpad.parse_step("")

    def test_hex_keycode_roundtrip(self):
        mods, code = mpad.parse_step("0x4a")
        self.assertEqual((mods, code), (0, 0x4A))
        self.assertEqual(mpad.step_label(0, 0x4A), "home")


class TextMacroTests(unittest.TestCase):
    def test_text_to_steps(self):
        steps = mpad.text_to_steps("Hi!")
        self.assertEqual(steps, [[0x02, 0x0B], [0, 0x0C], [0x02, 0x1E]])

    def test_text_limit(self):
        with self.assertRaises(mpad.MpadError):
            mpad.text_to_steps("x" * 19)
        self.assertEqual(len(mpad.text_to_steps("x" * 18)), 18)

    def test_unsupported_character(self):
        self.assertEqual(mpad.text_to_steps("hello world\n")[-1], [0, 0x28])
        with self.assertRaises(ValueError):
            mpad.text_to_steps("\u00e9")


class BindingTests(unittest.TestCase):
    def test_slots(self):
        self.assertEqual(mpad.NAME_TO_SLOT["k1"], 1)
        self.assertEqual(mpad.NAME_TO_SLOT["k12"], 12)
        self.assertEqual(mpad.NAME_TO_SLOT["knob1_ccw"], 16)
        self.assertEqual(mpad.NAME_TO_SLOT["knob1_press"], 17)
        self.assertEqual(mpad.NAME_TO_SLOT["knob1_cw"], 18)
        self.assertEqual(mpad.NAME_TO_SLOT["knob2_ccw"], 19)
        self.assertEqual(mpad.NAME_TO_SLOT["knob3_cw"], 24)
        self.assertEqual(len(mpad.NAME_TO_SLOT), 21)

    def test_none(self):
        self.assertEqual(mpad.normalize_binding(None), {"type": "none"})
        self.assertEqual(mpad.normalize_binding("none"), {"type": "none"})
        self.assertIsNone(mpad.binding_to_json({"type": "none"}))

    def test_key_binding_roundtrip(self):
        for value in ["ctrl+c", "win+shift+s", "ctrl+minus", "ctrl+0", "alt", "home"]:
            norm = mpad.normalize_binding(value)
            self.assertEqual(mpad.normalize_binding(mpad.binding_to_json(norm)), norm)

    def test_macro_sequence(self):
        norm = mpad.normalize_binding({"type": "key", "keys": ["ctrl+a", "backspace"], "delay_ms": 25})
        self.assertEqual(norm["steps"], [[0x01, 0x04], [0, 0x2A]])
        self.assertEqual(norm["delay_ms"], 25)
        self.assertEqual(mpad.binding_to_json(norm),
                         {"type": "key", "keys": ["ctrl+a", "backspace"], "delay_ms": 25})
        self.assertEqual(mpad.normalize_binding(["ctrl+a", "backspace"])["delay_ms"], 0)

    def test_step_limit(self):
        with self.assertRaises(ValueError):
            mpad.normalize_binding(["a"] * 19)

    def test_media(self):
        norm = mpad.normalize_binding("media:volume_up")
        self.assertEqual(norm, {"type": "media", "usage": 0xE9})
        self.assertEqual(mpad.normalize_binding(mpad.binding_to_json(norm)), norm)
        self.assertEqual(mpad.normalize_binding({"type": "media", "usage": 0xB5})["usage"], 0xB5)
        with self.assertRaises(ValueError):
            mpad.normalize_binding("media:nosuchthing")

    def test_mouse_roundtrip(self):
        values = [
            {"type": "mouse", "action": "click", "button": "middle"},
            {"type": "mouse", "action": "wheel", "delta": 3},
            {"type": "mouse", "action": "wheel", "delta": -3, "mods": ["ctrl"]},
            {"type": "mouse", "action": "move", "dx": 0, "dy": 10},
            {"type": "mouse", "action": "drag", "button": "left", "dx": 5, "dy": -5},
            {"type": "mouse", "action": "click", "buttons": 3},
        ]
        for value in values:
            norm = mpad.normalize_binding(value)
            self.assertEqual(mpad.normalize_binding(mpad.binding_to_json(norm)), norm)
        self.assertEqual(mpad.normalize_binding("media:volume_up")["type"], "media")

    def test_mouse_ranges(self):
        with self.assertRaises(ValueError):
            mpad.normalize_binding({"type": "mouse", "action": "wheel", "delta": 128})
        with self.assertRaises(ValueError):
            mpad.normalize_binding({"type": "mouse", "action": "bogus"})

    def test_text_prefix(self):
        norm = mpad.normalize_binding("text:Hi")
        self.assertEqual(norm["steps"], [[0x02, 0x0B], [0, 0x0C]])


class RecordEncodingTests(unittest.TestCase):
    def test_factory_key_record(self):
        # Factory record read from layer 1 slot 1 on this unit: one step, 'a'
        # (HID 0x04), no mods. Report id 0x03 was stripped by the transport.
        raw = bytes.fromhex("fa0101010000000000010004").ljust(64, b"\x00")
        self.assertEqual(len(raw), 64)
        decoded = mpad.decode_record(raw)
        self.assertEqual(decoded, {"type": "key", "steps": [[0, 0x04]], "delay_ms": 0})
        self.assertEqual(mpad.encode_record(1, 1, decoded)[:12],
                         [0xFE, 1, 1, 1, 0, 0, 0, 0, 0, 1, 0, 0x04])

    def test_modifier_only_count_is_zero(self):
        b = mpad.normalize_binding("alt")
        rec = mpad.encode_record(1, 1, b)
        self.assertEqual(rec[:12], [0xFE, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0x04, 0])
        payload = bytes(rec).ljust(64, b"\x00")
        self.assertEqual(mpad.decode_record(payload), b)

    def test_record_keys_roundtrip(self):
        for value in ["ctrl+c", "ctrl+shift+tab", "win+shift+s", "ctrl+minus",
                      ["ctrl+a", "backspace"], "media:volume_up", "media:mute"]:
            b = mpad.normalize_binding(value)
            payload = bytes(mpad.encode_record(2, 3, b)).ljust(64, b"\x00")
            if b["type"] == "key":
                expected = dict(b, delay_ms=0)
            else:
                expected = b
            self.assertEqual(mpad.decode_record(payload), expected, value)

    def test_mouse_records(self):
        for value in [
            {"type": "mouse", "action": "click", "button": "middle"},
            {"type": "mouse", "action": "wheel", "delta": 3},
            {"type": "mouse", "action": "wheel", "delta": -128},
            {"type": "mouse", "action": "move", "dx": -5, "dy": 127},
            {"type": "mouse", "action": "drag", "button": "left", "dx": 5, "dy": -5},
            {"type": "mouse", "action": "click", "button": "left", "mods": ["ctrl"]},
        ]:
            b = mpad.normalize_binding(value)
            rec = mpad.encode_record(16, 1, b)
            self.assertEqual(rec[:3], [0xFE, 16, 1])
            self.assertEqual(mpad.decode_record(bytes(rec).ljust(64, b"\x00")), b)

    def test_mouse_wire_offsets(self):
        b = mpad.normalize_binding({"type": "mouse", "action": "wheel", "delta": -3, "mods": ["shift"]})
        rec = mpad.encode_record(20, 2, b)
        self.assertEqual(rec[9], 0x03)       # wheel action
        self.assertEqual(rec[10], 0x02)      # shift
        self.assertEqual(rec[14], 0xFD)      # -3 as signed byte
        click = mpad.encode_record(21, 1, mpad.normalize_binding(
            {"type": "mouse", "action": "click", "button": "middle"}))
        self.assertEqual(click[9:12], [0x01, 0x00, 0x04])

    def test_mouse_readback_quirk(self):
        # This firmware writes click as action 0x01 and wheel as 0x03, but
        # reads both back with action byte 0x04. Payload disambiguates them.
        click = mpad.normalize_binding({"type": "mouse", "action": "click", "button": "middle"})
        click_rec = mpad.encode_record(20, 1, click)
        click_rec[9] = 0x04  # what the device stores on readback
        self.assertEqual(mpad.decode_record(bytes(click_rec).ljust(64, b"\x00")), click)
        wheel = mpad.normalize_binding({"type": "mouse", "action": "wheel", "delta": 3})
        wheel_rec = mpad.encode_record(19, 1, wheel)
        wheel_rec[9] = 0x04
        self.assertEqual(mpad.decode_record(bytes(wheel_rec).ljust(64, b"\x00")), wheel)
        # A click (button mask at [11]) must never be mistaken for wheel +0.
        self.assertEqual(mpad.decode_record(bytes.fromhex(
            "fa140103000000000004000400" + "00" * 52
        ))["action"], "click")

    def test_empty_binding_writes_clear_record(self):
        rec = mpad.encode_record(1, 1, {"type": "none"})
        self.assertEqual(rec[:12], [0xFE, 1, 1, 1, 0, 0, 0, 0, 0, 1, 0, 0])
        self.assertIsNone(mpad.decode_record(bytes(rec).ljust(64, b"\x00")))

    def test_delay_record(self):
        self.assertEqual(mpad.encode_delay_record(1, 1, 300), [0xFE, 1, 1, 5, 0x2C, 0x01])
        with self.assertRaises(ValueError):
            mpad.encode_delay_record(1, 1, 6001)

    def test_rejects_bad_slot(self):
        with self.assertRaises(ValueError):
            mpad.encode_record(13, 1, {"type": "none"})


class LedTests(unittest.TestCase):
    def test_led_codes(self):
        self.assertEqual(mpad.led_code("off"), 0)
        self.assertEqual(mpad.led_code("steady", "blue"), (6 << 4) | 1)
        self.assertEqual(mpad.led_code("steady", "white"), 5)
        self.assertEqual(mpad.led_code("steady_white"), 5)
        self.assertEqual(mpad.led_code("wave", "green"), (4 << 4) | 2)
        self.assertEqual(mpad.led_code("wave_reverse", "red"), (1 << 4) | 3)
        self.assertEqual(mpad.led_code("press", "cyan"), (5 << 4) | 4)
        self.assertEqual(mpad.led_code("press", "white"), 4)  # colour 0, mode 4

    def test_led_bad_values(self):
        with self.assertRaises(ValueError):
            mpad.led_code("disco", "blue")
        with self.assertRaises(ValueError):
            mpad.led_code("steady", "mauve")


class MatchingTests(unittest.TestCase):
    def test_delay_ignored(self):
        a = {"type": "key", "steps": [[1, 6]], "delay_ms": 50}
        b = {"type": "key", "steps": [[1, 6]], "delay_ms": 0}
        self.assertTrue(mpad.binding_matches(a, b))
        self.assertTrue(mpad.binding_matches({"type": "none"}, None))
        self.assertFalse(mpad.binding_matches(a, None))
        self.assertFalse(mpad.binding_matches({"type": "none"}, a))

    def test_config_layer_validation(self):
        cfg = {"layers": [{"name": "L1", "bindings": {"k1": "ctrl+c", "knob1_cw": "media:volume_up"},
                           "led": {"mode": "steady", "color": "blue"}}]}
        layers = mpad.normalize_layers(cfg)
        self.assertEqual(len(layers), 1)
        self.assertEqual(layers[0]["led"]["code"], 0x61)
        self.assertEqual(layers[0]["bindings"][1]["type"], "key")
        self.assertEqual(layers[0]["bindings"][18]["usage"], 0xE9)
        with self.assertRaises(mpad.MpadError):
            mpad.normalize_layers({"layers": [{"bindings": {"k13": "a"}}]})
        with self.assertRaises(mpad.MpadError):
            mpad.normalize_layers({"layers": [{}, {}, {}, {}]})


if __name__ == "__main__":
    unittest.main()
