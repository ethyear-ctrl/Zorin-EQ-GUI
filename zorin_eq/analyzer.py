"""Per-channel level + spectrum analysis for the mixer section.

One passive pw-record tap per source ("M" = the Zorin EQ sink monitor, i.e.
the input; a device = its hardware sink monitor, i.e. what the device plays
after EQ, delay and faders). The taps use the internal stream class, so they
are invisible to GNOME and don't trigger the "microphone in use" indicator.
Taps run only while the panel is open.
"""
import array
import math
import os
import subprocess

from gi.repository import GLib

try:
    import numpy as np
except ImportError:      # meters still work; spectrograms need numpy
    np = None

RATE = 32000
FFT_N = 1024
SPEC_LO, SPEC_HI = 30.0, 15000.0


class Tap:
    def __init__(self, key, target, positions, capture_sink=True):
        self.key, self.target, self.positions = key, target, list(positions)
        self.nch = len(self.positions)
        self.proc = None
        self.watch = None
        self.buf = b""
        self.peak = [0.0] * self.nch
        self.hist = [[] for _ in range(self.nch)] if np is None else np.zeros((FFT_N, self.nch), dtype=np.float32)
        self.capture_sink = capture_sink

    def start(self):
        props = ("{ stream.capture.sink = %s node.passive = true node.dont-reconnect = true "
                 "media.class = \"Stream/Input/Audio/Internal\" application.name = \"Zorin EQ analyzer\" "
                 "node.name = zoreq_analyzer }" % ("true" if self.capture_sink else "false"))
        try:
            self.proc = subprocess.Popen(
                ["pw-record", "--target", self.target, "--rate", str(RATE), "--channels", str(self.nch),
                 "--channel-map", ",".join(self.positions), "--format", "f32", "--latency", "256",
                 "-P", props, "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError:
            self.proc = None
            return
        os.set_blocking(self.proc.stdout.fileno(), False)
        self.watch = GLib.io_add_watch(self.proc.stdout.fileno(), GLib.PRIORITY_DEFAULT,
                                       GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                                       self._on_data)

    def stop(self):
        if self.watch:
            GLib.source_remove(self.watch)
            self.watch = None
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self.proc = None

    def _on_data(self, fd, cond):
        if cond & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            self.watch = None
            self.proc = None
            return False
        try:
            data = os.read(fd, 262144)
        except BlockingIOError:
            return True
        except OSError:
            data = b""
        if not data:
            self.watch = None
            self.proc = None
            return False
        data = self.buf + data
        frame = 4 * self.nch
        usable = len(data) - len(data) % frame
        self.buf = data[usable:]
        if not usable:
            return True
        if np is not None:
            a = np.frombuffer(data[:usable], dtype=np.float32).reshape(-1, self.nch)
            pk = np.abs(a).max(axis=0)
            for i in range(self.nch):
                if pk[i] > self.peak[i]:
                    self.peak[i] = float(pk[i])
            n = min(len(a), FFT_N)
            self.hist = np.roll(self.hist, -n, axis=0)
            self.hist[-n:] = a[-n:]
        else:
            a = array.array("f")
            a.frombytes(data[:usable])
            for i in range(self.nch):
                ch = a[i::self.nch]
                pk = max(max(ch), -min(ch))
                if pk > self.peak[i]:
                    self.peak[i] = pk
        return True

    def read_peaks(self):
        out, self.peak = self.peak, [0.0] * self.nch
        return out


class Analyzer:
    """Taps keyed by source; spectra on demand."""

    def __init__(self):
        self.taps = {}
        self._win = np.hanning(FFT_N).astype(np.float32) if np is not None else None
        self._norm = float(self._win.sum()) / 2 if np is not None else 1.0
        self._bin_cache = {}

    @property
    def has_spectrum(self):
        return np is not None

    def set_sources(self, sources):
        """sources: key -> (target node.name, positions). Starts/stops taps to match."""
        for key in list(self.taps):
            t = self.taps[key]
            want = sources.get(key)
            if not want or want[0] != t.target or list(want[1]) != t.positions or not t.proc:
                t.stop()
                del self.taps[key]
        for key, (target, positions) in sources.items():
            if key not in self.taps and target:
                t = Tap(key, target, positions)
                t.start()
                self.taps[key] = t

    def stop(self):
        for t in self.taps.values():
            t.stop()
        self.taps.clear()

    def peaks(self):
        """key -> {position: linear peak since last call}"""
        return {k: dict(zip(t.positions, t.read_peaks())) for k, t in self.taps.items()}

    def _bins(self, n_px):
        b = self._bin_cache.get(n_px)
        if b is None:
            edges = [SPEC_LO * (SPEC_HI / SPEC_LO) ** (i / n_px) for i in range(n_px + 1)]
            idx = [min(int(f * FFT_N / RATE), FFT_N // 2) for f in edges]
            b = [(idx[i], max(idx[i + 1], idx[i] + 1)) for i in range(n_px)]
            self._bin_cache[n_px] = b
        return b

    def spectrum(self, key, pos, n_px):
        """n_px log-spaced magnitudes (0..1, from -90..-10 dBFS), low -> high frequency."""
        t = self.taps.get(key)
        if np is None or t is None or pos not in t.positions or n_px < 1:
            return None
        x = t.hist[:, t.positions.index(pos)] * self._win
        mag = np.abs(np.fft.rfft(x)) / self._norm
        db = 20 * np.log10(mag + 1e-9)
        out = np.empty(n_px, dtype=np.float32)
        for i, (a, b) in enumerate(self._bins(n_px)):
            out[i] = db[a:b].max()
        return np.clip((out + 90.0) / 80.0, 0.0, 1.0)


def lin_to_db(v):
    return 20 * math.log10(v) if v > 1e-6 else -120.0
