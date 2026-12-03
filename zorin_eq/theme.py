"""Read colours from the active GNOME Shell theme so the panel matches
Zorin's Quick Settings menu (and follows Zorin's colour variants)."""
import os
import re
import subprocess

FALLBACK = {   # Zorin OS 18 "ZorinBlue-Dark" shell theme
    "bg": "#222b30",
    "border": "rgba(136, 166, 181, 0.14)",
    "fg": "#bde6fb",
    "accent": "#a0defe",
    "accent2": "#d2f3ff",
    "accent_fg": "#222b30",
    "overdrive": "#fb7c7c",
    "radius": "18.75px",
}


def _gsetting(schema, key):
    try:
        out = subprocess.run(["gsettings", "get", schema, key], capture_output=True, text=True, timeout=2).stdout
        return out.strip().strip("'")
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _shell_css():
    name = _gsetting("org.gnome.shell.extensions.user-theme", "name") or \
        _gsetting("org.gnome.desktop.interface", "gtk-theme")
    for base in (os.path.expanduser("~/.local/share/themes"), os.path.expanduser("~/.themes"), "/usr/share/themes"):
        p = os.path.join(base, name, "gnome-shell", "gnome-shell.css")
        if name and os.path.isfile(p):
            try:
                with open(p) as f:
                    return f.read()
            except OSError:
                pass
    return ""


def _block(css, selector):
    m = re.search(r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else ""


def _prop(block, prop):
    m = re.search(r"(?<![-\w])" + re.escape(prop) + r"\s*:\s*([^;]+);", block)
    return m.group(1).strip() if m else None


def _hex_to_rgb(c):
    c = c.strip()
    if c.startswith("#") and len(c) in (4, 7):
        if len(c) == 4:
            c = "#" + "".join(ch * 2 for ch in c[1:])
        return tuple(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))
    m = re.match(r"rgba?\(([^)]*)\)", c)
    if m:
        parts = [float(x) for x in m.group(1).split(",")[:3]]
        return tuple(x / 255 for x in parts)
    return None


def palette():
    pal = dict(FALLBACK)
    css = _shell_css()
    if css:
        b = _block(css, ".popup-menu-content, .candidate-popup-content") or _block(css, ".popup-menu-content")
        pal["bg"] = _prop(b, "background-color") or pal["bg"]
        bd = _prop(b, "border")
        if bd and "solid" in bd:
            pal["border"] = bd.split("solid", 1)[1].strip()
        pal["fg"] = _prop(_block(css, "stage"), "color") or pal["fg"]
        q = re.search(r"\.quick-toggle:checked\s*\{([^}]*)\}", css)
        if q:
            pal["accent"] = _prop(q.group(1), "background-gradient-start") or _prop(q.group(1), "background-color") or pal["accent"]
            pal["accent2"] = _prop(q.group(1), "background-gradient-end") or pal["accent"]
            pal["accent_fg"] = _prop(q.group(1), "color") or pal["bg"]
        s = _block(css, ".slider")
        pal["overdrive"] = _prop(s, "-barlevel-overdrive-color") or pal["overdrive"]
        r = _prop(_block(css, ".quick-settings"), "border-radius")
        pal["radius"] = r or pal["radius"]
    pal["fg_rgb"] = _hex_to_rgb(pal["fg"]) or (0.74, 0.9, 0.98)
    pal["accent_rgb"] = _hex_to_rgb(pal["accent"]) or (0.63, 0.87, 1.0)
    pal["over_rgb"] = _hex_to_rgb(pal["overdrive"]) or (0.98, 0.49, 0.49)
    pal["bg_rgb"] = _hex_to_rgb(pal["bg"]) or (0.13, 0.17, 0.19)
    return pal


def gtk_css(p):
    fg = p["fg_rgb"]

    def fga(a):
        return f"rgba({int(fg[0]*255)}, {int(fg[1]*255)}, {int(fg[2]*255)}, {a})"
    return f"""
window.zoreq {{ background-color: transparent; }}
.zoreq-panel {{
  background-color: {p['bg']};
  color: {p['fg']};
  border: 1px solid {p['border']};
  border-radius: {p['radius']};
  padding: 12px;
  box-shadow: 0 4px 8px rgba(0,0,0,0.2);
}}
.zoreq-panel label {{ color: {p['fg']}; }}
.zoreq-title {{ font-weight: bold; font-size: 1.1em; }}
.zoreq-dim {{ color: {fga(0.6)}; font-size: 0.9em; }}
.zoreq-small {{ font-size: 0.82em; }}
.zoreq-card {{ background-color: {fga(0.06)}; border-radius: 15px; padding: 10px; }}
.zoreq-panel button, .zoreq-panel combobox button, .zoreq-panel spinbutton {{
  background-image: none; background-color: {fga(0.1)}; color: {p['fg']};
  border: none; box-shadow: none; text-shadow: none; border-radius: 999px;
  min-height: 28px; padding: 2px 12px;
}}
.zoreq-panel button:hover, .zoreq-panel combobox button:hover {{ background-color: {fga(0.17)}; }}
.zoreq-panel button:active {{ background-color: {fga(0.22)}; }}
.zoreq-panel button:checked {{
  background-image: linear-gradient(to right, {p['accent']}, {p['accent2']});
  color: {p['accent_fg']};
}}
.zoreq-panel button:checked label {{ color: {p['accent_fg']}; }}
.zoreq-panel button.zoreq-icon {{ padding: 4px; min-width: 28px; }}
.zoreq-panel .zoreq-toggle {{ border-radius: 12px; min-height: 44px; padding: 0 14px; }}
.zoreq-panel .zoreq-toggle label.zoreq-sub {{ font-weight: normal; font-size: 0.85em; }}
.zoreq-panel .linked > button {{ border-radius: 0; }}
.zoreq-panel .linked > button:first-child {{ border-radius: 999px 0 0 999px; }}
.zoreq-panel .linked > button:last-child {{ border-radius: 0 999px 999px 0; }}
.zoreq-panel spinbutton {{ padding: 0 4px; border-radius: 9px; min-height: 24px; }}
.zoreq-panel spinbutton entry, .zoreq-panel spinbutton text {{ background: transparent; color: {p['fg']}; min-height: 24px; padding: 0 2px; }}
.zoreq-panel spinbutton button {{ background: transparent; min-width: 14px; padding: 0 2px; min-height: 20px; }}
.zoreq-panel spinbutton.zoreq-compact {{ padding: 0 2px 0 4px; }}
.zoreq-panel spinbutton.zoreq-compact button {{ min-width: 10px; padding: 0; margin: 0; -gtk-icon-transform: scale(0.65); }}
.zoreq-panel spinbutton.zoreq-compact entry, .zoreq-panel spinbutton.zoreq-compact text {{ min-width: 0; }}
.zoreq-panel scale trough {{ background-color: {fga(0.12)}; min-height: 4px; min-width: 4px; border-radius: 999px; border: none; }}
.zoreq-panel scale highlight {{ background-image: none; background-color: {p['accent']}; border-radius: 999px; border: none; }}
.zoreq-panel scale slider {{
  background-image: none; background-color: {p['fg']}; border: none; box-shadow: 0 1px 2px rgba(0,0,0,0.3);
  min-width: 16px; min-height: 16px; border-radius: 999px; margin: -7px;
}}
.zoreq-panel scale.vertical slider {{ min-width: 14px; min-height: 14px; margin: -6px; }}
.zoreq-panel checkbutton check {{ border-radius: 4px; }}
.zoreq-panel separator {{ background-color: {fga(0.12)}; min-height: 1px; margin: 4px 0; }}
.zoreq-banner {{ background-color: rgba(251,124,124,0.16); border-radius: 12px; padding: 8px 10px; }}
.zoreq-banner label {{ color: {p['overdrive']}; }}
.zoreq-warn {{ background-color: {fga(0.08)}; border-radius: 12px; padding: 6px 10px; }}
.zoreq-panel label.zoreq-dot-ok {{ color: #8ee59b; }}
.zoreq-panel label.zoreq-dot-warn {{ color: #f9d56e; }}
.zoreq-panel label.zoreq-dot-error {{ color: {p['overdrive']}; }}
.zoreq-panel label.zoreq-dot-idle {{ color: {fga(0.5)}; }}
.zoreq-panel button.zoreq-mini, .zoreq-pop button.zoreq-mini {{ min-height: 22px; min-width: 22px; padding: 1px 3px; }}
.zoreq-panel button.zoreq-muted, .zoreq-panel button.zoreq-muted:checked,
.zoreq-panel button.zoreq-muted:hover {{
  background-image: none; background-color: #e5484d; color: #ffffff;
}}
.zoreq-panel button.zoreq-muted label, .zoreq-panel button.zoreq-muted image {{ color: #ffffff; }}
.zoreq-panel button.zoreq-proc {{ padding: 2px 12px; }}
.zoreq-panel button.zoreq-link {{
  min-height: 22px; padding: 0 6px; border-radius: 6px; font-size: 0.8em; font-weight: bold;
  font-family: monospace; min-width: 38px;
}}
.zoreq-panel label.zoreq-readout {{ font-family: monospace; font-size: 0.8em; color: {fga(0.85)}; }}
.zoreq-panel entry.zoreq-dbentry {{
  background-color: {fga(0.1)}; color: {p['fg']}; border: none; box-shadow: none; border-radius: 6px;
  min-height: 22px; padding: 0 4px; font-family: monospace; font-size: 0.8em;
}}
.zoreq-panel .zoreq-strip {{ padding: 4px 2px; border-radius: 10px; background-color: {fga(0.04)}; }}
popover.zoreq-pop, .zoreq-panel popover {{
  background-color: {p['bg']}; color: {p['fg']}; border: 1px solid {p['border']}; border-radius: 12px;
}}
popover.zoreq-pop label, .zoreq-panel popover label {{ color: {p['fg']}; }}
popover.zoreq-pop button, .zoreq-panel popover button {{
  background-image: none; background-color: {fga(0.1)}; color: {p['fg']}; border: none; box-shadow: none;
}}
popover.zoreq-pop button:checked, .zoreq-panel popover button:checked {{
  background-image: linear-gradient(to right, {p['accent']}, {p['accent2']}); color: {p['accent_fg']};
}}
popover.zoreq-pop button:checked label, .zoreq-panel popover button:checked label {{ color: {p['accent_fg']}; }}
popover button.zoreq-swatch {{ padding: 2px; min-width: 0; min-height: 0; border-radius: 6px; background: transparent; }}
popover modelbutton {{ border-radius: 8px; padding: 4px 8px; }}
popover modelbutton:hover {{ background-color: {fga(0.12)}; }}
.zoreq-panel radiobutton:checked, popover radiobutton:checked {{
  background-image: linear-gradient(to right, {p['accent']}, {p['accent2']}); color: {p['accent_fg']};
}}
menu, .menu, .context-menu {{ background-color: {p['bg']}; color: {p['fg']}; border-radius: 9px; }}
menuitem:hover {{ background-color: {fga(0.12)}; }}
"""
