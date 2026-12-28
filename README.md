# macropad-12k3k

Configuration tool, Windows tray companion and key/macro editor for the
**12-key / 3-knob MINI_KEYBOARD macropad** (the "Programming Macro Custom 3
Knob Keyboard" sold on AliExpress as *Wired BT / USB Wired*).

Tested on hardware: USB `1189:8840`, serial `CD70134330383836`, Windows 11,
2026-12-28.

The pad is held with the vendor manual's layout rotated **90° counterclockwise**:

```
        [Knob 1 small] [Knob 2 small]        [Knob 3 BIG]
        [Key 1]        [Key 2]        [Key 3]
        [Key 4]        [Key 5]        [Key 6]
        [Key 7]        [Key 8]        [Key 9]
        [Key 10]       [Key 11]       [Key 12]
```

The tray icon and Settings use exactly this arrangement.

## The device

| | |
|---|---|
| USB ID | `1189:8840` (USB Composite Device) |
| Config interface | interface 0, HID usage page `0xFF00`, usage `0x0001`, report ID `0x03`, 64-byte payloads |
| Typing interface | interface 1, keyboard + mouse + consumer-control HID |
| Bluetooth HID | `05ac:022c`, manufacturer `CXKJ`, product `MINI_KEYBOARD` |
| Geometry | 12 keys, 3 clickable rotary knobs = 21 controls per layer |
| Layers | 3 hardware layers, switched by the physical Layer button |
| Backlight | RGB, firmware modes only (steady blue / cyan / purple per layer in the default keymap) |

The pad types over Bluetooth, but **all configuration is done over the USB-C
data connection** (Bluetooth has no configuration channel, and the firmware
ignores writes in wireless mode). Use a data-capable USB-A/C to USB-C cable;
C-to-C cables may not enumerate this hardware at all.

### Side controls (from the vendor manual)

| Control | Function |
|---|---|
| **Slide switch** | Wireless on/off. ON enables Bluetooth; OFF saves battery when not using wireless. It does not disable USB. |
| **Push button** | **Layer button** — cycles layer 1 → 2 → 3. Not power and not pairing. |
| **Layer indicator LEDs** | Top to bottom = layer 1, layer 2, layer 3. |
| **Charging LED** | Red while charging, green when full. |

Pairing: slide the wireless switch to ON, then pair `MINI_KEYBOARD` from the
computer. RGB lighting only runs while wired; it is turned off in wireless
mode to save battery.

Vendor manual (PDF):
<https://ae-pic-a1.aliexpress-media.com/kf/S13bc42272d6e4317b6c1bea82a701882m.pdf>

### Physical positions vs firmware slots

The firmware slot names follow the manual's unrotated (canonical) view: 4
columns of keys, then a right-hand knob column. The user holds it rotated 90°
counterclockwise, so positions 1–12 read differently:

| Position in hand | Firmware control |
|---|---|
| Knob 1 (small, left) | `knob1` |
| Knob 2 (small, middle) | `knob2` |
| Knob 3 (big, right) | `knob3` |
| Key 1 (top-left) | `k4` |
| Key 2 (top-middle) | `k8` |
| Key 3 (top-right) | `k12` |
| Key 4 (second-row left) | `k3` |
| Key 5 (second-row middle) | `k7` |
| Key 6 (second-row right) | `k11` |
| Key 7 (third-row left) | `k2` |
| Key 8 (third-row middle) | `k6` |
| Key 9 (third-row right) | `k10` |
| Key 10 (bottom-left) | `k1` |
| Key 11 (bottom-middle) | `k5` |
| Key 12 (bottom-right) | `k9` |

Each knob has three actions: `ccw`, `press`, `cw`. Slots 13–15 are unused on
this model.

## Tray app

The firmware cannot report its active hardware layer to the PC, and the
physical Layer button only changes an internal index on the MCU. So:

* The pad itself stays in **native mode**: the Layer button switches layers,
  the three indicator LEDs and the RGB backlight (blue / cyan / purple) show
  the active layer, and key actions happen in firmware as designed.
* The tray **follows** the active layer by watching the pad's Raw Input
  events. The 12 main keys have a unique action in each layer in the default
  keymap, so pressing any of them tells the tray which layer is active.
* At startup the tray icon is a grey **?**. It switches to the coloured 1/2/3
  icon when it sees the first pad key. After you press the physical Layer
  button, the tray updates on the next pad key — there is no event from the
  button itself, so it cannot update before you use the pad.
* The pad's own layer lights are always the truth. The tray icon and hover
  cheat sheet always reflect the **last pad action**, never a guess.

Run it:

```sh
python tray.py              # normal launch (or pythonw tray.py)
python tray.py --settings   # opens Settings (or raises it in the running instance)
python tray.py --debug      # logs Raw Input/layer inference to tray.log and stderr
```

The `Start with Windows` tray menu item creates or removes
`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Macropad Tray.lnk`.

### Tray controls

* **Hover** the icon: cheat sheet for the last observed layer, laid out like
  the physical pad (3 knobs over 4 rows × 3 keys).
* **Left click**: show the cheat sheet for 8 seconds.
* **Right click**: menu — status, cheat sheet, Open settings, Write keymap to
  pad (USB), Start with Windows, Quit.
* The Windows 11 tray can hide new icons in the overflow (`^`). Drag the
  coloured numbered icon onto the taskbar once (or enable it in Taskbar
  settings) so it is always visible.

If the tray restarts, it does not know the layer until the first pad key.
Changing layers with the hardware button updates the pad immediately; the
tray follows on the next key/knob action.

### Reassigning keys and macros

**Settings** → `python tray.py --settings` or the tray menu. Choose the
editing layer, then click a control:

```
[Knob 1: ccw/press/cw] [Knob 2: ccw/press/cw] [Knob 3: ccw/press/cw]
[Key 1]               [Key 2]               [Key 3]
[Key 4]               [Key 5]               [Key 6]
[Key 7]               [Key 8]               [Key 9]
[Key 10]              [Key 11]              [Key 12]
```

Action types in the editor:

* **Shortcut** — type `ctrl+c`, `win+shift+s`, etc., or press **Record…**
* **Macro** — comma-separated shortcuts plus an optional inter-step delay
* **Media** — volume, playback, brightness, browser, calculator…
* **Mouse** — click, wheel delta, move or drag with optional modifiers
* **Text** — up to 18 US-layout characters
* **None** — clear the control

Clicking OK **writes that binding to the pad over USB immediately**, reads it
back to verify, then saves `keymap.json`. Key changes are rejected if the pad
is not connected by USB or the read-back does not match. Editing layer tabs in
Settings does not switch the active pad layer; the status line shows the last
layer observed from the pad.

`Write keymap.json to pad (USB)…` in the tray menu applies the whole file
(including the per-layer LED settings) with `mpad.py apply`.

### Layer inference notes

* Keyboard shortcuts (single-step bindings) and HID consumer/media bindings are
  used to infer the layer. With the default keymap, **every one of the 12 main
  keys** identifies its layer unambiguously.
* Media keys are picked up from Raw Input consumer HID reports (and from the
  keyboard VK fallback if the system presents them that way).
* Mouse actions and multi-step macros do not update the layer display.
* Controls whose action is shared between layers (for example the volume knob
  in Layers 1 and 2) do not update it; ambiguous signatures are never guessed.
* If you assign the same shortcut to a key in two layers, that key stops
  resyncing the tray; other unique keys still work.

## Setup / CLI

Requires Python 3.10+, `hidapi` (config channel) and Pillow (tray icon):

```sh
python -m pip install -r requirements.txt
```

Make sure the vendor `MINI_KEYBOARD.exe` app is closed while `mpad.py` has
the device open.

```sh
python mpad.py info
python mpad.py backup -o backups/factory.json     # raw + decoded backup of all 3 layers
python mpad.py read -o current.json               # readable copy of the current keymap
python mpad.py apply keymap.json --dry-run        # show the diff, write nothing
python mpad.py apply keymap.json                  # write changes, then read back to verify
python mpad.py verify keymap.json                 # read-only comparison
```

`apply` only writes key/knob bindings whose values actually differ from the
device, then reads every written slot back. LED records listed under `led`
are always rewritten because LED state is write-only (`0xFA` does not return
it) and cannot be diffed. A backup file can be fed straight back to `apply`:

```sh
python mpad.py apply backups/factory-CD70134330383836.json
```

## Keymap format

`keymap.json` holds the three hardware layers in firmware slot names (`k1`..
`k12` and `knob1_ccw`..`knob3_cw`). Use the [position table](#physical-positions-vs-firmware-slots)
to translate between keys 1–12 in the hand and slot names.

### Control bindings

A config has three layer objects; `bindings` maps control names to bindings.
Use `"none"` to clear a control.

```json
{
  "layers": [
    {
      "name": "Shortcuts",
      "led": { "mode": "steady", "color": "blue" },
      "bindings": {
        "k4": "ctrl+c",
        "k8": "win+shift+s",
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
| Media / consumer | `"media:volume_up"` | Names include `mute`, `volume_up`, `volume_down`, `play_pause`, `next`, `previous`, `stop`, `brightness_up`, `brightness_down`, `browser_back`, `browser_forward`, `browser_refresh`, `browser_home`, `browser_search`, `browser_favorites`, `calculator`, `email`. A raw 16-bit consumer usage is accepted as `{"type":"media","usage":233}`. |
| Mouse | `{"type": "mouse", "action": "click", "button": "middle"}` | Actions: `click` (`button`: `left`/`right`/`middle`/`back`/`forward`, or `buttons` bitmask), `wheel` (`delta` −128..127), `move` (`dx`, `dy`), `drag` (button plus `dx`, `dy`). Common fields can include `"mods": ["ctrl"]`. |
| Text macro | `"text:hello"` | Expands to US-layout key steps, maximum 18. The target OS layout decides the actual characters. |
| Clear | `"none"` or `null` | Writes an empty key record. |
| Unknown key code | `"0x4a"` | Raw HID keyboard usage (keeps round-tripping possible). |

Punctuation keys have both character and written forms; e.g. `ctrl+minus`,
`ctrl+equal`, `shift+comma`. Because `+` separates modifiers, write
`shift+equal` to produce a plus sign.

### LED settings

`led` is optional per layer and is written by `mpad.py apply` (not by
single-binding Settings edits). Modes and colours:

| `mode` | Effect |
|---|---|
| `off` | all off |
| `steady` | all keys lit in `color` |
| `steady_white` / `white` | all keys lit white |
| `wave` / `wave_forward` | press-triggered wave, one direction |
| `wave_reverse` | same wave, reversed |
| `press` | only the pressed key lights, in `color` |

`color`: `white`, `red`, `orange`, `yellow`, `green`, `cyan`, `blue`, `purple`.
The default keymap lights the three layers blue, cyan and purple; combined
with the three physical layer LEDs this makes the active layer obvious.
LED state is write-only (`0xFA` does not return it), cannot be verified by
read-back, and is disabled while on Bluetooth.

### Limits and firmware notes

- **Active layer is not readable over USB.** The physical Layer button does
  not emit an event to the PC. The tray learns the layer from the next pad
  key/knob action; before that its icon/cheat sheet still shows the previous
  layer (or `?` right after startup).
- Changing bindings from Settings requires the USB data cable. Bluetooth is
  typing only.
- 18 steps per key binding; delays are 0–6000 ms and are written as a separate
  record, which `0xFA` does not report. Settings edits with a non-zero delay
  therefore cannot verify the delay itself.
- Per-key RGB colour is not exposed by this firmware generation; lighting is
  one global colour/mode per layer.
- Mouse read-back quirk on this unit: writes use action `0x01` for click and
  `0x03` for wheel, but the device reads both back with action `0x04`.
  `mpad.py` disambiguates by payload (button mask at byte 11 vs wheel delta at
  byte 14) so read-back verification works. Do not decode mouse records from
  byte 9 alone.
- `mpad.py` only sends `0xFB`, `0xFA`, `0xFE`, `0xAA`, `0xFD` frames used for
  reads, writes and commits. It never sends `0xEF` (bootloader) or `0xFC`
  (declared-geometry change).

## Default keymap

Reading order is **Key 1 → Key 12** in the hand (top-left to bottom-right of
the rotated pad).

| Layer | LEDs | Key 1–12 in reading order | Knobs 1 / 2 / 3 (ccw / press / cw) |
|---|---|---|---|
| 1 Shortcuts | blue | Copy, Paste, Cut, Undo, Redo, Save, Find, Select All, Snip, Prev tab, Next tab, Lock | Vol− / Mute / Vol+; Wheel↑ / Middle click / Wheel↓; Zoom− / Reset / Zoom+ |
| 2 Media | cyan | Previous, Play/Pause, Next, Stop, Browser home, Browser search, Favourites, Brightness−, Brightness+, Calculator, Back, Forward | Vol− / Mute / Vol+; Prev / Play/Pause / Next; Wheel↑ / Middle click / Wheel↓ |
| 3 Navigation | purple | Home, Up, PgUp, Left, Enter, Right, PgDn, Down, End, Backspace, Delete, Esc | Ctrl+PgUp / Ctrl+W / Ctrl+PgDn; Up / Enter / Down; Left / Home / Right |

The three knobs are numbered top row left → right: Knob 1 (small), Knob 2
(small), Knob 3 (big). The factory configuration mapped keys to `a`..`l` and
knobs to digits `1`..`9`; that mapping is preserved in the backup file.

To apply a hand-edited `keymap.json`, use **Write keymap.json to pad (USB)…**
in the tray menu or:

```sh
python mpad.py apply keymap.json --dry-run
python mpad.py apply keymap.json
python mpad.py verify keymap.json
```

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

Unit tests cover key parsing, config validation, record encoding/decoding, the
mouse read-back quirk, LED codes, action labels, the rotated layout mapping,
passive layer inference (including every main key in every default layer), and
keymap persistence. Hardware commands and physical key presses are run
manually with the pad attached via USB-C.

## Files

| Path | Purpose |
|---|---|
| `mpad.py` | CLI and protocol implementation (stdlib + `hidapi`) |
| `keymap.json` | three hardware layers in firmware slot names |
| `tray.py` | Windows tray icon, Raw Input listener, hover cheat sheet, settings UI and editor |
| `tray_layers.py` | rotated physical layout table and passive layer tracker |
| `tray_actions.py` | HID/VK tables, label formatting and binding helpers |
| `backups/factory-CD70134330383836.json` | raw + decoded backup of the factory configuration taken before programming |
| `tests/test_mpad.py`, `tests/test_tray.py` | hardware-free unit tests |
