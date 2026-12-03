"""Peak meter for the tray icon.

Taps the default output's monitor with pw-record. The tap is passive, so it
never keeps a device awake (no extra power drain when nothing plays) and adds
nothing to the audio path. It uses the application id GNOME's own volume
control uses for its level bars, so the shell doesn't show the
"microphone in use" indicator for a speaker-monitor tap.
"""
import array
import math
import os
import subprocess

from gi.repository import GLib

RATE = 24000          # plenty for a 2-bar meter; halves the work vs 48 kHz
CHUNK = 2 * 4 * 512   # stereo f32, ~21 ms per read


class PeakMeter:
    def __init__(self):
        self.proc = None
        self.peak = [0.0, 0.0]       # linear peak since the last read_levels()
        self._buf = b""
        self._watch = None
        self._retry = None

    def start(self):
        if self.proc:
            return
        props = ("{ stream.capture.sink = true node.passive = true node.dont-reconnect = false "
                 "media.role = Production application.id = org.gnome.VolumeControl "
                 "application.name = \"Zorin EQ level meter\" node.name = zoreq_meter "
                 "node.description = \"Zorin EQ level meter\" }")
        try:
            self.proc = subprocess.Popen(
                ["pw-record", "--rate", str(RATE), "--channels", "2", "--format", "f32",
                 "--latency", "512", "-P", props, "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError:
            self.proc = None
            return
        os.set_blocking(self.proc.stdout.fileno(), False)
        self._watch = GLib.io_add_watch(self.proc.stdout.fileno(), GLib.PRIORITY_DEFAULT,
                                        GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                                        self._on_data)

    def stop(self):
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = None
        if self._retry:
            GLib.source_remove(self._retry)
            self._retry = None
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self.proc = None

    def _on_data(self, fd, cond):
        if cond & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            self._died()
            return False
        try:
            data = os.read(fd, 65536)
        except BlockingIOError:
            return True
        except OSError:
            data = b""
        if not data:
            self._died()
            return False
        data = self._buf + data
        usable = len(data) - (len(data) % 8)
        self._buf = data[usable:]
        if usable:
            a = array.array("f")
            a.frombytes(data[:usable])
            l, r = a[0::2], a[1::2]
            pl = max(max(l), -min(l))
            pr = max(max(r), -min(r))
            if pl > self.peak[0]:
                self.peak[0] = pl
            if pr > self.peak[1]:
                self.peak[1] = pr
        return True

    def _died(self):
        self._watch = None
        self.proc = None
        if not self._retry:  # PipeWire restarted, or the pw-record binary went away
            self._retry = GLib.timeout_add_seconds(3, self._restart)

    def _restart(self):
        self._retry = None
        self.start()
        return False

    def read_levels(self):
        """Peak (0..1, mapped from -60..0 dBFS) per channel since last call; resets."""
        out = []
        for i in (0, 1):
            p = self.peak[i]
            self.peak[i] = 0.0
            db = 20 * math.log10(p) if p > 1e-6 else -120.0
            out.append(min(max((db + 60.0) / 60.0, 0.0), 1.0))
        return out

    @property
    def alive(self):
        return self.proc is not None
