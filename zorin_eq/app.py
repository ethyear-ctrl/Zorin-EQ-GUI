"""Zorin EQ application: tray service + popup panel."""
import os
import signal
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __version__, checks, config, theme  # noqa: E402
from .engine import Engine  # noqa: E402
from .meter import PeakMeter  # noqa: E402

APP_ID = "io.github.ethyear_ctrl.ZorinEQ"
if os.environ.get("ZOREQ_NS"):   # isolated test instance next to a running one
    APP_ID += ".ns" + os.environ["ZOREQ_NS"]


class ZorinEQApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("daemon", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start in the tray without opening the panel", None)
        self.add_main_option("show", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Open the panel", None)
        self.add_main_option("quit", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Quit the running instance and restore the previous output", None)
        self.cfg = None
        self.engine = None
        self.panel = None
        self.tray = None
        self.problems = []
        self.dialog_open = False
        self._save_src = None
        self._recheck_src = None

    # ------------------------------------------------------------ lifecycle
    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()
        self.cfg = config.load()
        if os.environ.get("ZOREQ_NS"):
            self.cfg["route_default"] = False     # never steal the live default output in tests
        self.pal = theme.palette()
        css = Gtk.CssProvider()
        css.load_from_data(theme.gtk_css(self.pal).encode())
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.engine = Engine(self.cfg, self.save)
        self.engine.connect("status-changed", lambda *_: self.on_status())
        self.meter = PeakMeter()
        from .panel import Panel
        from .tray import Tray
        self.panel = Panel(self)
        self.tray = Tray(self, self.meter, self.pal)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_sigterm)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._on_sigterm)
        self.recheck()
        self.meter.start()
        # Readiness for systemd (Type=dbus): claimed only once the tray icon
        # exists, so GNOME autostart apps (e.g. ClockGuard) start after us.
        Gio.bus_own_name(Gio.BusType.SESSION, APP_ID + ".Tray", Gio.BusNameOwnerFlags.NONE, None, None, None)
        if os.environ.get("ZOREQ_SNAPSHOT"):
            GLib.timeout_add(2500, self._dev_snapshot)

    def _dev_snapshot(self):
        """Developer aid: ZOREQ_SNAPSHOT=/dir renders the panel and icon to PNG."""
        out = os.environ["ZOREQ_SNAPSHOT"]
        os.makedirs(out, exist_ok=True)
        from .tray import render_pixbuf
        for name, lv, pk, st, bp in (("icon-idle", [0, 0], [0, 0], "ok", False),
                                     ("icon-playing", [0.72, 0.55], [0.8, 0.66], "ok", False),
                                     ("icon-clip", [1.0, 0.9], [1.0, 0.95], "ok", False),
                                     ("icon-bypass", [0.6, 0.5], [0.6, 0.5], "ok", True),
                                     ("icon-error", [0.3, 0.3], [0.3, 0.3], "error", False)):
            render_pixbuf(96, lv, pk, st, self.pal, bp).savev(os.path.join(out, name + ".png"), "png", [], [])
        mode = os.environ.get("ZOREQ_SNAPSHOT_MODE")
        if mode and self.cfg["outputs"]:
            self.cfg["outputs"][self.cfg.get("selected", 0)]["mode"] = mode
        self.panel.show_at(self.tray.geometry())

        def grab():
            w = self.panel.get_window()
            a = self.panel.get_allocation()
            pb = Gdk.pixbuf_get_from_window(w, 0, 0, a.width, a.height)
            pb.savev(os.path.join(out, f"panel-{mode or 'current'}.png"), "png", [], [])
            with open(os.path.join(out, "geom.txt"), "w") as f:
                f.write(f"tray={self.tray.geometry()} embedded={bool(self.tray.status_icon and self.tray.status_icon.is_embedded())} indicator={self.tray.indicator is not None} panel_pos={self.panel.get_position()} size={self.panel.get_size()}\n")
            return False
        GLib.timeout_add(900, grab)
        return False

    def recheck(self):
        """Run dependency + PipeWire checks; start the engine once they pass."""
        if self._recheck_src:
            GLib.source_remove(self._recheck_src)
            self._recheck_src = None
        results = checks.run_all()
        self.problems = checks.fatal_problems(results)
        if self.problems:
            if self.engine.running:
                self.engine.stop(restore_default=False)
            # PipeWire/WirePlumber may simply not be up yet at login: retry
            self._recheck_src = GLib.timeout_add_seconds(5, self._recheck_timer)
        elif not self.engine.running:
            self.engine.start()
        self.on_status()

    def _recheck_timer(self):
        self._recheck_src = None
        self.recheck()
        return False

    def do_command_line(self, cmdline):
        opts = cmdline.get_options_dict().end().unpack()
        if opts.get("quit"):
            self.quit_app()
            return 0
        if opts.get("show") or not opts.get("daemon"):
            if cmdline.get_is_remote() or opts.get("show"):
                GLib.idle_add(lambda: self.panel.show_at(self.tray.geometry()) and False)
        return 0

    def _on_sigterm(self):
        self.quit_app()
        return False

    def quit_app(self):
        try:
            self.meter.stop()
            self.engine.refresh()
            self.engine.shutdown()
            self._flush_save()
        finally:
            self.release()
            self.quit()

    # -------------------------------------------------------------- state
    def save(self):
        if self._save_src:
            GLib.source_remove(self._save_src)
        self._save_src = GLib.timeout_add(700, self._flush_save)

    def _flush_save(self):
        if self._save_src:
            GLib.source_remove(self._save_src)
        self._save_src = None
        try:
            config.save(self.cfg)
        except OSError as e:
            print(f"zorin-eq: cannot save settings: {e}", file=sys.stderr)
        return False

    def on_status(self):
        if self.problems:
            level, text = "error", "Processing unavailable: " + "; ".join(p.name for p in self.problems)
        else:
            level, text = self.engine.overall()
        bypass = not self.cfg.get("eq_enabled", True)
        tip = f"Zorin EQ — {text}" + (" (EQ bypassed)" if bypass else "")
        state = level if level in ("error", "warn") else "ok"
        if self.tray:
            self.tray.set_state(state, bypass, tip)
        if self.panel and self.panel.get_visible():
            self.panel.refresh_status()

    def toggle_panel(self, geom):
        self.panel.toggle(geom)

    def restart_engine(self):
        self.recheck()
        if not self.problems:
            self.engine.restart()
        self.on_status()

    # --------------------------------------------------------------- menu
    def build_menu(self):
        m = Gtk.Menu()
        it = Gtk.MenuItem(label="Open Zorin EQ")
        it.connect("activate", lambda *_: self.panel.show_at(self.tray.geometry()))
        m.append(it)
        eq = Gtk.CheckMenuItem(label="Equalizer on")
        eq.set_active(self.cfg.get("eq_enabled", True))
        eq.connect("toggled", self._menu_eq)
        m.append(eq)
        it = Gtk.MenuItem(label="Use Zorin EQ as the output")
        it.connect("activate", lambda *_: self.engine.use_as_default())
        m.append(it)
        m.append(Gtk.SeparatorMenuItem())
        it = Gtk.MenuItem(label="Restart audio engine")
        it.connect("activate", lambda *_: self.restart_engine())
        m.append(it)
        it = Gtk.MenuItem(label="Diagnostics…")
        it.connect("activate", lambda *_: self.show_diagnostics(None))
        m.append(it)
        m.append(Gtk.SeparatorMenuItem())
        it = Gtk.MenuItem(label="Quit (restore normal output)")
        it.connect("activate", lambda *_: self.quit_app())
        m.append(it)
        m.show_all()
        return m

    def _menu_eq(self, item):
        self.cfg["eq_enabled"] = item.get_active()
        self.engine.queue_params()
        self.save()
        self.on_status()

    def show_diagnostics(self, parent):
        results = checks.run_all()
        lines = []
        for r in results:
            mark = "OK  " if r.ok else ("FAIL" if r.fatal else "WARN")
            lines.append(f"[{mark}] {r.name}: {r.detail}")
            if not r.ok and r.fix:
                lines.append(f"       fix: {r.fix}")
        eng = self.engine
        lines.append("")
        lines.append(f"Engine: {eng.overall()[1]}")
        for i, o in enumerate(self.cfg["outputs"]):
            st = eng.out_status.get(o["id"], ("idle", "not started"))[1]
            lines.append(f"  {'Primary' if i == 0 else 'Secondary'} → {o.get('name') or o.get('target')}: {st}")
        lines.append(f"Version {__version__}")
        bad = checks.fatal_problems(results)
        dlg = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.INFO if not bad
                                else Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                                text="Processing will work." if not bad else "Audio processing will not work")
        dlg.format_secondary_markup(f"<tt>{GLib.markup_escape_text(chr(10).join(lines))}</tt>")
        dlg.set_keep_above(True)
        self.dialog_open = True

        def done(d, *_):
            d.destroy()
            self.dialog_open = False
        dlg.connect("response", done)
        dlg.show()
        if bad != self.problems:
            self.recheck()
