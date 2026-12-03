"""Settings, stored as JSON in ~/.config/zorin-eq/config.json."""
import copy
import json
import os
import uuid

from .dsp import GRAPHIC_FREQS

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "zorin-eq")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

MAX_BANDS = 10          # parametric slots per output (fixed graph size)
MAX_DELAY_MS = 1000.0   # delay line length per output

PRESETS = {
    "Flat":         [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    "Bass boost":   [6, 5, 4, 2, 0, 0, 0, 0, 0, 0],
    "Treble boost": [0, 0, 0, 0, 0, 0, 1, 3, 5, 6],
    "Loudness":     [5, 4, 2, 0, -1, 0, 0, 2, 4, 4],
    "Vocal":        [-3, -2, -1, 1, 3, 4, 3, 1, 0, -1],
    "Laptop":       [0, 3, 3, 2, 0, -1, 0, 1, 2, 2],
}


def new_output(target="", name=""):
    return {
        "id": uuid.uuid4().hex[:8],
        "target": target,          # node.name of the hardware sink
        "name": name,              # last known description (for display)
        "enabled": True,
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
        "mute": False,
    }


DEFAULTS = {
    "version": 1,
    "eq_enabled": True,        # False = bypass (flat, no delay); routing stays
    "route_default": True,     # make "Zorin EQ" the default output on start
    "previous_default": "",    # sink to restore when quitting
    "outputs": [],             # [0] is the primary output
    "selected": 0,
}


def load():
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(CONFIG_FILE) as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update(data)
    except (OSError, ValueError):
        pass
    fixed = []
    for o in cfg.get("outputs", []):
        base = new_output()
        base.update(o)
        base["graphic"] = (list(base["graphic"]) + [0.0] * 10)[:len(GRAPHIC_FREQS)]
        base["bands"] = base["bands"][:MAX_BANDS]
        fixed.append(base)
    cfg["outputs"] = fixed
    return cfg


def save(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)
