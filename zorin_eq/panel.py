"""The popup panel, styled after Zorin's Quick Settings menu."""
import math
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from . import dsp  # noqa: E402
from .config import MAX_BANDS, MAX_DELAY_MS, PRESETS, new_output  # noqa: E402

WIDTH = 400
DOT = "●"


def _label(text, cls=None, xalign=0.0, **kw):
    lb = Gtk.Label(label=text, xalign=xalign, **kw)
    if cls:
        for c in cls.split():
            lb.get_style_context().add_class(c)
    return lb


def _icon_button(icon, tip, cb, toggle=False):
    b = Gtk.ToggleButton() if toggle else Gtk.Button()
    b.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
    b.set_tooltip_text(tip)
    b.get_style_context().add_class("zoreq-icon")
    b.connect("toggled" if toggle else "clicked", cb)
    return b


def _ellipsize_combo(combo, chars=22):
    for r in combo.get_cells():
        if isinstance(r, Gtk.CellRendererText):
            r.set_property("ellipsize", Pango.EllipsizeMode.END)
            r.set_property("max-width-chars", chars)
            r.set_property("width-chars", min(chars, 12))


class QuickToggle(Gtk.ToggleButton):
    """Two-line pill toggle like the ones in GNOME/Zorin Quick Settings."""

    def __init__(self, icon, title):
        super().__init__()
        self.get_style_context().add_class("zoreq-toggle")
        box = Gtk.Box(spacing=10)
        box.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON), False, False, 0)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.title = _label(title, "zoreq-title")
        self.sub = _label("", "zoreq-sub")
        self.sub.set_ellipsize(Pango.EllipsizeMode.END)
        self.title.set_ellipsize(Pango.EllipsizeMode.END)
        v.pack_start(self.title, False, False, 0)
        v.pack_start(self.sub, False, False, 0)
        box.pack_start(v, True, True, 0)
        self.add(box)


class Curve(Gtk.DrawingArea):
    """Frequency response; in parametric mode the band dots can be dragged
    (left/right = frequency, up/down = gain, scroll = Q)."""
    PAD_L, PAD_R, PAD_T, PAD_B = 26, 6, 6, 14

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.set_size_request(-1, 108)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                        Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.SCROLL_MASK |
                        Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", self._press)
        self.connect("button-release-event", lambda *_: setattr(self, "drag", None))
        self.connect("motion-notify-event", self._motion)
        self.connect("scroll-event", self._scroll)
        self.drag = None
        self.hover = None
        self.freqs = dsp.log_freqs(140)

    # coordinate helpers
    def _geom(self):
        a = self.get_allocation()
        return self.PAD_L, self.PAD_T, a.width - self.PAD_L - self.PAD_R, a.height - self.PAD_T - self.PAD_B

    def _range(self):
        return 18.0

    def fx(self, f):
        x, _y, w, _h = self._geom()
        return x + w * math.log(f / 20.0) / math.log(1000.0)

    def xf(self, px):
        x, _y, w, _h = self._geom()
        return 20.0 * 1000.0 ** min(max((px - x) / w, 0.0), 1.0)

    def gy(self, g):
        _x, y, _w, h = self._geom()
        r = self._range()
        return y + h * (1 - (max(min(g, r), -r) + r) / (2 * r))

    def yg(self, py):
        _x, y, _w, h = self._geom()
        r = self._range()
        return (1 - (py - y) / h) * 2 * r - r

    def _band_points(self, o):
        pts = []
        if o.get("mode") != "parametric":
            return pts
        for i, b in enumerate(o["bands"]):
            g = b["gain"] if b["type"] in dsp.GAIN_TYPES else 0.0
            pts.append((i, self.fx(b["freq"]), self.gy(g)))
        return pts

    def _draw(self, _w, cr):
        o = self.panel.cur_output()
        pal = self.panel.app.pal
        fg, acc = pal["fg_rgb"], pal["accent_rgb"]
        x0, y0, w, h = self._geom()
        cr.set_line_width(1)
        cr.set_font_size(8.5)
        # grid
        for g in (-12, -6, 0, 6, 12):
            y = round(self.gy(g)) + 0.5
            cr.set_source_rgba(*fg, 0.22 if g == 0 else 0.08)
            cr.move_to(x0, y)
            cr.line_to(x0 + w, y)
            cr.stroke()
            cr.set_source_rgba(*fg, 0.45)
            t = f"{g:+d}" if g else "0"
            ext = cr.text_extents(t)
            cr.move_to(x0 - 4 - ext.width, y + 3)
            cr.show_text(t)
        for f, t in ((50, "50"), (100, "100"), (200, ""), (500, "500"), (1000, "1k"),
                     (2000, ""), (5000, "5k"), (10000, "10k")):
            x = round(self.fx(f)) + 0.5
            cr.set_source_rgba(*fg, 0.08)
            cr.move_to(x, y0)
            cr.line_to(x, y0 + h)
            cr.stroke()
            if t:
                cr.set_source_rgba(*fg, 0.45)
                ext = cr.text_extents(t)
                cr.move_to(x - ext.width / 2, y0 + h + 11)
                cr.show_text(t)
        if not o:
            return
        bypass = not self.panel.app.cfg.get("eq_enabled", True)
        cl = dsp.band_coeffs(o)
        pts = [(self.fx(f), self.gy(dsp.magnitude_db(cl, f) if cl else 0.0)) for f in self.freqs]
        col = fg if bypass else acc
        # fill
        cr.move_to(pts[0][0], self.gy(0))
        for x, y in pts:
            cr.line_to(x, y)
        cr.line_to(pts[-1][0], self.gy(0))
        cr.close_path()
        cr.set_source_rgba(*col, 0.10 if bypass else 0.18)
        cr.fill()
        cr.move_to(*pts[0])
        for x, y in pts[1:]:
            cr.line_to(x, y)
        cr.set_source_rgba(*col, 0.5 if bypass else 1.0)
        cr.set_line_width(2)
        cr.stroke()
        # band handles
        sel = self.panel.selected_band
        for i, x, y in self._band_points(o):
            on = o["bands"][i].get("on", True)
            cr.arc(x, y, 6.5 if i in (sel, self.hover) else 5, 0, 2 * math.pi)
            cr.set_source_rgba(*(acc if on else fg), 1.0 if on else 0.4)
            cr.fill_preserve()
            cr.set_source_rgba(*pal["bg_rgb"], 1)
            cr.set_line_width(1.5)
            cr.stroke()
            cr.set_source_rgba(*pal["bg_rgb"], 1)
            cr.set_font_size(8)
            t = str(i + 1)
            ext = cr.text_extents(t)
            cr.move_to(x - ext.width / 2 - ext.x_bearing, y + ext.height / 2)
            cr.show_text(t)

    def _hit(self, ex, ey):
        o = self.panel.cur_output()
        if not o:
            return None
        best, bd = None, 12 ** 2
        for i, x, y in self._band_points(o):
            d = (x - ex) ** 2 + (y - ey) ** 2
            if d < bd:
                best, bd = i, d
        return best

    def _press(self, _w, ev):
        i = self._hit(ev.x, ev.y)
        if i is not None:
            self.drag = i
            self.panel.select_band(i)
        return True

    def _motion(self, _w, ev):
        o = self.panel.cur_output()
        if self.drag is not None and o:
            b = o["bands"][self.drag]
            b["freq"] = round(min(max(self.xf(ev.x), 20.0), 20000.0), 1)
            if b["type"] in dsp.GAIN_TYPES:
                b["gain"] = round(min(max(self.yg(ev.y), -24.0), 24.0) * 2) / 2
            self.panel.band_changed(self.drag, from_curve=True)
        else:
            h = self._hit(ev.x, ev.y)
            if h != self.hover:
                self.hover = h
                self.queue_draw()
        return True

    def _scroll(self, _w, ev):
        o = self.panel.cur_output()
        i = self._hit(ev.x, ev.y)
        if i is None:
            i = self.panel.selected_band
        if o is None or i is None or o.get("mode") != "parametric" or i >= len(o["bands"]):
            return False
        ok, dx, dy = ev.get_scroll_deltas()
        if not ok:
            dy = -1 if ev.direction == Gdk.ScrollDirection.UP else 1
        b = o["bands"][i]
        b["q"] = round(min(max(b["q"] * (0.9 ** (-dy)), 0.1), 10.0), 2)
        self.panel.band_changed(i, from_curve=True)
        return True


class BandRow(Gtk.Box):
    def __init__(self, panel, idx):
        super().__init__(spacing=4)
        sg = panel.col_groups
        self.panel, self.idx = panel, idx
        self.num = _label(str(idx + 1), "zoreq-dim zoreq-small", xalign=0.5)
        self.num.set_size_request(14, -1)
        self.on = Gtk.CheckButton()
        self.on.set_tooltip_text("Band on/off")
        self.type = Gtk.ComboBoxText()
        for key, lab in dsp.FILTER_TYPES:
            self.type.append(key, lab)
        _ellipsize_combo(self.type, 8)
        self.type.connect("notify::popup-shown", panel.on_popup_shown)
        self.freq = Gtk.SpinButton.new_with_range(20, 20000, 1)
        self.freq.set_digits(0)
        self.freq.set_width_chars(5)
        for sp in (self.freq,):
            sp.get_style_context().add_class("zoreq-compact")
        self.gain = Gtk.SpinButton.new_with_range(-24, 24, 0.5)
        self.gain.set_digits(1)
        self.gain.set_width_chars(4)
        self.q = Gtk.SpinButton.new_with_range(0.1, 10, 0.05)
        self.q.set_digits(2)
        self.q.set_width_chars(4)
        for sp in (self.freq, self.gain, self.q):
            sp.set_numeric(True)
            sp.get_style_context().add_class("zoreq-compact")
        rm = _icon_button("window-close-symbolic", "Remove band", lambda *_: panel.remove_band(self.idx))
        for col, wdg in enumerate((self.num, self.on, self.type, self.freq, self.gain, self.q, rm)):
            sg[col].add_widget(wdg)
            self.pack_start(wdg, wdg is self.type, wdg is self.type, 0)
        self.on.connect("toggled", self._changed)
        self.type.connect("changed", self._changed)
        for sp in (self.freq, self.gain, self.q):
            sp.connect("value-changed", self._changed)
            sp.connect("focus-in-event", lambda *_: panel.select_band(self.idx, redraw_rows=False) or False)

    def load(self, b):
        self.on.set_active(b.get("on", True))
        self.type.set_active_id(b["type"])
        self.freq.set_value(b["freq"])
        self.gain.set_value(b["gain"])
        self.q.set_value(b["q"])
        self.gain.set_sensitive(b["type"] in dsp.GAIN_TYPES)

    def _changed(self, *_):
        if self.panel.loading:
            return
        o = self.panel.cur_output()
        if not o or self.idx >= len(o["bands"]):
            return
        b = o["bands"][self.idx]
        b.update(on=self.on.get_active(), type=self.type.get_active_id() or "peaking",
                 freq=self.freq.get_value(), gain=self.gain.get_value(), q=self.q.get_value())
        self.gain.set_sensitive(b["type"] in dsp.GAIN_TYPES)
        self.panel.select_band(self.idx, redraw_rows=False)
        self.panel.band_changed(self.idx)


class Panel(Gtk.Window):
    def __init__(self, app):
        super().__init__(type=Gtk.WindowType.TOPLEVEL, title="Zorin EQ")
        self.app = app
        self.loading = False
        self.selected_band = None
        self.popups_open = 0
        self.hidden_at = 0.0
        self._hide_src = None
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.set_icon_name("zorin-eq")
        self.get_style_context().add_class("zoreq")
        vis = self.get_screen().get_rgba_visual()
        if vis:
            self.set_visual(vis)
            self.set_app_paintable(True)
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("key-press-event", self._on_key)
        self.connect("delete-event", lambda *_: self.hide_panel() or True)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=8)
        shell = Gtk.Box(spacing=12)
        shell.get_style_context().add_class("zoreq-panel")
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_size_request(WIDTH, -1)
        shell.pack_start(root, False, False, 0)
        from .mixer import Mixer
        self.mixer = Mixer(app)
        mixcard = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        mixcard.get_style_context().add_class("zoreq-card")
        mixcard.pack_start(self.mixer, True, True, 0)
        shell.pack_start(mixcard, True, True, 0)
        outer.add(shell)
        self.add(outer)

        # problems banner
        self.banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.banner.get_style_context().add_class("zoreq-banner")
        self.banner_label = _label("", wrap=True, max_width_chars=50)
        self.banner.add(self.banner_label)
        bb = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        b = Gtk.Button(label="Check again")
        b.connect("clicked", lambda *_: self.app.recheck())
        bb.add(b)
        self.banner.add(bb)
        root.add(self.banner)

        # quick toggles (like the Wi-Fi / Bluetooth tiles)
        grid = Gtk.Box(spacing=12, homogeneous=True)
        self.t_eq = QuickToggle("multimedia-equalizer-symbolic", "Equalizer")
        if not Gtk.IconTheme.get_default().has_icon("multimedia-equalizer-symbolic"):
            self.t_eq.get_child().get_children()[0].set_from_icon_name("preferences-system-symbolic", Gtk.IconSize.BUTTON)
        self.t_eq.connect("toggled", self._on_eq_toggle)
        self.t_def = QuickToggle("audio-speakers-symbolic", "Zorin EQ")
        self.t_def.connect("toggled", self._on_default_toggle)
        grid.add(self.t_eq)
        grid.add(self.t_def)
        root.add(grid)

        # ---------------- output card
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.get_style_context().add_class("zoreq-card")
        row = Gtk.Box(spacing=6)
        row.pack_start(_label("Device", "zoreq-title"), False, False, 0)
        self.dev_combo = Gtk.ComboBoxText()
        self.dev_combo.set_tooltip_text("Devices Zorin EQ plays to; each has its own EQ, delay and faders")
        _ellipsize_combo(self.dev_combo, 20)
        self.dev_combo.connect("changed", self._on_device_selected)
        self.dev_combo.connect("notify::popup-shown", self.on_popup_shown)
        row.pack_start(self.dev_combo, True, True, 0)
        self.add_btn = Gtk.MenuButton()
        self.add_btn.set_image(Gtk.Image.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON))
        self.add_btn.set_tooltip_text("Add a device")
        self.add_btn.get_style_context().add_class("zoreq-icon")
        self.add_pop = Gtk.Popover()
        self.add_pop.get_style_context().add_class("zoreq-pop")
        self.add_btn.set_popover(self.add_pop)
        self.add_btn.connect("toggled", self._fill_add_popover)
        row.pack_start(self.add_btn, False, False, 0)
        self.rm_btn = _icon_button("list-remove-symbolic", "Remove this device", self._on_remove_output)
        row.pack_start(self.rm_btn, False, False, 0)
        card.add(row)

        row = Gtk.Box(spacing=6)
        self.out_status = _label("", "zoreq-small")
        self.out_status.set_ellipsize(Pango.EllipsizeMode.END)
        row.pack_start(self.out_status, True, True, 0)
        # Processing / Mute toggle for the selected device
        self.proc_btn = Gtk.ToggleButton()
        self.proc_btn.get_style_context().add_class("zoreq-proc")
        pb = Gtk.Box(spacing=6)
        self.proc_icon = Gtk.Image()
        self.proc_label = Gtk.Label()
        pb.pack_start(self.proc_icon, False, False, 0)
        pb.pack_start(self.proc_label, False, False, 0)
        self.proc_btn.add(pb)
        self.proc_btn.connect("toggled", self._on_proc_toggle)
        row.pack_start(self.proc_btn, False, False, 0)
        card.add(row)

        self.delay_scale, self.delay_spin = self._slider_row(card, "Delay", 0, 500, 0.5, "ms", self._on_delay,
                                                             spin_max=MAX_DELAY_MS)
        self.pre_scale, self.pre_spin = self._slider_row(card, "Preamp", -24, 12, 0.5, "dB", self._on_preamp)
        self.auto_hr = Gtk.CheckButton(label="Auto headroom (prevent clipping from boosts)")
        self.auto_hr.get_child().get_style_context().add_class("zoreq-small")
        self.auto_hr.connect("toggled", self._on_auto_hr)
        card.add(self.auto_hr)
        root.add(card)

        # ---------------- EQ card
        eq = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        eq.get_style_context().add_class("zoreq-card")
        row = Gtk.Box(spacing=6)
        modes = Gtk.Box()
        modes.get_style_context().add_class("linked")
        self.m_basic = Gtk.ToggleButton(label="Basic")
        self.m_param = Gtk.ToggleButton(label="Parametric")
        self.m_basic.connect("toggled", self._on_mode, "basic")
        self.m_param.connect("toggled", self._on_mode, "parametric")
        modes.add(self.m_basic)
        modes.add(self.m_param)
        row.pack_start(modes, False, False, 0)
        self.preset_combo = Gtk.ComboBoxText()
        self.preset_combo.append("", "Presets")
        for name in PRESETS:
            self.preset_combo.append(name, name)
        self.preset_combo.set_active_id("")
        self.preset_combo.connect("changed", self._on_preset)
        self.preset_combo.connect("notify::popup-shown", self.on_popup_shown)
        row.pack_end(self.preset_combo, False, False, 0)
        self.add_band_btn = Gtk.Button(label="Add band")
        self.add_band_btn.connect("clicked", self._on_add_band)
        row.pack_end(self.add_band_btn, False, False, 0)
        row.pack_end(_icon_button("edit-undo-symbolic", "Reset this EQ to flat", self._on_reset), False, False, 0)
        eq.add(row)

        self.curve = Curve(self)
        eq.add(self.curve)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self.stack.set_homogeneous(True)
        # basic page: 10 vertical sliders
        basic = Gtk.Box(spacing=0, homogeneous=True)
        self.gscales, self.glabels = [], []
        for i, f in enumerate(dsp.GRAPHIC_FREQS):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            val = _label("0", "zoreq-dim zoreq-small", xalign=0.5)
            sc = Gtk.Scale(orientation=Gtk.Orientation.VERTICAL,
                           adjustment=Gtk.Adjustment(0, -12, 12, 0.5, 1, 0))
            sc.set_inverted(True)
            sc.set_draw_value(False)
            sc.add_mark(0, Gtk.PositionType.RIGHT, None)
            sc.set_size_request(-1, 118)
            sc.connect("value-changed", self._on_graphic, i)
            fl = _label(f"{f // 1000}k" if f >= 1000 else str(f), "zoreq-small", xalign=0.5)
            col.pack_start(val, False, False, 0)
            col.pack_start(sc, True, True, 0)
            col.pack_start(fl, False, False, 0)
            basic.add(col)
            self.gscales.append(sc)
            self.glabels.append(val)
        self.stack.add_named(basic, "basic")
        # parametric page
        param = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hdr = Gtk.Box(spacing=4)
        self.col_groups = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(7)]
        for col, (text, exp) in enumerate((("#", False), ("", False), ("Type", True), ("Freq (Hz)", False),
                                           ("Gain (dB)", False), ("Q", False), ("", False))):
            lb = _label(text, "zoreq-dim zoreq-small", xalign=0.5)
            self.col_groups[col].add_widget(lb)
            hdr.pack_start(lb, exp, exp, 0)
        param.pack_start(hdr, False, False, 0)
        self.band_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.add(self.band_box)
        param.pack_start(sw, True, True, 0)
        self.stack.add_named(param, "parametric")
        eq.add(self.stack)
        root.add(eq)

        # footer
        foot = Gtk.Box(spacing=6)
        self.status_dot = _label(DOT, "zoreq-dot-idle")
        self.status_text = _label("", "zoreq-small")
        self.status_text.set_ellipsize(Pango.EllipsizeMode.END)
        foot.pack_start(self.status_dot, False, False, 0)
        foot.pack_start(self.status_text, True, True, 0)
        foot.pack_end(_icon_button("view-refresh-symbolic", "Restart the audio engine",
                                   lambda *_: self.app.restart_engine()), False, False, 0)
        foot.pack_end(_icon_button("dialog-information-symbolic", "Diagnostics (dependencies & PipeWire)",
                                   lambda *_: self.app.show_diagnostics(self)), False, False, 0)
        root.add(foot)
        self.band_rows = []
        outer.show_all()

    # -------------------------------------------------------------- helpers
    def _slider_row(self, parent, name, lo, hi, step, unit, cb, spin_max=None):
        row = Gtk.Box(spacing=8)
        lb = _label(name, "zoreq-dim")
        lb.set_size_request(52, -1)
        sc = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=Gtk.Adjustment(0, lo, hi, step, step * 10, 0))
        sc.set_draw_value(False)
        sp = Gtk.SpinButton.new_with_range(lo, spin_max if spin_max is not None else hi, step)
        sp.set_digits(1)
        sp.set_width_chars(5)
        sp.set_numeric(True)
        unit_l = _label(unit, "zoreq-dim zoreq-small")
        unit_l.set_size_request(18, -1)
        row.pack_start(lb, False, False, 0)
        row.pack_start(sc, True, True, 0)
        row.pack_start(sp, False, False, 0)
        row.pack_start(unit_l, False, False, 0)
        parent.add(row)

        def from_scale(*_):
            if not self.loading:
                self.loading = True
                sp.set_value(sc.get_value())
                self.loading = False
                cb(sc.get_value())

        def from_spin(*_):
            if not self.loading:
                self.loading = True
                sc.set_value(min(sp.get_value(), hi))
                self.loading = False
                cb(sp.get_value())
        sc.connect("value-changed", from_scale)
        sp.connect("value-changed", from_spin)
        return sc, sp

    def cur_output(self):
        outs = self.app.cfg["outputs"]
        i = self.app.cfg.get("selected", 0)
        return outs[i] if 0 <= i < len(outs) else (outs[0] if outs else None)

    def _changed(self, o=None, structural=False):
        o = o or self.cur_output()
        self.app.engine.queue_params(o)
        if structural:
            self.app.engine.poke()
        self.app.save()
        self.curve.queue_draw()

    # ------------------------------------------------------------- populate
    def reload(self):
        self.loading = True
        try:
            cfg = self.app.cfg
            self.t_eq.set_active(cfg.get("eq_enabled", True))
            self.t_eq.sub.set_text("On" if cfg.get("eq_enabled", True) else "Bypassed (flat)")
            self._fill_devices()
            o = self.cur_output()
            if o:
                self.rm_btn.set_sensitive(len(cfg["outputs"]) > 1)
                self.proc_btn.set_active(not o.get("mute", False))
                self._proc_look(not o.get("mute", False))
                self.delay_scale.set_value(min(o["delay_ms"], 500))
                self.delay_spin.set_value(o["delay_ms"])
                self.pre_scale.set_value(o["preamp_db"])
                self.pre_spin.set_value(o["preamp_db"])
                self.auto_hr.set_active(o.get("auto_headroom", True))
                param = o.get("mode") == "parametric"
                self.m_basic.set_active(not param)
                self.m_param.set_active(param)
                self.stack.set_visible_child_name("parametric" if param else "basic")
                self.add_band_btn.set_visible(param)
                self.preset_combo.set_visible(not param)
                self.add_band_btn.set_sensitive(len(o["bands"]) < MAX_BANDS)
                for sc, lb, g in zip(self.gscales, self.glabels, o["graphic"]):
                    sc.set_value(g)
                    lb.set_text(f"{g:+.1f}" if g else "0")
                self._build_band_rows(o)
            self.refresh_status()
        finally:
            self.loading = False
        self.curve.queue_draw()
        if self.get_visible():
            self.mixer.rebuild()

    def _fill_devices(self):
        """Numbered list of the devices that have been added."""
        cfg = self.app.cfg
        present = {x["name"] for x in self.app.engine.snap.hardware_sinks()}
        self.dev_combo.remove_all()
        for i, o in enumerate(cfg["outputs"]):
            name = o.get("name") or o.get("target") or "no device"
            gone = "" if o.get("target") in present else "  (not connected)"
            self.dev_combo.append(str(i), f"{i + 1} \u00b7 {name}{gone}")
        self.dev_combo.set_active_id(str(min(cfg.get("selected", 0), len(cfg["outputs"]) - 1)))
        self._dev_names = tuple(sorted(present))

    def _fill_add_popover(self, btn):
        if not btn.get_active():
            return
        for c in self.add_pop.get_children():
            c.destroy()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin=6)
        box.add(_label("Add a device", "zoreq-title"))
        used = {o.get("target") for o in self.app.cfg["outputs"]}
        free = [x for x in self.app.engine.snap.hardware_sinks() if x["name"] not in used]
        for sink in free:
            b = Gtk.ModelButton(text=f"{sink['desc']}  ({len(sink['positions'])} ch)")
            b.connect("clicked", self._on_add_output, sink)
            box.add(b)
        if not free:
            box.add(_label("Every device is already added", "zoreq-dim"))
        box.show_all()
        self.add_pop.add(box)

    def devices_maybe_changed(self):
        names = tuple(sorted(s["name"] for s in self.app.engine.snap.hardware_sinks()))
        if names != getattr(self, "_dev_names", None) and not self.popups_open:
            self.loading = True
            self._fill_devices()
            self.loading = False
            if self.get_visible():
                self.mixer.rebuild()
        elif self.get_visible():
            self.mixer.refresh()      # master faders follow GNOME's volume slider

    def _build_band_rows(self, o):
        n = len(o["bands"])
        while len(self.band_rows) < n:
            r = BandRow(self, len(self.band_rows))
            self.band_rows.append(r)
            self.band_box.add(r)
        while len(self.band_rows) > n:
            self.band_rows.pop().destroy()
        for r, b in zip(self.band_rows, o["bands"]):
            r.load(b)
        self.band_box.show_all()
        if n == 0:
            self.selected_band = None

    def refresh_status(self):
        eng = self.app.engine
        problems = self.app.problems
        if problems:
            lines = ["Audio processing won't work:"]
            for r in problems:
                lines.append(f"• {r.name}: {r.detail}" + (f"\n    fix: {r.fix}" if r.fix else ""))
            self.banner_label.set_text("\n".join(lines))
            self.banner.show()
        else:
            self.banner.hide()
        level, text = eng.overall() if not problems else ("error", "Processing unavailable (see above)")
        self._set_dot(self.status_dot, level)
        self.status_text.set_text(text)
        was = self.loading
        self.loading = True
        self.t_def.set_active(eng.is_default)
        self.t_def.sub.set_text("Default output" if eng.is_default else "Not in use — click to route")
        self.loading = was
        o = self.cur_output()
        if o:
            lv, tx = eng.out_status.get(o["id"], ("idle", "Not started"))
            self.out_status.set_text(f"{DOT}  {tx}")
            for c in ("ok", "warn", "error", "idle"):
                self.out_status.get_style_context().remove_class(f"zoreq-dot-{c}")
            self.out_status.get_style_context().add_class(f"zoreq-dot-{lv}")
        self.devices_maybe_changed()

    @staticmethod
    def _set_dot(lbl, level):
        ctx = lbl.get_style_context()
        for c in ("ok", "warn", "error", "idle"):
            ctx.remove_class(f"zoreq-dot-{c}")
        ctx.add_class(f"zoreq-dot-{level}")

    # ------------------------------------------------------------- handlers
    def _on_eq_toggle(self, btn):
        if self.loading:
            return
        self.app.cfg["eq_enabled"] = btn.get_active()
        btn.sub.set_text("On" if btn.get_active() else "Bypassed (flat)")
        self.app.engine.queue_params()
        self.app.save()
        self.app.on_status()
        self.curve.queue_draw()

    def _on_default_toggle(self, btn):
        if self.loading:
            return
        if btn.get_active():
            self.app.engine.use_as_default()
        else:
            self.app.engine._restore_default()
            self.app.engine.poke()

    def _on_device_selected(self, combo):
        if self.loading or combo.get_active_id() is None:
            return
        self.app.cfg["selected"] = int(combo.get_active_id())
        self.selected_band = None
        self.app.save()
        self.reload()

    def _on_add_output(self, _btn, sink):
        cfg = self.app.cfg
        o = new_output(sink["name"], sink["desc"])
        cfg["outputs"].append(o)
        cfg["selected"] = len(cfg["outputs"]) - 1
        self.app.save()
        self.app.engine._reconcile()
        self.app.engine.poke()
        self.reload()

    def _on_remove_output(self, *_):
        cfg = self.app.cfg
        i = cfg.get("selected", 0)
        if len(cfg["outputs"]) <= 1 or not 0 <= i < len(cfg["outputs"]):
            return
        o = cfg["outputs"].pop(i)
        self.app.engine.out_status.pop(o["id"], None)
        cfg["selected"] = max(0, i - 1)
        self.app.save()
        self.app.engine._reconcile()
        self.app.engine.poke()
        self.reload()

    def _proc_look(self, processing):
        self.proc_label.set_text("Processing" if processing else "Muted")
        self.proc_icon.set_from_icon_name("audio-volume-high-symbolic" if processing else
                                          "audio-volume-muted-symbolic", Gtk.IconSize.BUTTON)
        ctx = self.proc_btn.get_style_context()
        (ctx.remove_class if processing else ctx.add_class)("zoreq-muted")
        self.proc_btn.set_tooltip_text("Click to mute this device" if processing else "Click to resume processing")

    def _on_proc_toggle(self, btn):
        self._proc_look(btn.get_active())
        if self.loading:
            return
        self.cur_output()["mute"] = not btn.get_active()
        self._changed()
        self.app.engine.poke()

    def _on_delay(self, v):
        self.cur_output()["delay_ms"] = round(v, 2)
        self._changed()

    def _on_preamp(self, v):
        self.cur_output()["preamp_db"] = round(v, 2)
        self._changed()

    def _on_auto_hr(self, btn):
        if not self.loading:
            self.cur_output()["auto_headroom"] = btn.get_active()
            self._changed()

    def _on_mode(self, btn, mode):
        if self.loading:
            return
        if not btn.get_active():
            # keep one of the pair pressed
            other = self.m_param if mode == "basic" else self.m_basic
            if not other.get_active():
                self.loading = True
                btn.set_active(True)
                self.loading = False
            return
        self.cur_output()["mode"] = mode
        self._changed()
        self.reload()

    def _on_graphic(self, sc, i):
        g = round(sc.get_value() * 2) / 2
        self.glabels[i].set_text(f"{g:+.1f}" if g else "0")
        if self.loading:
            return
        self.cur_output()["graphic"][i] = g
        self._changed()

    def _on_preset(self, combo):
        name = combo.get_active_id()
        if self.loading or not name:
            return
        self.cur_output()["graphic"] = [float(x) for x in PRESETS[name]]
        self._changed()
        self.reload()
        self.loading = True
        combo.set_active_id("")
        self.loading = False

    def _on_reset(self, *_):
        o = self.cur_output()
        if o.get("mode") == "parametric":
            for b in o["bands"]:
                if b["type"] in dsp.GAIN_TYPES:
                    b["gain"] = 0.0
        else:
            o["graphic"] = [0.0] * len(dsp.GRAPHIC_FREQS)
        self._changed()
        self.reload()

    def _on_add_band(self, *_):
        o = self.cur_output()
        if len(o["bands"]) >= MAX_BANDS:
            return
        o["bands"].append({"on": True, "type": "peaking", "freq": 1000.0, "gain": 0.0, "q": 1.0})
        self.selected_band = len(o["bands"]) - 1
        self._changed()
        self.reload()

    def remove_band(self, i):
        o = self.cur_output()
        if 0 <= i < len(o["bands"]):
            o["bands"].pop(i)
            self.selected_band = None
            self._changed()
            self.reload()

    def select_band(self, i, redraw_rows=True):
        self.selected_band = i
        self.curve.queue_draw()

    def band_changed(self, i, from_curve=False):
        o = self.cur_output()
        if from_curve and i < len(self.band_rows):
            self.loading = True
            self.band_rows[i].load(o["bands"][i])
            self.loading = False
        self._changed(o)

    # -------------------------------------------------------- show / hide
    def on_popup_shown(self, combo, _p):
        self.popups_open += 1 if combo.get_property("popup-shown") else -1
        self.popups_open = max(self.popups_open, 0)

    def show_at(self, geom):
        if time.monotonic() - self.hidden_at < 0.35:
            return   # this click is the one that just closed us
        self.reload()
        self.app.engine.fast_poll = True
        self.app.engine.poke()
        self.banner.set_visible(bool(self.app.problems))
        self.mixer.start()
        self._place(geom)
        self.show()
        self.present_with_time(Gtk.get_current_event_time() or 0)
        GLib.timeout_add(60, self._grab_focus_late)

    def _grab_focus_late(self):
        w = self.get_window()
        if w:
            w.focus(Gtk.get_current_event_time() or 0)
        return False

    def _place(self, geom):
        disp = Gdk.Display.get_default()
        _w, nat = self.get_preferred_size()
        w, h = nat.width, nat.height
        if geom:
            gx, gy, gw, gh = geom
            mon = disp.get_monitor_at_point(gx + gw // 2, gy + gh // 2)
        else:
            seat = disp.get_default_seat()
            _s, px, py = seat.get_pointer().get_position()
            gx, gy, gw, gh = px, py, 1, 1
            mon = disp.get_monitor_at_point(px, py)
        wa = mon.get_workarea()
        x = gx + gw // 2 - w // 2
        x = max(wa.x + 4, min(x, wa.x + wa.width - w - 4))
        if gy + gh // 2 > wa.y + wa.height // 2:     # panel at the bottom (Zorin default)
            y = min(gy, wa.y + wa.height) - h - 2
        else:
            y = max(gy + gh, wa.y) + 2
        y = max(wa.y, min(y, wa.y + wa.height - h))
        self.move(x, y)

    def hide_panel(self):
        self.mixer.stop()
        if self.get_visible():
            self.hide()
            self.hidden_at = time.monotonic()
        self.app.engine.fast_poll = False

    def toggle(self, geom):
        if self.get_visible():
            self.hide_panel()
        else:
            self.show_at(geom)

    def _on_focus_out(self, *_):
        if self._hide_src:
            GLib.source_remove(self._hide_src)
        self._hide_src = GLib.timeout_add(180, self._maybe_hide)
        return False

    def _maybe_hide(self):
        self._hide_src = None
        if self.is_active() or self.popups_open or Gtk.grab_get_current() is not None:
            return False
        if getattr(self.app, "dialog_open", False):
            return False
        self.hide_panel()
        return False

    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.hide_panel()
            return True
        return False
