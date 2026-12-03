"""Mixer section: channel strips (meter + fader) and visualizers."""
import math

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from .analyzer import Analyzer, lin_to_db, np  # noqa: E402
from .config import CHANNEL_COLORS, ch_abbrev  # noqa: E402
from .engine import COMBINED  # noqa: E402

# Console-style fader taper: (dB, position 0..1). 0 dB sits at ~3/4 height.
TAPER = [(10.0, 1.0), (5.0, 0.895), (0.0, 0.78), (-5.0, 0.665), (-10.0, 0.55), (-20.0, 0.375),
         (-30.0, 0.255), (-40.0, 0.165), (-50.0, 0.1), (-60.0, 0.05), (-120.0, 0.0)]
TICKS = [10, 5, 0, -5, -10, -20, -30, -40, -60]
MIN_DB = -120.0
SWATCHES = ["#5aa9ff", "#ff6b6b", "#7ee081", "#c792ea", "#ffcb6b", "#f78c6c", "#89ddff",
            "#f07178", "#c3e88d", "#a0defe", "#ffffff", "#9aa5ab"]


def db_to_pos(db):
    if db is None or db <= MIN_DB:
        return 0.0
    if db >= TAPER[0][0]:
        return 1.0
    for (d1, p1), (d2, p2) in zip(TAPER, TAPER[1:]):
        if d2 <= db <= d1:
            return p2 + (p1 - p2) * (db - d2) / (d1 - d2)
    return 0.0


def pos_to_db(p):
    if p <= 0.0:
        return MIN_DB
    if p >= 1.0:
        return TAPER[0][0]
    for (d1, p1), (d2, p2) in zip(TAPER, TAPER[1:]):
        if p2 <= p <= p1:
            return d2 + (d1 - d2) * (p - p2) / (p1 - p2)
    return MIN_DB


def fmt_db(db, plus=True):
    if db is None or db <= -119.5:
        return "-∞"
    return f"{db:+.1f}" if plus else f"{db:.1f}"


def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _icon_btn(icon, tip):
    b = Gtk.Button()
    b.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
    b.set_tooltip_text(tip)
    b.get_style_context().add_class("zoreq-mini")
    return b


def _dots_button(tip):
    b = Gtk.MenuButton()
    b.set_image(Gtk.Image.new_from_icon_name("view-more-symbolic", Gtk.IconSize.MENU))
    b.set_tooltip_text(tip)
    b.get_style_context().add_class("zoreq-mini")
    b.set_relief(Gtk.ReliefStyle.NONE)
    return b


class Fader(Gtk.DrawingArea):
    """Vertical fader with a console taper and a dB scale of dashes + numbers."""
    TRACK_X = 31
    PAD = 8

    def __init__(self, strip):
        super().__init__()
        self.strip = strip
        self.db = 0.0
        self.set_size_request(42, 180)
        self.set_vexpand(True)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                        Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.SCROLL_MASK |
                        Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", self._press)
        self.connect("button-release-event", lambda *_: setattr(self, "_drag", None))
        self.connect("motion-notify-event", self._motion)
        self.connect("scroll-event", self._scroll)
        self._drag = None

    def _y(self, pos):
        h = self.get_allocated_height()
        return self.PAD + (h - 2 * self.PAD) * (1 - pos)

    def _pos(self, y):
        h = self.get_allocated_height()
        return min(max(1 - (y - self.PAD) / max(h - 2 * self.PAD, 1), 0.0), 1.0)

    def _draw(self, _w, cr):
        pal = self.strip.mixer.app.pal
        fg = pal["fg_rgb"]
        col = self.strip.fader_color()
        x = self.TRACK_X
        # scale: dashes + small numbers
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(7.5)
        for t in TICKS + [MIN_DB]:
            y = round(self._y(db_to_pos(t))) + 0.5
            major = t in (10, 0, -10, -20, -40, MIN_DB)
            cr.set_source_rgba(*fg, 0.55 if major else 0.3)
            cr.set_line_width(1)
            cr.move_to(x - (9 if major else 6), y)
            cr.line_to(x - 3, y)
            cr.stroke()
            label = "-∞" if t == MIN_DB else (f"+{t}" if t > 0 else str(t))
            if major or t in (5, -5, -30, -60):
                ext = cr.text_extents(label)
                cr.set_source_rgba(*fg, 0.6)
                cr.move_to(x - 11 - ext.width, y + 2.6)
                cr.show_text(label)
        # track
        top, bot = self._y(1.0), self._y(0.0)
        ky = self._y(db_to_pos(self.db))
        cr.set_line_width(3)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_source_rgba(*fg, 0.15)
        cr.move_to(x + 0.5, top)
        cr.line_to(x + 0.5, bot)
        cr.stroke()
        if not self.strip.muted:
            cr.set_source_rgba(*col, 0.95)
            cr.move_to(x + 0.5, ky)
            cr.line_to(x + 0.5, bot)
            cr.stroke()
        # fader cap
        cr.set_line_cap(cairo.LINE_CAP_BUTT)
        w, h = 18, 10
        _rrect(cr, x + 0.5 - w / 2, ky - h / 2, w, h, 2.5)
        cr.set_source_rgba(*pal["bg_rgb"], 1)
        cr.fill_preserve()
        cr.set_source_rgba(*fg, 0.9)
        cr.set_line_width(1.2)
        cr.stroke()
        cr.move_to(x + 0.5 - w / 2 + 3, round(ky) + 0.5)
        cr.line_to(x + 0.5 + w / 2 - 3, round(ky) + 0.5)
        cr.set_source_rgba(*(col if not self.strip.muted else fg), 1)
        cr.stroke()

    def _press(self, _w, ev):
        if ev.type == Gdk.EventType._2BUTTON_PRESS:
            self.strip.set_db(0.0)          # double-click: unity
            return True
        ky = self._y(db_to_pos(self.db))
        if abs(ev.y - ky) > 8:
            self.strip.set_db(pos_to_db(self._pos(ev.y)))
            ky = ev.y
        self._drag = ev.y - ky
        return True

    def _motion(self, _w, ev):
        if self._drag is not None:
            self.strip.set_db(round(pos_to_db(self._pos(ev.y - self._drag)) * 2) / 2)
        return True

    def _scroll(self, _w, ev):
        ok, dx, dy = ev.get_scroll_deltas()
        step = -dy if ok else (1 if ev.direction == Gdk.ScrollDirection.UP else -1)
        base = self.db if self.db > MIN_DB else -61.0
        self.strip.set_db(min(base + (1.0 if step > 0 else -1.0), 10.0))
        return True


class Meter(Gtk.DrawingArea):
    """Level meter (linear or logarithmic) or a vertically scrolling spectrogram."""

    def __init__(self, strip):
        super().__init__()
        self.strip = strip
        self.level_db = MIN_DB
        self.peak_db = MIN_DB
        self.surface = None
        self.set_vexpand(True)
        self.connect("draw", self._draw)
        self.update_width()

    def update_width(self):
        w = 40 if self.strip.viz == "spectrogram" else 10
        if getattr(self, "_w", None) != w:      # only a real mode change clears the history
            self._w = w
            self.set_size_request(w, 120)
            self.surface = None

    def add_row(self, spec):
        """Spectrogram: newest row at the top, older rows scroll down."""
        w, h = self.get_allocated_width(), self.get_allocated_height()
        if w < 2 or h < 2 or np is None:
            return
        if self.surface is None or self.surface.get_width() != w or self.surface.get_height() != h:
            self.surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
            px = np.ndarray((h, self.surface.get_stride() // 4), dtype=np.uint32, buffer=self.surface.get_data())
            px[:] = _pack(np.zeros((1, 1)), self.strip.mixer.app.pal["bg_rgb"], self.strip.meter_color())[0, 0]
        self.surface.flush()
        px = np.ndarray((h, self.surface.get_stride() // 4), dtype=np.uint32, buffer=self.surface.get_data())
        px[1:, :w] = px[:-1, :w].copy()
        if spec is not None:
            row = np.interp(np.linspace(0, len(spec) - 1, w), np.arange(len(spec)), spec)
            px[0, :w] = _pack(row[None, :], self.strip.mixer.app.pal["bg_rgb"], self.strip.meter_color())[0]
        self.surface.mark_dirty()

    def _draw(self, _w, cr):
        pal = self.strip.mixer.app.pal
        fg = pal["fg_rgb"]
        w, h = self.get_allocated_width(), self.get_allocated_height()
        if self.strip.viz == "spectrogram":
            if self.surface is not None:
                _rrect(cr, 0, 0, w, h, 3)
                cr.clip()
                cr.set_source_surface(self.surface, 0, 0)
                cr.paint()
            else:
                cr.set_source_rgba(*fg, 0.08)
                _rrect(cr, 0, 0, w, h, 3)
                cr.fill()
            return
        pad = Fader.PAD
        top, bot = pad, h - pad
        cr.set_source_rgba(*fg, 0.12)
        _rrect(cr, 1, top, w - 2, bot - top, 2)
        cr.fill()
        col = self.strip.meter_color()

        def frac(db):
            if self.strip.viz == "linear":
                return min(10 ** (db / 20.0), 1.0) if db > MIN_DB else 0.0
            return db_to_pos(db)        # same taper as the fader scale beside it
        f = frac(self.level_db)
        if f > 0:
            y = top + (bot - top) * (1 - f)
            cr.set_source_rgba(*col, 0.95)
            _rrect(cr, 1, y, w - 2, bot - y, 2)
            cr.fill()
            if self.level_db > -0.5:      # clip
                cr.set_source_rgba(*pal["over_rgb"], 1)
                _rrect(cr, 1, top, w - 2, 4, 2)
                cr.fill()
        pf = frac(self.peak_db)
        if pf > 0.01:
            y = top + (bot - top) * (1 - pf)
            cr.set_source_rgba(*(pal["over_rgb"] if self.peak_db > -0.5 else fg), 0.9)
            cr.rectangle(1, y - 0.75, w - 2, 1.5)
            cr.fill()


def _pack(v, bg, col):
    """Map 0..1 intensities to opaque ARGB32 pixels: background -> colour -> white."""
    v = np.clip(v, 0, 1)
    t = np.clip(v * 1.35, 0, 1)
    hi = np.clip((v - 0.72) / 0.28, 0, 1)
    out = 0
    for i, sh in ((0, 16), (1, 8), (2, 0)):
        c = bg[i] + (col[i] - bg[i]) * t
        c = c + (1.0 - c) * hi * 0.85
        out = out | (np.clip(c * 255, 0, 255).astype(np.uint32) << sh)
    return out | np.uint32(0xFF000000)


def _rrect(cr, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class Strip(Gtk.Box):
    def __init__(self, mixer, idx):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.mixer, self.idx = mixer, idx
        self.get_style_context().add_class("zoreq-strip")
        self.muted = False
        self._loading = False
        self._readout_peak = MIN_DB
        self._readout_t = 0

        hdr = Gtk.Box(spacing=0)
        self.readout = Gtk.Label(label="-∞", xalign=0.5)
        self.readout.get_style_context().add_class("zoreq-readout")
        self.readout.set_width_chars(6)
        hdr.pack_start(self.readout, True, True, 0)
        self.viz_btn = _dots_button("Visualization")
        self.viz_btn.set_popover(self._viz_popover())
        hdr.pack_end(self.viz_btn, False, False, 0)
        self.pack_start(hdr, False, False, 0)

        mid = Gtk.Box(spacing=2)
        self.meter = Meter(self)
        self.fader = Fader(self)
        mid.pack_start(self.meter, False, False, 0)
        mid.pack_start(self.fader, False, False, 0)
        mid.set_halign(Gtk.Align.CENTER)
        self.pack_start(mid, True, True, 0)

        row = Gtk.Box(spacing=2, halign=Gtk.Align.CENTER)
        minus = _icon_btn("list-remove-symbolic", "-1 dB")
        minus.connect("clicked", lambda *_: self.nudge(-1.0))
        self.mute_btn = Gtk.ToggleButton()
        self.mute_btn.get_style_context().add_class("zoreq-mini")
        self.mute_btn.connect("toggled", self._on_mute)
        plus = _icon_btn("list-add-symbolic", "+1 dB")
        plus.connect("clicked", lambda *_: self.nudge(1.0))
        for b in (minus, self.mute_btn, plus):
            row.pack_start(b, False, False, 0)
        self.pack_start(row, False, False, 0)

        row = Gtk.Box(spacing=2, halign=Gtk.Align.CENTER)
        self.entry = Gtk.Entry()
        self.entry.set_width_chars(5)
        self.entry.set_max_width_chars(5)
        self.entry.set_alignment(1.0)
        self.entry.get_style_context().add_class("zoreq-dbentry")
        self.entry.set_tooltip_text("Fader level in dB (Enter to apply)")
        self.entry.connect("activate", self._on_entry)
        self.entry.connect("focus-out-event", lambda *_: self._on_entry() or False)
        self.link = Gtk.Button()
        self.link.get_style_context().add_class("zoreq-link")
        self.link.set_tooltip_text("Channel this strip controls. Click: next channel, right-click: previous.\n"
                                   "M = Zorin EQ master, 1, 2… = device number")
        self.link.connect("clicked", lambda *_: self.mixer.cycle(self.idx, +1))
        self.link.connect("button-press-event", self._link_press)
        row.pack_start(self.entry, False, False, 0)
        row.pack_start(self.link, False, False, 0)
        self.pack_start(row, False, False, 0)

    # ---------------------------------------------------------------- data
    @property
    def spec(self):
        return self.mixer.app.cfg["strips"][self.idx]

    @property
    def viz(self):
        v = self.spec.get("viz", "log")
        return "log" if v == "spectrogram" and not self.mixer.analyzer.has_spectrum else v

    def color_name(self):
        return self.spec["ch"]

    def _colour(self, which):
        vz = self.mixer.app.cfg["viz"]
        fg = self.mixer.app.pal["fg_rgb"]
        if vz["coloring"] == "off" or not vz.get(which, True):
            return fg                     # colouring off: neutral foreground
        if vz["coloring"] == "single":
            return hex_rgb(vz["single_color"])
        return hex_rgb(vz["colors"].get(self.spec["ch"], CHANNEL_COLORS.get(self.spec["ch"], "#a0defe")))

    def meter_color(self):
        return self._colour("color_meters")

    def fader_color(self):
        return self._colour("color_faders")

    def load(self):
        self._loading = True
        src, ch = self.spec["src"], self.spec["ch"]
        db, mute = self.mixer.app.engine.channel_state(src, ch)
        self.fader.db = db
        self.muted = mute
        self.mute_btn.set_active(mute)
        self._mute_icon()
        if not self.entry.has_focus():
            self.entry.set_text(fmt_db(db, plus=False))
        self.link.set_label(self.mixer.label_for(src, ch))
        for rb, mode in self._viz_radios:
            rb.set_active(self.viz == mode)
        self.meter.update_width()
        self.fader.queue_draw()
        self.meter.queue_draw()
        self._loading = False

    def _mute_icon(self):
        icon = "audio-volume-muted-symbolic" if self.muted else "audio-volume-high-symbolic"
        self.mute_btn.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
        self.mute_btn.set_tooltip_text("Unmute" if self.muted else "Mute this channel")
        ctx = self.mute_btn.get_style_context()
        (ctx.add_class if self.muted else ctx.remove_class)("zoreq-muted")

    # ------------------------------------------------------------- actions
    def set_db(self, db):
        db = min(max(db, MIN_DB), 10.0)
        if db < -100:
            db = MIN_DB
        self.mixer.set_channel(self.spec["src"], self.spec["ch"], db=db)

    def nudge(self, d):
        base = self.fader.db if self.fader.db > MIN_DB else (-61.0 if d > 0 else MIN_DB)
        self.set_db(base + d)

    def _on_mute(self, btn):
        if not self._loading:
            self.mixer.set_channel(self.spec["src"], self.spec["ch"], mute=btn.get_active())

    def _on_entry(self, *_):
        t = self.entry.get_text().strip().lower().replace("db", "").replace("−", "-")
        if t in ("-inf", "-∞", "inf", "∞", "off"):
            self.set_db(MIN_DB)
            return
        try:
            self.set_db(float(t))
        except ValueError:
            self.entry.set_text(fmt_db(self.fader.db, plus=False))

    def _link_press(self, _w, ev):
        if ev.button == 3:
            self.mixer.cycle(self.idx, -1)
            return True
        return False

    def _viz_popover(self):
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin=8)
        box.add(Gtk.Label(label="Visualization", xalign=0))
        self._viz_radios = []
        group = None
        for mode, label in (("linear", "Linear"), ("log", "Logarithmic"), ("spectrogram", "Spectrogram")):
            rb = Gtk.RadioButton.new_with_label_from_widget(group, label)
            group = group or rb
            if mode == "spectrogram" and not self.mixer.analyzer.has_spectrum:
                rb.set_sensitive(False)
                rb.set_tooltip_text("Needs python3-numpy")
            rb.connect("toggled", self._on_viz, mode)
            box.add(rb)
            self._viz_radios.append((rb, mode))
        box.show_all()
        pop.add(box)
        pop.get_style_context().add_class("zoreq-pop")
        return pop

    def _on_viz(self, rb, mode):
        if self._loading or not rb.get_active():
            return
        self.spec["viz"] = mode
        self.meter.update_width()
        self.mixer.app.save()
        self.meter.queue_resize()

    # ------------------------------------------------------------- meters
    def feed(self, peak_lin, now):
        db = lin_to_db(peak_lin) if peak_lin is not None else MIN_DB
        m = self.meter
        # ballistics: instant attack, ~24 dB/s release; peak hold 1.5 s
        fall = 24.0 * self.mixer.frame_dt
        m.level_db = db if db >= m.level_db else max(db, m.level_db - fall, MIN_DB)
        if db >= m.peak_db:
            m.peak_db, m._peak_t = db, now
        elif now - getattr(m, "_peak_t", 0) > 1.5:
            m.peak_db = max(m.level_db, m.peak_db - fall)
        self._readout_peak = max(self._readout_peak, db)
        if now - self._readout_t > 0.2:
            self.readout.set_text(fmt_db(self._readout_peak if self._readout_peak > -99 else MIN_DB, plus=False))
            self._readout_t = now
            self._readout_peak = MIN_DB
        if self.viz != "spectrogram":
            m.queue_draw()


class CombinedSpectrogram(Gtk.DrawingArea):
    """All strips as stacked lanes in one horizontally scrolling spectrogram,
    with a mono or stereo level bar on the right."""
    BAR_W = 8

    def __init__(self, mixer):
        super().__init__()
        self.mixer = mixer
        self.surface = None
        self.levels = [MIN_DB, MIN_DB]
        self.set_size_request(-1, 150)
        self.connect("draw", self._draw)

    def _bars(self):
        return 1 if self.mixer.app.cfg["viz"]["bars"] == "mono" else 2

    def add_column(self, lanes):
        """lanes: list of (spectrum 0..1 low->high or None, rgb)"""
        if np is None:
            return
        w = self.get_allocated_width() - self._bars() * (self.BAR_W + 2) - 4
        h = self.get_allocated_height()
        if w < 4 or h < 4 or not lanes:
            return
        if self.surface is None or self.surface.get_width() != w or self.surface.get_height() != h:
            self.surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
            px = np.ndarray((h, self.surface.get_stride() // 4), dtype=np.uint32, buffer=self.surface.get_data())
            px[:] = _pack(np.zeros((1, 1)), self.mixer.app.pal["bg_rgb"], (0, 0, 0))[0, 0]
        self.surface.flush()
        px = np.ndarray((h, self.surface.get_stride() // 4), dtype=np.uint32, buffer=self.surface.get_data())
        px[:, :w - 1] = px[:, 1:w].copy()
        bg = self.mixer.app.pal["bg_rgb"]
        n = len(lanes)
        for i, (spec, col) in enumerate(lanes):
            y0, y1 = int(i * h / n), int((i + 1) * h / n)
            lh = y1 - y0 - (1 if i < n - 1 else 0)
            if lh < 1:
                continue
            if spec is None:
                col_px = _pack(np.zeros(lh), bg, col)
            else:
                v = np.interp(np.linspace(len(spec) - 1, 0, lh), np.arange(len(spec)), spec)  # high freq at top
                col_px = _pack(v, bg, col)
            px[y0:y0 + lh, w - 1] = col_px
            if i < n - 1:
                px[y1 - 1, w - 1] = _pack(np.zeros(1), (0.4, 0.45, 0.5), (0, 0, 0))[0]
        self.surface.mark_dirty()
        self.queue_draw()

    def _draw(self, _w, cr):
        pal = self.mixer.app.pal
        fg = pal["fg_rgb"]
        W, H = self.get_allocated_width(), self.get_allocated_height()
        nb = self._bars()
        sw = W - nb * (self.BAR_W + 2) - 4
        cr.save()
        _rrect(cr, 0, 0, sw, H, 6)
        cr.clip()
        if self.surface is not None:
            cr.set_source_surface(self.surface, 0, 0)
            cr.paint()
        else:
            cr.set_source_rgba(*fg, 0.08)
            cr.paint()
        # lane labels
        strips = self.mixer.strips
        cr.set_font_size(8)
        for i, s in enumerate(strips):
            y = i * H / max(len(strips), 1)
            cr.set_source_rgba(0, 0, 0, 0.45)
            ext = cr.text_extents(s.link.get_label())
            cr.rectangle(2, y + 2, ext.width + 6, 11)
            cr.fill()
            cr.set_source_rgba(*fg, 0.9)
            cr.move_to(5, y + 10.5)
            cr.show_text(s.link.get_label())
        cr.restore()
        x = sw + 4
        for i in range(nb):
            cr.set_source_rgba(*fg, 0.12)
            _rrect(cr, x, 0, self.BAR_W, H, 2)
            cr.fill()
            f = db_to_pos(self.levels[i])
            if f > 0:
                col = pal["accent_rgb"] if self.mixer.app.cfg["viz"]["coloring"] != "off" else fg
                y = H * (1 - f)
                cr.set_source_rgba(*col, 1)
                _rrect(cr, x, y, self.BAR_W, H - y, 2)
                cr.fill()
            x += self.BAR_W + 2


class Mixer(Gtk.Box):
    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.app = app
        self.analyzer = Analyzer()
        self.strips = []
        self.frame_dt = 0.033
        self._timer = None
        self._last = 0
        self._sig = None

        hdr = Gtk.Box(spacing=6)
        t = Gtk.Label(label="Mixer", xalign=0)
        t.get_style_context().add_class("zoreq-title")
        hdr.pack_start(t, True, True, 0)
        self.settings_btn = _dots_button("Mixer & visualizer settings")
        self.settings_btn.set_popover(self._settings_popover())
        hdr.pack_end(self.settings_btn, False, False, 0)
        self.pack_start(hdr, False, False, 0)

        self.combined = CombinedSpectrogram(self)
        self.pack_start(self.combined, False, False, 0)

        self.strip_box = Gtk.Box(spacing=6)
        self.scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER)
        self.scroll.set_propagate_natural_width(True)
        self.scroll.set_max_content_width(720)
        self.scroll.add(self.strip_box)
        self.pack_start(self.scroll, True, True, 0)

    # ------------------------------------------------------------ model
    def channel_list(self):
        """Every (src, channel) a strip can be linked to: master first, then devices."""
        eng = self.app.engine
        out = [("M", p) for p in eng.master_positions()]
        for o in self.app.cfg["outputs"]:
            out += [(o["id"], p) for p in eng.device_positions(o)]
        return out

    def label_for(self, src, ch):
        if src == "M":
            return f"M {ch_abbrev(ch)}"
        ids = [o["id"] for o in self.app.cfg["outputs"]]
        return f"{ids.index(src) + 1 if src in ids else '?'} {ch_abbrev(ch)}"

    def _ensure_strips(self):
        cfg = self.app.cfg
        mpos = self.app.engine.master_positions()
        valid = set(self.channel_list())
        strips = cfg["strips"]
        for i, s in enumerate(strips):
            if (s.get("src"), s.get("ch")) not in valid and i < len(mpos):
                s.update(src="M", ch=mpos[i])
        while len(strips) < len(mpos):
            strips.append({"src": "M", "ch": mpos[len(strips)], "viz": "log"})
        del strips[len(mpos):]
        for i, s in enumerate(strips):
            if (s["src"], s["ch"]) not in valid:
                s.update(src="M", ch=mpos[i])

    def rebuild(self):
        self._ensure_strips()
        sig = (len(self.app.cfg["strips"]),)
        if sig != self._sig:
            for s in self.strips:
                s.destroy()
            self.strips = [Strip(self, i) for i in range(len(self.app.cfg["strips"]))]
            for s in self.strips:
                self.strip_box.pack_start(s, False, False, 0)
            self.strip_box.show_all()
            self._sig = sig
        self.refresh()
        self._apply_view()

    def refresh(self):
        for s in self.strips:
            s.load()

    def set_channel(self, src, ch, db=None, mute=None):
        self.app.engine.set_channel(src, ch, db=db, mute=mute)
        for s in self.strips:                       # strips linked to the same channel move together
            if s.spec["src"] == src and s.spec["ch"] == ch:
                s.load()

    def cycle(self, idx, step):
        lst = self.channel_list()
        s = self.app.cfg["strips"][idx]
        try:
            i = lst.index((s["src"], s["ch"]))
        except ValueError:
            i = -1
        s["src"], s["ch"] = lst[(i + step) % len(lst)]
        self.app.save()
        self.strips[idx].meter.surface = None
        self.strips[idx].load()
        self._update_sources()

    # ------------------------------------------------------------ view
    def _apply_view(self):
        combined = self.app.cfg["viz"]["view"] == "combined" and self.analyzer.has_spectrum
        self.combined.set_visible(combined)
        for s in self.strips:
            s.meter.set_visible(not combined)
        self._sync_settings()

    def start(self):
        self.rebuild()
        self._update_sources()
        if not self._timer:
            self._last = GLib.get_monotonic_time() / 1e6
            self._timer = GLib.timeout_add(33, self._frame)

    def stop(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = None
        self.analyzer.stop()

    def _update_sources(self):
        eng = self.app.engine
        src = {}
        for s in self.app.cfg["strips"]:
            if s["src"] == "M":
                src["M"] = (COMBINED, eng.master_positions())
            else:
                o = eng._out(s["src"])
                if o and o.get("target"):
                    src[o["id"]] = (o["target"], eng.device_positions(o))
        self.analyzer.set_sources(src)

    def _frame(self):
        now = GLib.get_monotonic_time() / 1e6
        self.frame_dt = min(max(now - self._last, 0.01), 0.2)
        self._last = now
        if not self.analyzer.taps or any(t.proc is None for t in self.analyzer.taps.values()):
            self._update_sources()       # a tap died (device unplugged, PipeWire restart)
        peaks = self.analyzer.peaks()
        combined = self.combined.get_visible()
        lanes = []
        for s in self.strips:
            pk = peaks.get(s.spec["src"], {}).get(s.spec["ch"])
            s.feed(pk, now)
            if combined:
                lanes.append((self.analyzer.spectrum(s.spec["src"], s.spec["ch"], 96), s.meter_color()))
            elif s.viz == "spectrogram":
                s.meter.add_row(self.analyzer.spectrum(s.spec["src"], s.spec["ch"], 48))
                s.meter.queue_draw()
        if combined:
            self.combined.add_column(lanes)
            lv = [s.meter.level_db for s in self.strips]
            if self.app.cfg["viz"]["bars"] == "mono":
                self.combined.levels = [max(lv, default=MIN_DB)]
            else:
                left = [s.meter.level_db for s in self.strips if s.spec["ch"].endswith("L") or s.spec["ch"] in ("FC", "MONO", "LFE")]
                right = [s.meter.level_db for s in self.strips if s.spec["ch"].endswith("R") or s.spec["ch"] in ("FC", "MONO", "LFE")]
                self.combined.levels = [max(left, default=MIN_DB), max(right, default=MIN_DB)]
        return True

    # -------------------------------------------------------- settings box
    def _settings_popover(self):
        pop = Gtk.Popover()
        pop.get_style_context().add_class("zoreq-pop")
        g = Gtk.Grid(row_spacing=6, column_spacing=8, margin=10)
        self._st_loading = False
        r = 0

        def head(text):
            nonlocal r
            lb = Gtk.Label(label=text, xalign=0)
            lb.get_style_context().add_class("zoreq-title")
            g.attach(lb, 0, r, 3, 1)
            r += 1

        def radios(options, cb):
            nonlocal r
            box = Gtk.Box(spacing=0)
            box.get_style_context().add_class("linked")
            btns, first = [], None
            for key, label in options:
                b = Gtk.RadioButton.new_with_label_from_widget(first, label)
                b.set_mode(False)            # draw as linked pill buttons
                first = first or b
                b.connect("toggled", lambda w, k=key: w.get_active() and not self._st_loading and cb(k))
                box.add(b)
                btns.append((key, b))
            g.attach(box, 0, r, 3, 1)
            r += 1
            return btns

        head("Visualizers")
        self._st_view = radios((("strips", "Per channel"), ("combined", "One spectrogram")),
                               lambda k: self._set_viz("view", k))
        lb = Gtk.Label(label="Level bars", xalign=0)
        g.attach(lb, 0, r, 1, 1)
        box = Gtk.Box(spacing=0)
        box.get_style_context().add_class("linked")
        self._st_bars, first = [], None
        for key, label in (("mono", "Mono"), ("stereo", "Stereo")):
            b = Gtk.RadioButton.new_with_label_from_widget(first, label)
            b.set_mode(False)
            first = first or b
            b.connect("toggled", lambda w, k=key: w.get_active() and not self._st_loading and self._set_viz("bars", k))
            box.add(b)
            self._st_bars.append((key, b))
        g.attach(box, 1, r, 2, 1)
        r += 1
        if not self.analyzer.has_spectrum:
            note = Gtk.Label(label="Spectrograms need python3-numpy", xalign=0)
            note.get_style_context().add_class("zoreq-dim")
            g.attach(note, 0, r, 3, 1)
            r += 1

        head("Colours")
        self._st_color = radios((("channel", "Per channel"), ("single", "Single"), ("off", "Off")),
                                lambda k: self._set_viz("coloring", k))
        self._st_meters = Gtk.CheckButton(label="Level meters")
        self._st_meters.connect("toggled", lambda w: not self._st_loading and self._set_viz("color_meters", w.get_active()))
        self._st_faders = Gtk.CheckButton(label="Fader lines")
        self._st_faders.connect("toggled", lambda w: not self._st_loading and self._set_viz("color_faders", w.get_active()))
        g.attach(self._st_meters, 0, r, 1, 1)
        g.attach(self._st_faders, 1, r, 2, 1)
        r += 1
        self._st_single = self._swatch_button("single")
        lb = Gtk.Label(label="Single colour", xalign=0)
        g.attach(lb, 0, r, 1, 1)
        g.attach(self._st_single, 1, r, 1, 1)
        r += 1
        self._st_chan_box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=4,
                                        column_spacing=4, row_spacing=4)
        self._st_chan_btns = {}
        for ch in ("FL", "FR", "FC", "LFE", "RL", "RR", "SL", "SR"):
            b = self._swatch_button(ch)
            self._st_chan_btns[ch] = b
            self._st_chan_box.add(b)
        g.attach(self._st_chan_box, 0, r, 3, 1)
        g.show_all()
        pop.add(g)
        pop.connect("show", lambda *_: self._sync_settings())
        return pop

    def _swatch_button(self, key):
        """A colour chip that opens a small palette of swatches."""
        mb = Gtk.MenuButton()
        mb.get_style_context().add_class("zoreq-swatch-btn")
        box = Gtk.Box(spacing=4)
        chip = Gtk.DrawingArea()
        chip.set_size_request(14, 14)
        chip.connect("draw", self._draw_chip, key)
        box.pack_start(chip, False, False, 0)
        if key != "single":
            box.pack_start(Gtk.Label(label=ch_abbrev(key)), False, False, 0)
        mb.add(box)
        pop = Gtk.Popover()
        grid = Gtk.Grid(row_spacing=4, column_spacing=4, margin=6)
        for i, hexc in enumerate(SWATCHES):
            b = Gtk.Button()
            b.get_style_context().add_class("zoreq-swatch")
            da = Gtk.DrawingArea()
            da.set_size_request(18, 18)
            da.connect("draw", lambda w, cr, c=hexc: (cr.set_source_rgb(*hex_rgb(c)), _rrect(cr, 0, 0, 18, 18, 4), cr.fill()))
            b.add(da)
            b.connect("clicked", self._pick_color, key, hexc, pop)
            grid.attach(b, i % 6, i // 6, 1, 1)
        grid.show_all()
        pop.add(grid)
        mb.set_popover(pop)
        return mb

    def _draw_chip(self, w, cr, key):
        vz = self.app.cfg["viz"]
        c = vz["single_color"] if key == "single" else vz["colors"].get(key, CHANNEL_COLORS.get(key, "#a0defe"))
        cr.set_source_rgb(*hex_rgb(c))
        _rrect(cr, 0, 0, 14, 14, 3)
        cr.fill()

    def _pick_color(self, _b, key, hexc, pop):
        vz = self.app.cfg["viz"]
        if key == "single":
            vz["single_color"] = hexc
            vz["coloring"] = "single"
        else:
            vz["colors"][key] = hexc
            vz["coloring"] = "channel"
        pop.popdown()
        self._after_viz_change()

    def _set_viz(self, key, value):
        self.app.cfg["viz"][key] = value
        self._after_viz_change()

    def _after_viz_change(self):
        self.app.save()
        self.combined.surface = None
        for s in self.strips:
            s.meter.surface = None
            s.meter.queue_draw()
            s.fader.queue_draw()
        self._apply_view()
        self.queue_draw()

    def _sync_settings(self):
        vz = self.app.cfg["viz"]
        self._st_loading = True
        for k, b in self._st_view:
            b.set_active(vz["view"] == k)
            if k == "combined":
                b.set_sensitive(self.analyzer.has_spectrum)
        for k, b in self._st_bars:
            b.set_active(vz["bars"] == k)
            b.set_sensitive(vz["view"] == "combined")
        for k, b in self._st_color:
            b.set_active(vz["coloring"] == k)
        on = vz["coloring"] != "off"
        self._st_meters.set_active(vz.get("color_meters", True))
        self._st_faders.set_active(vz.get("color_faders", True))
        self._st_meters.set_sensitive(on)
        self._st_faders.set_sensitive(on)
        self._st_single.set_sensitive(vz["coloring"] == "single")
        present = {s.spec["ch"] for s in self.strips}
        for ch, b in self._st_chan_btns.items():
            b.set_visible(ch in present or ch in ("FL", "FR"))
            b.set_sensitive(vz["coloring"] == "channel")
            b.queue_draw()
        self._st_single.queue_draw()
        self._st_loading = False
