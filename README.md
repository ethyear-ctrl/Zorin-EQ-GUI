# Zorin EQ GUI

A small tray equalizer for **PipeWire**, styled after the Zorin OS Quick Settings
menu (the one you use for Wi-Fi and brightness).

- **Tray icon with a live level meter** (L/R bars with peak hold and clip
  warning) drawn inside the icon. It redraws only when a bar moves by a whole
  pixel and slows to 4 Hz when silent.
- **Basic EQ**: 10-band graphic EQ (31 Hz – 16 kHz) with presets.
- **Parametric EQ**: up to 10 bands. Each band can be peak, low/high shelf,
  low/high pass, band pass or notch. Edit the numbers, or drag the dots on the
  response curve (left/right = frequency, up/down = gain, scroll = Q).
- **Multiple outputs**: a primary output plus any number of secondary outputs
  (HDMI, Bluetooth, USB…). Each output has its own device, EQ, preamp, mute
  and **delay** (0–1000 ms) for lining up speakers.
- **Auto headroom**: lowers the preamp by the EQ's largest boost so boosts can't clip.
- **Health checks**: the panel and the tray icon show an error when a
  dependency is missing or PipeWire processing isn't working, including how to fix it.

## How it works (backend)

Zorin EQ doesn't do any DSP itself. It drives PipeWire's own DSP
modules through the PipeWire command-line tools:

```
apps ─▶ [Zorin EQ]  combine-stream sink (made the default output)
           ├─▶ filter-chain: preamp ▸ 10 × bq_raw biquad ▸ delay ─▶ primary device
           └─▶ filter-chain: preamp ▸ 10 × bq_raw biquad ▸ delay ─▶ secondary device(s)
```

| Tool | Package | Used for |
|------|---------|----------|
| `pipewire -c <conf>` | pipewire | runs the generated filter-chain / combine-stream graphs |
| `pw-cli set-param` | pipewire-bin | live EQ / preamp / delay changes (no restart, no glitch) |
| `pw-dump` | pipewire-bin | device discovery and health monitoring |
| `pw-record` | pipewire-bin | passive monitor tap for the tray meter |
| `wpctl` | wireplumber | switching the default output |

The coefficients for each band are computed with the RBJ cookbook formulas and
sent to PipeWire `bq_raw` nodes. This lets a band change type, frequency,
gain or Q live. Only changing an output's *device* restarts that one output's
process. The "Zorin EQ" sink your apps play to is never restarted for an edit.

## Install

```sh
./build-deb.sh            # -> dist/zorin-eq-gui_<version>_all.deb
./install.sh              # apt installs the .deb + any missing dependencies,
                          # runs the checks, starts the tray for your user
```

Or by hand: `sudo apt install ./dist/zorin-eq-gui_*_all.deb`.

The package starts Zorin EQ with every graphical session through a systemd user unit
(`zorin-eq.service`). The unit is ordered after GNOME Shell and before
`gnome-session-initialized.target`, so it is up before the session's autostart
apps launch.

## Use

- **Left-click** the tray icon: open/close the panel.
- **Right-click**: menu (EQ on/off, use as output, restart engine,
  diagnostics, quit). Quitting restores the output you had before.
- **Equalizer** tile: bypass (flat). Routing and delays stay as they are.
- **Zorin EQ** tile: shows whether Zorin EQ is the default output, and makes it
  the default if not.
- **Output** dropdown: choose the output to edit. **+** adds a secondary output
  and **–** removes it. **Device** picks the hardware for that output.

```sh
zorin-eq --check          # dependency + PipeWire report (exit 1 if processing can't work)
zorin-eq --show           # open the panel
zorin-eq --quit           # stop and restore the previous default output
```

Settings live in `~/.config/zorin-eq/config.json`.

## Requirements

PipeWire ≥ 0.3.60 with WirePlumber, Python 3 with PyGObject (GTK 3 and cairo).
On X11 the icon uses the legacy tray, which Zorin's tray extension supports,
so a single click opens the panel and the meter is drawn in-process. On Wayland
it falls back to an AppIndicator.

## Tests

`python3 tests/measure_dsp.py` plays test tones through a real generated
graph into a null sink and checks the results against the maths: peaking
+6 dB, high-pass −40 dB, basic-EQ slider, preamp, and two outputs with
a 500 ms relative delay.

## License

MIT
