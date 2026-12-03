"""Tray icon with a live L/R level meter drawn inside it.

On X11 a legacy tray icon (GtkStatusIcon) is used: Zorin's tray extension
passes single clicks straight to it, and the meter is drawn in-process, so a
redraw costs almost nothing. Where there is no legacy tray (Wayland), it
falls back to an AppIndicator with a small cache of pre-drawn frames.

Redraws happen only when a bar moves by a whole pixel. With no sound
playing, the icon stops redrawing and the timer slows to 4 Hz.
"""
import math
import os
import warnings

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .engine import RUNTIME_DIR  # noqa: E402

FAST_MS, SLOW_MS = 40, 250
RELEASE = 0.045          # bar fall per frame (fraction of full scale)
PEAK_HOLD_FRAMES = 18


def draw_icon(cr, size, levels, peaks, state, pal, bypass):
    """Draw the icon: a small speaker on the left, L/R bars on the right."""
    fg = pal["fg_rgb"]
    acc = pal["accent_rgb"]
    over = pal["over_rgb"]
    s = size / 16.0
    cr.save()
    cr.scale(s, s)
    # speaker glyph
    a = 0.45 if bypass else 0.95
    cr.set_source_rgba(*fg, a)
    cr.move_to(1.0, 6.0)
    cr.line_to(3.2, 6.0)
    cr.line_to(6.4, 3.0)
    cr.line_to(6.4, 13.0)
    cr.line_to(3.2, 10.0)
    cr.line_to(1.0, 10.0)
    cr.close_path()
    cr.fill()
    # L/R bars
    top, bot = 1.5, 14.5
    h = bot - top
    for i, x in enumerate((8.6, 12.4)):
        w = 3.0
        cr.set_source_rgba(*fg, 0.22)
        _rrect(cr, x, top, w, h, 1.0)
        cr.fill()
        lv = levels[i]
        if lv > 0.005:
            fill_h = max(h * lv, 1.0)
            y = bot - fill_h
            col = fg if bypass else acc
            cr.set_source_rgba(*col, 0.55 if bypass else 1.0)
            _rrect(cr, x, y, w, fill_h, 1.0)
            cr.fill()
            if lv > 0.985:  # within ~1 dB of full scale: clip warning cap
                cr.set_source_rgba(*over, 1.0)
                _rrect(cr, x, top, w, 2.0, 1.0)
                cr.fill()
        pk = peaks[i]
        if pk > 0.02:
            y = bot - h * pk
            cr.set_source_rgba(*(over if pk > 0.985 else fg), 0.9)
            cr.rectangle(x, max(y - 0.6, top), w, 1.0)
            cr.fill()
    # status badge
    if state in ("error", "warn"):
        col = over if state == "error" else (0.98, 0.84, 0.43)
        cr.set_source_rgba(0, 0, 0, 0.55)
        cr.arc(4.0, 3.6, 3.3, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(*col, 1.0)
        cr.arc(4.0, 3.6, 2.5, 0, 2 * math.pi)
        cr.fill()
    cr.restore()


def _rrect(cr, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _is_x11():
    try:
        gi.require_version("GdkX11", "3.0")
        from gi.repository import GdkX11
        return isinstance(Gdk.Display.get_default(), GdkX11.X11Display)
    except (ValueError, ImportError):
        return False


def render_pixbuf(size, levels, peaks, state, pal, bypass):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surf)
    draw_icon(cr, size, levels, peaks, state, pal, bypass)
    return Gdk.pixbuf_get_from_surface(surf, 0, 0, size, size)


class Tray:
    def __init__(self, app, meter, pal):
        self.app = app
        self.meter = meter
        self.pal = pal
        self.size = 22
        self.levels = [0.0, 0.0]
        self.peaks = [0.0, 0.0]
        self.hold = [0, 0]
        self._last_key = None
        self.state = "idle"
        self.bypass = False
        self.status_icon = None
        self.indicator = None
        self._timer = None
        self._interval = None
        if _is_x11():
            self._make_status_icon()
            GLib.timeout_add_seconds(8, self._check_embedded)
        else:
            self._make_indicator()
        self._interval = SLOW_MS
        self._timer = GLib.timeout_add(SLOW_MS, self._on_timer)
        self.redraw(force=True)

    # ------------------------------------------------------------- backends
    def _make_status_icon(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            si = Gtk.StatusIcon()
            si.set_title("Zorin EQ")
            si.set_name("zorin-eq")
            si.set_tooltip_text("Zorin EQ")
            si.connect("activate", lambda *_: self.app.toggle_panel(self.geometry()))
            si.connect("popup-menu", self._on_popup_menu)
            si.connect("size-changed", self._on_size)
            si.connect("scroll-event", self._on_scroll)
        self.status_icon = si

    def _check_embedded(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            if self.status_icon and not self.status_icon.is_embedded():
                self.status_icon.set_visible(False)
                self.status_icon = None
                self._make_indicator()
        return False

    def _make_indicator(self):
        try:
            gi.require_version("AyatanaAppIndicator3", "0.1")
            from gi.repository import AyatanaAppIndicator3 as AI
        except (ValueError, ImportError):
            try:
                gi.require_version("AppIndicator3", "0.1")
                from gi.repository import AppIndicator3 as AI
            except (ValueError, ImportError):
                print("zorin-eq: no tray available (no legacy tray and no AppIndicator)")
                return
        self._icon_dir = os.path.join(RUNTIME_DIR, "icons")
        os.makedirs(self._icon_dir, exist_ok=True)
        ind = AI.Indicator.new("zorin-eq", "audio-speakers-symbolic", AI.IndicatorCategory.HARDWARE)
        ind.set_status(AI.IndicatorStatus.ACTIVE)
        ind.set_title("Zorin EQ")
        ind.set_menu(self.app.build_menu())
        self.indicator = ind

    # ---------------------------------------------------------------- events
    def geometry(self):
        if not self.status_icon:
            return None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            ok, _screen, area, orient = self.status_icon.get_geometry()
        return (area.x, area.y, area.width, area.height) if ok else None

    def _on_popup_menu(self, _icon, button, time):
        menu = self.app.build_menu()
        menu.show_all()
        menu.popup(None, None, None, None, button, time)
        self._menu = menu   # keep a reference while shown

    def _on_size(self, _icon, size):
        self.size = max(16, min(int(size), 64))
        self.redraw(force=True)
        return True

    def _on_scroll(self, _icon, event):
        return False

    # ----------------------------------------------------------------- meter
    def _on_timer(self):
        new = self.meter.read_levels()
        active = False
        for i in (0, 1):
            if new[i] >= self.levels[i]:
                self.levels[i] = new[i]
            else:
                self.levels[i] = max(new[i], self.levels[i] - RELEASE * (self._interval / FAST_MS))
            if self.levels[i] >= self.peaks[i]:
                self.peaks[i] = self.levels[i]
                self.hold[i] = PEAK_HOLD_FRAMES
            elif self.hold[i] > 0:
                self.hold[i] -= 1
            else:
                self.peaks[i] = max(self.levels[i], self.peaks[i] - RELEASE * 0.5)
            active = active or self.levels[i] > 0.0 or self.peaks[i] > 0.0 or new[i] > 0.0
        self.redraw()
        want = FAST_MS if active else SLOW_MS
        if want != self._interval:
            self._interval = want
            self._timer = GLib.timeout_add(want, self._on_timer)
            return False
        return True

    def set_state(self, state, bypass, tooltip):
        changed = (state, bypass) != (self.state, self.bypass)
        self.state, self.bypass = state, bypass
        if self.status_icon:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self.status_icon.set_tooltip_text(tooltip)
        if changed:
            self.redraw(force=True)

    def redraw(self, force=False):
        # quantise to the pixels the bars can actually show
        q = self.size if self.status_icon else 8
        key = (tuple(round(v * q) for v in self.levels), tuple(round(v * q) for v in self.peaks),
               self.state, self.bypass, self.size)
        if key == self._last_key and not force:
            return
        self._last_key = key
        if self.status_icon:
            lv = [k / q for k in key[0]]
            pk = [k / q for k in key[1]]
            pb = render_pixbuf(self.size, lv, pk, self.state, self.pal, self.bypass)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self.status_icon.set_from_pixbuf(pb)
        elif self.indicator:
            name = "zoreq-%d-%d-%d-%d-%s-%d" % (key[0] + key[1] + (self.state, int(self.bypass)))
            path = os.path.join(self._icon_dir, name + ".png")
            if not os.path.exists(path):
                pb = render_pixbuf(44, [k / q for k in key[0]], [k / q for k in key[1]],
                                   self.state, self.pal, self.bypass)
                pb.savev(path, "png", [], [])
            self.indicator.set_icon_full(path, "Zorin EQ")
