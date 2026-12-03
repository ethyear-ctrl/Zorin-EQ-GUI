"""Entry point: `zorin-eq [--daemon|--show|--quit|--check [--static]|--version]`."""
import sys


def main():
    args = sys.argv[1:]
    if "--check" in args:
        from . import checks
        if "--static" in args:   # no session needed (package installer, run as root)
            return checks.print_report(checks.check_static())
        return checks.print_report(checks.run_all())
    if "--version" in args:
        from . import __version__
        print(__version__)
        return 0
    import gi
    try:
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
    except (ValueError, ImportError) as e:
        print(f"zorin-eq: GTK 3 is not available ({e}); install gir1.2-gtk-3.0", file=sys.stderr)
        return 1
    ok, _ = Gtk.init_check(sys.argv)
    if not ok:
        print("zorin-eq: cannot open the display (no graphical session yet?)", file=sys.stderr)
        return 1
    from .app import ZorinEQApp
    return ZorinEQApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
