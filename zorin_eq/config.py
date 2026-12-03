"""Settings, stored as JSON in ~/.config/zorin-eq/config.json."""
import copy
import json
import os
import uuid

from .dsp import GRAPHIC_FREQS

CONFIG_DIR = os.environ.get("ZOREQ_CONFIG_DIR") or \
    os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "zorin-eq")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

MAX_BANDS = 10          # parametric slots per device (fixed graph size)
MAX_DELAY_MS = 1000.0   # delay line length per device

PRESETS = {
    "Flat":         [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    "Bass boost":   [6, 5, 4, 2, 0, 0, 0, 0, 0, 0],
    "Treble boost": [0, 0, 0, 0, 0, 0, 1, 3, 5, 6],
    "Loudness":     [5, 4, 2, 0, -1, 0, 0, 2, 4, 4],
    "Vocal":        [-3, -2, -1, 1, 3, 4, 3, 1, 0, -1],
    "Laptop":       [0, 3, 3, 2, 0, -1, 0, 1, 2, 2],
}

# Default meter / fader colours per channel position
CHANNEL_COLORS = {
    "FL": "#5aa9ff", "FR": "#ff6b6b", "FC": "#7ee081", "LFE": "#c792ea",
    "RL": "#ffcb6b", "RR": "#f78c6c", "SL": "#89ddff", "SR": "#f07178",
    "RC": "#c3e88d", "MONO": "#a0defe",
}
VIZ_MODES = ("linear", "log", "spectrogram")


def new_output(target="", name=""):
    return {
        "id": uuid.uuid4().hex[:8],
        "target": target,          # node.name of the hardware sink
        "name": name,              # last known description (for display)
        "mode": "basic",           # "basic" (graphic) or "parametric"
        "graphic": [0.0] * len(GRAPHIC_FREQS),
        "bands": [
            {"on": True, "type": "lowshelf", "freq": 105.0, "gain": 0.0, "q": 0.7},
            {"on": True, "type": "peaking", "freq": 1000.0, "gain": 0.0, "q": 1.0},
            {"on": True, "type": "highshelf", "freq": 8000.0, "gain": 0.0, "q": 0.7},
        ],
        "preamp_db": 0.0,
        "auto_headroom": True,
        "delay_ms": 0.0,
        "mute": False,             # Processing / Mute toggle
        "ch_gains": {},            # channel position -> fader dB
        "ch_mutes": {},            # channel position -> bool
    }


DEFAULTS = {
    "version": 2,
    "eq_enabled": True,        # False = bypass (flat); routing, delays and faders stay
    "route_default": True,     # make "Zorin EQ" the default output on start
    "previous_default": "",    # sink to restore when quitting
    "outputs": [],             # devices; number shown in the UI = index + 1
    "selected": 0,
    "master": {"gains": {}, "mutes": {}},   # Zorin EQ (master) channel faders
    "strips": [],              # mixer strips: {"src": "M" | <device id>, "ch": "FL", "viz": "log"}
    "viz": {
        "view": "strips",          # "strips" or "combined" (one multichannel spectrogram)
        "bars": "stereo",          # combined view level bars: "mono" or "stereo"
        "coloring": "channel",     # "channel", "single" or "off"
        "single_color": "#a0defe",
        "colors": dict(CHANNEL_COLORS),
        "color_meters": True,
        "color_faders": True,
    },
}


def _migrate(cfg):
    """v1 -> v2: drop duplicate devices, turn 'enabled: false' into mute."""
    seen, outs = set(), []
    for o in cfg.get("outputs", []):
        if o.get("target") and o["target"] in seen:
            continue            # v1 allowed the same device twice (doubled audio)
        seen.add(o.get("target"))
        if o.pop("enabled", True) is False:
            o["mute"] = True
        outs.append(o)
    cfg["outputs"] = outs
    cfg["version"] = 2
    return cfg


def load():
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(CONFIG_FILE) as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
    except (OSError, ValueError):
        pass
    if cfg.get("version", 1) < 2:
        _migrate(cfg)
    fixed = []
    for o in cfg.get("outputs", []):
        base = new_output()
        base.update(o)
        base["graphic"] = (list(base["graphic"]) + [0.0] * 10)[:len(GRAPHIC_FREQS)]
        base["bands"] = base["bands"][:MAX_BANDS]
        fixed.append(base)
    cfg["outputs"] = fixed
    for k, v in CHANNEL_COLORS.items():
        cfg["viz"]["colors"].setdefault(k, v)
    return cfg


def save(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)


def ch_abbrev(pos):
    """Short channel name used on the link buttons (e.g. FC -> C)."""
    return {"FC": "C", "MONO": "M"}.get(pos, pos)
