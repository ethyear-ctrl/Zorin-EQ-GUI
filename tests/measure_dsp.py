#!/usr/bin/env python3
"""End-to-end check of the generated PipeWire graph (needs a running PipeWire).

Builds an isolated copy of the real topology (its own "Zorin EQ" sink + hidden
device stages, namespaced so a running Zorin EQ is not touched), plays test
tones into it and measures what reaches a null sink. This verifies the
bq_raw coefficient convention, the live pw-cli parameter path, per-channel
faders and the delay line against the maths.
Run:  python3 tests/measure_dsp.py
"""
import array
import math
import os
import subprocess
import sys
import tempfile
import time
import wave

os.environ["ZOREQ_NS"] = "dsptest"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import gi  # noqa: E402

gi.require_version("GLib", "2.0")
from zorin_eq import dsp  # noqa: E402
from zorin_eq.config import new_output  # noqa: E402
from zorin_eq.engine import COMBINED, Engine, cap_name, parse_dump  # noqa: E402

TMP = tempfile.mkdtemp(prefix="zoreq-test-")
NULL = "eqtest_null"
RATE = 48000
POS = ["FL", "FR"]


def tone(path, freq, secs=0.6, amp=0.25):
    data = array.array("h")
    for i in range(int(secs * RATE)):
        v = int(32767 * amp * math.sin(2 * math.pi * freq * i / RATE))
        data.extend((v, v))
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(data.tobytes())


def node_id(name):
    for o in parse_dump(subprocess.run(["pw-dump"], capture_output=True, text=True).stdout):
        if o.get("type", "").endswith(":Node") and o["info"]["props"].get("node.name") == name:
            return o["id"]
    return None


def record(wav, secs_after=0.3):
    raw = os.path.join(TMP, "rec.raw")
    rec = subprocess.Popen(["pw-record", "--target", NULL, "-P", "{ stream.capture.sink = true }",
                            "--rate", str(RATE), "--channels", "2", "--format", "f32", raw])
    time.sleep(0.5)
    subprocess.run(["pw-play", "--target", COMBINED, wav], timeout=10)
    time.sleep(secs_after)
    rec.terminate()
    rec.wait(timeout=5)
    a = array.array("f")
    with open(raw, "rb") as f:
        b = f.read()
    a.frombytes(b[:len(b) // 8 * 8])
    return a[0::2], a[1::2]


def steady_rms(ch):
    on = [i for i, x in enumerate(ch) if abs(x) > 1e-4]
    if not on:
        return 0.0
    mid = (on[0] + on[-1]) // 2           # centre of the tone: no start/stop clicks
    seg = ch[mid - int(0.1 * RATE): mid + int(0.1 * RATE)]
    return math.sqrt(sum(x * x for x in seg) / max(len(seg), 1))


def main():
    subprocess.run(["pw-cli", "create-node", "adapter",
                    "{ factory.name = support.null-audio-sink node.name = %s media.class = Audio/Sink "
                    "audio.position = [ FL FR ] audio.rate = %d object.linger = true "
                    "monitor.channel-volumes = false }" % (NULL, RATE)], capture_output=True, timeout=5)
    procs = []
    eng = Engine.__new__(Engine)
    eng.cfg = {"eq_enabled": True, "outputs": []}

    def run_conf(name, text):
        path = os.path.join(TMP, name + ".conf")
        with open(path, "w") as f:
            f.write(text)
        procs.append(subprocess.Popen(["pipewire", "-c", path]))

    def stage(o):
        eng.cfg["outputs"].append(o)
        run_conf(o["id"], Engine._out_conf(eng, o, POS))

    def push(o):
        nid = node_id(cap_name(o["id"]))
        items = list(Engine._controls(eng, o).items())
        for i in range(0, len(items), 16):   # same chunking as the engine
            params = " ".join(f'"{k}" {v!r}' for k, v in items[i:i + 16])
            subprocess.run(["pw-cli", "set-param", str(nid), "Props", f"{{ params = [ {params} ] }}"],
                           capture_output=True)
        time.sleep(0.2)

    fails = 0

    def check(label, got, want, tol):
        nonlocal fails
        ok = abs(got - want) <= tol
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label}: {got:+.2f} (expected {want:+.2f} ±{tol})", flush=True)

    try:
        run_conf("main", Engine._main_conf(eng, POS))
        time.sleep(0.8)
        o = new_output(NULL, "test null")
        o["auto_headroom"] = False
        stage(o)
        time.sleep(1.5)
        assert node_id(cap_name(o["id"])), "device stage did not appear"

        # the sink's volume may be restored by WirePlumber from an earlier run: start at unity
        subprocess.run(["pw-cli", "set-param", str(node_id(COMBINED)), "Props",
                        "{ channelVolumes = [ 1.0, 1.0 ] }"], capture_output=True)
        time.sleep(0.3)
        w1k, w100 = os.path.join(TMP, "1k.wav"), os.path.join(TMP, "100.wav")
        tone(w1k, 1000)
        tone(w100, 100)
        refL, refR = (steady_rms(c) for c in record(w1k))
        ref = refL
        ref100 = steady_rms(record(w100)[0])
        print(f"reference RMS {ref:.4f} (all checks are relative to this)")

        o["mode"] = "parametric"
        o["bands"] = [{"on": True, "type": "peaking", "freq": 1000.0, "gain": 6.0, "q": 1.0}]
        push(o)
        L, R = record(w1k)
        check("peaking +6 dB @1 kHz (L)", 20 * math.log10(steady_rms(L) / ref), 6.0, 0.5)
        check("peaking +6 dB @1 kHz (R, same control)", 20 * math.log10(steady_rms(R) / refR), 6.0, 0.5)

        o["bands"] = [{"on": True, "type": "highpass", "freq": 1000.0, "gain": 0.0, "q": 0.707}]
        push(o)
        want = dsp.magnitude_db([dsp.coeffs("highpass", 1000, 0, 0.707)], 100)
        check("high-pass 1 kHz, tone @100 Hz", 20 * math.log10(max(steady_rms(record(w100)[0]), 1e-6) / ref100),
              want, 1.5)

        o["mode"] = "basic"
        o["graphic"] = [0, 0, 0, 0, 0, -6, 0, 0, 0, 0]
        push(o)
        check("basic EQ 1 kHz slider -6 dB", 20 * math.log10(steady_rms(record(w1k)[0]) / ref), -6.0, 0.6)

        o["graphic"] = [0.0] * 10
        o["preamp_db"] = -10.0
        push(o)
        check("preamp -10 dB", 20 * math.log10(steady_rms(record(w1k)[0]) / ref), -10.0, 0.3)
        o["preamp_db"] = 0.0
        push(o)

        # channel faders: device FR -3 dB, master FL -6 dB
        pid = node_id(cap_name(o["id"]))      # device faders act on the stage's capture stream
        assert pid is not None, "device stage node not found"
        subprocess.run(["pw-cli", "set-param", str(pid), "Props",
                        "{ channelVolumes = [ 1.0, %r ] }" % 10 ** (-3 / 20)], capture_output=True)
        subprocess.run(["pw-cli", "set-param", str(node_id(COMBINED)), "Props",
                        "{ channelVolumes = [ %r, 1.0 ] }" % 10 ** (-6 / 20)], capture_output=True)
        time.sleep(0.3)
        L, R = record(w1k)
        check("master FL fader -6 dB", 20 * math.log10(steady_rms(L) / ref), -6.0, 0.3)
        check("device FR fader -3 dB", 20 * math.log10(steady_rms(R) / refR), -3.0, 0.3)
        subprocess.run(["pw-cli", "set-param", str(node_id(COMBINED)), "Props",
                        "{ channelVolumes = [ 1.0, 1.0 ] }"], capture_output=True)

        # Two devices, the second delayed 500 ms: the gap between the bursts is the delay.
        o["mute"] = True
        push(o)
        a, b = new_output(NULL, "a"), new_output(NULL, "b")
        b["delay_ms"] = 500.0
        stage(a)
        stage(b)
        time.sleep(2)
        burst = os.path.join(TMP, "burst.wav")
        tone(burst, 1000, secs=0.03)
        # pin the graph quantum so the test streams joining can't change it mid-burst
        subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "512"], capture_output=True)
        try:
            left = record(burst, secs_after=1.0)[0]
        finally:
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0"], capture_output=True)
        starts, prev = [], -RATE
        for i, x in enumerate(left):
            if abs(x) > 0.02:
                if i - prev > int(0.02 * RATE):
                    starts.append(i)
                prev = i
        gap = (starts[1] - starts[0]) / RATE * 1000 if len(starts) >= 2 else -1
        check("two devices, 2nd delayed 500 ms (burst gap, ms)", gap, 500.0, 5.0)
    finally:
        for p in procs:
            p.terminate()
        subprocess.run(["pw-cli", "destroy", str(node_id(NULL))], capture_output=True)
    print("\nALL PASSED" if not fails else f"\n{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
