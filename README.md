# macropad-12k3k

Configuration tool and notes for the **12-key / 3-knob MINI_KEYBOARD macropad**
(the "Programming Macro Custom 3 Knob Keyboard" sold on AliExpress as
*Wired BT / USB Wired*).

Tested on hardware: USB `1189:8840`, serial `CD70134330383836`, on Windows 11,
2026-12-28.

```
k1  k2  k3  k4     knob1
k5  k6  k7  k8     knob2
k9  k10 k11 k12    knob3
```

## The device

| | |
|---|---|
| USB ID | `1189:8840` (USB Composite Device) |
| Config interface | interface 0, HID usage page `0xFF00`, usage `0x0001`, report ID `0x03`, 64-byte payloads |
| Typing interface | interface 1, keyboard + mouse + consumer-control HID |
| Bluetooth HID | `05ac:022c`, manufacturer `CXKJ`, product `MINI_KEYBOARD` |
| Geometry | 12 keys, 3 clickable rotary knobs = 21 controls per layer |
| Layers | 3, switched **only** by the physical Layer button |
| Backlight | RGB, firmware modes only (see [LED settings](#led-settings)) |

The pad can type over Bluetooth, but **all configuration is done over the
USB-C data connection** (Bluetooth has no configuration channel, and the
firmware ignores writes in wireless mode). Use a data-capable USB-A/C to USB-C
cable. C-to-C cables may not enumerate this hardware at all.

### Side controls (from the vendor manual)

| Control | Function |
|---|---|
| **Slide switch** | Wireless on/off. ON enables Bluetooth; OFF saves battery when not using wireless. It does not disable USB. |
| **Push button** | **Layer button** — press to cycle layer 1 → 2 → 3. Not power and not pairing. |
| **Layer indicator LEDs** | Top to bottom = layer 1, layer 2, layer 3. |
| **Charging LED** | Red while charging, green when full. |

Pairing: slide the wireless switch to ON, then pair `MINI_KEYBOARD` from the
computer. RGB lighting only runs while wired; it is turned off in wireless
mode to save battery.

Vendor manual (PDF):
<https://ae-pic-a1.aliexpress-media.com/kf/S13bc42272d6e4317b6c1bea82a701882m.pdf>

### Control names and slots

Keys use the vendor numbering, with the pad held knobs-on-the-right:
top row `k1 k2 k3 k4`, middle `k5 k6 k7 k8`, bottom `k9 k10 k11 k12`.
Knobs are numbered top to bottom; each has `ccw`, `press`, `cw`.

| Name | Slot | Name | Slot |
|---|---:|---|---:|
| `k1`..`k12` | 1..12 | `knob1_ccw` / `knob1_press` / `knob1_cw` | 16 / 17 / 18 |
|  |  | `knob2_ccw` / `knob2_press` / `knob2_cw` | 19 / 20 / 21 |
|  |  | `knob3_ccw` / `knob3_press` / `knob3_cw` | 22 / 23 / 24 |

Slots 13–15 are unused by this 12-key model.

## Setup

Requires Python 3.10+ and the `hidapi` wheel:

```sh
python -m pip install -r requirements.txt
```

On Linux, either run as root or install a udev rule giving your user access to
the hidraw node. On Windows and macOS no extra driver is needed.

Make sure the vendor `MINI_KEYBOARD.exe` app is closed while this tool has the
device open.

```sh
python mpad.py info
python mpad.py backup -o backups/factory.json     # raw + decoded backup of all 3 layers
python mpad.py read -o current.json               # readable copy of the current keymap
python mpad.py apply keymap.json --dry-run        # show the diff, write nothing
python mpad.py apply keymap.json                  # write changes, then read back to verify
python mpad.py verify keymap.json                 # read-only comparison
```

`apply` only writes key/knob bindings whose values actually differ from the
device, then reads every written slot back. LED records listed under `led` are
always rewritten because LED state is write-only on this firmware and cannot
be diffed. A backup file can be fed straight back to `apply` to restore the
recorded bindings:

```sh
python mpad.py apply backups/factory-CD70134330383836.json
```

## Keymap format

See `keymap.json` for the complete default three-layer layout. Layers 1–3 are
switched from the Layer button on the case; the colour of the backlight changes
with the layer (`blue` / `cyan` / `purple` in the default keymap).

### Control bindings

A config has up to three layer objects; `bindings` maps control names to
bindings. Controls omitted from a layer are left **untouched** on the device;
use `"none"` to clear a control. Every control of the 12+3 layout can be bound.

```json
{
  "layers": [
    {
      "name": "Shortcuts",
      "led": { "mode": "steady", "color": "blue" },
      "bindings": {
        "k1": "ctrl+c",
        "k2": "win+shift+s",
        "knob1_ccw": "media:volume_down",
        "knob1_press": "media:mute",
        "knob1_cw": "media:volume_up",
        "knob2_ccw": { "type": "mouse", "action": "wheel", "delta": 3 },
        "knob2_press": { "type": "mouse", "action": "click", "button": "middle" },
        "knob2_cw": { "type": "mouse", "action": "wheel", "delta": -3 }
      }
    }
  ]
}
```

### Binding types

| Form | Example | Notes |
|---|---|---|
| Shortcut string | `"ctrl+c"`, `"win+shift+s"`, `"ctrl+shift+esc"` | Modifiers: `ctrl`, `shift`, `alt`, `win` (aliases `gui`/`super`/`cmd`), plus `rctrl`, `rshift`, `ralt`, `rwin`. A lone modifier such as `"alt"` is allowed. |
| Key macro | `{"type": "key", "keys": ["ctrl+a", "backspace"], "delay_ms": 25}` | Up to 18 steps. `delay_ms` is 0–6000 and is a single inter-step delay stored in a separate delay record. `"keys"` can be one string or an array. |
| Media / consumer | `"media:volume_up"` | Common names include `mute`, `volume_up`, `volume_down`, `play_pause`, `next`, `previous`, `stop`, `brightness_up`, `brightness_down`, `browser_back`, `browser_forward`, `browser_refresh`, `browser_home`, `calculator`, `email`. A raw 16-bit consumer usage is accepted as `{"type":"media","usage":233}`. |
| Mouse | `{"type": "mouse", "action": "click", "button": "middle"}` | Actions: `click` (`button`: `left`/`right`/`middle`/`back`/`forward`, or `buttons` bitmask), `wheel` (`delta` −128..127), `move` (`dx`, `dy`), `drag` (button plus `dx`, `dy`). Common fields can include `"mods": ["ctrl"]`. |
| Text macro | `"text:hello"` | Expands to US-layout key steps, maximum 18. The target OS layout decides the actual characters. |
| Clear | `"none"` or `null` | Writes an empty key record. |
| Unknown key code | `"0x4a"` | Raw HID keyboard usage (keeps round-tripping possible). |

Punctuation keys have both character and written forms; e.g. `ctrl+minus`,
`ctrl+equal`, `shift+comma`. Because `+` separates modifiers, write `shift+equal`
to produce a plus sign.

### LED settings

`led` is optional per layer. Modes and colours (from the protocol reference and
confirmed against this unit's firmware behaviour):

| `mode` | Effect |
|---|---|
| `off` | all off |
| `steady` | all keys lit in `color` |
| `steady_white` / `white` | all keys lit white |
| `wave` / `wave_forward` | press-triggered wave, one direction |
| `wave_reverse` | same wave, reversed |
| `press` | only the pressed key lights, in `color` |

`color`: `white`, `red`, `orange`, `yellow`, `green`, `cyan`, `blue`, `purple`.
Firmware renders white for colour code 0 even in modes other than `steady`;
modes 6+ do nothing. LED state is **write-only** (`0xFA` does not return it),
cannot be verified by read-back, and is disabled while on Bluetooth.

### Limits and firmware notes

- 18 steps per key binding; delays are 0–6000 ms and are written as a separate
  record, which `0xFA` does **not** report. `apply` always rewrites a binding
  that asks for a non-zero delay and warns that the delay is unverified.
- Per-key RGB colour is not exposed by this firmware generation; lighting is
  one global colour/mode per layer.
- Mouse read-back quirk on this unit: writes use action `0x01` for click and
  `0x03` for wheel, but the device reads back both with action `0x04`.
  `mpad.py` disambiguates by payload (button mask at byte 11 vs wheel delta at
  byte 14) so read-back verification works. Do not decode mouse records from
  byte 9 alone.
- Layer switching and indicator LEDs are hardware-only; there is no protocol
  command to change the active layer.
- This tool only sends `0xFB`, `0xFA`, `0xFE`, `0xAA`, `0xFD` frames used for
  reads, writes and commits. It never sends `0xEF` (bootloader) or `0xFC`
  (declared-geometry change).

## Default keymap

`keymap.json` configures all three layers:

| Layer | LEDs | Keys | Knobs (ccw / press / cw) |
|---|---|---|---|
| 1 Shortcuts | blue | copy, paste, cut, undo, redo, save, find, select all, prev tab, next tab, Win+Shift+S snip, Win+L lock | volume / mute / volume; scroll / middle-click / scroll; zoom out / reset / zoom in |
| 2 Media | cyan | prev, play/pause, next, stop, mute, vol−, vol+, brightness−, brightness+, calculator, back, forward | volume; track controls; scroll / middle-click / scroll |
| 3 Navigation | purple | Home, End, PgUp, PgDn, ←, ↑, ↓, →, Backspace, Delete, Enter, Esc | prev tab / close tab / next tab; ↑ / Enter / ↓; ← / Home / → |

Edit `keymap.json` to taste, run `python mpad.py apply keymap.json --dry-run`,
then `apply` and `verify`.

The three knobs are numbered top to bottom. The factory configuration mapped
keys to `a`..`l` and knobs to digits `1`..`9`; that mapping is preserved in the
backup file.

## Protocol summary

USB config interface (usage `0xFF00`/`0x0001`) uses HID report ID `0x03` with a
64-byte payload. All offsets below are payload offsets (report ID stripped).

| Command | Meaning |
|---|---|
| `FB FB FB` | identify → reply `[FB, keys, knobs, ...]` |
| `FA k n layer` | read records (reply layout is the write layout with `FA` at byte 0) |
| `FE slot layer type 0 0 0 0 0 count/action ...` | write one record |
| `AA AA`, `FD FE FF`, `AA AA` | separator, commit, separator (sent around every binding write) |
| `FE B0 layer 08 00 00 00 00 00 01 00 code`, `FD FE FF` | write LED setting for a layer |

Record types: `1` keyboard, `2` media (16-bit consumer usage LE at bytes 10–11),
`3` mouse, `5` delay (ms in bytes 4–5), `8` LED. Unbound keys are stored as type 1,
count 1, pair `(0,0)`.

This layout, framing and the LED encoding were cross-checked against the
documented ch57x-1 dialect in
[jvspier/macropad-rebind](https://github.com/jvspier/macropad-rebind/blob/main/docs/PROTOCOL.md)
and [kriomant/ch57x-keyboard-tool](https://github.com/kriomant/ch57x-keyboard-tool)
and then verified by reading this physical `1189:8840` unit back.

### Windows `hidapi` note

`hidapi` 0.15.0 on Windows blocks forever in `read(size, 0)` when no report is
pending. `mpad.py` uses a 1 ms timeout for its non-blocking drain instead.

## Tests

```sh
python -m unittest discover -s tests -v
```

The unit tests cover key parsing, config validation, record encoding/decoding,
the mouse read-back quirk, LED codes and round-tripping. Hardware commands are
run manually with the pad attached via USB-C.

## Files

| Path | Purpose |
|---|---|
| `mpad.py` | CLI and protocol implementation (stdlib + `hidapi`) |
| `keymap.json` | default three-layer keymap |
| `backups/factory-CD70134330383836.json` | raw and decoded backup of the factory configuration taken before programming |
| `tests/test_mpad.py` | hardware-free unit tests |
