#!/usr/bin/env python3
"""End-to-end check of the generated PipeWire graph (needs a running PipeWire).

Plays test tones through a real Zorin EQ filter-chain into a null sink and
measures the result, so the bq_raw coefficient convention, the live
parameter path (pw-cli) and the delay line are all verified against the maths.
Run:  python3 tests/measure_dsp.py
"""
import array
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gi  # noqa: E402

gi.require_version("GLib", "2.0")
from zorin_eq import dsp  # noqa: E402
from zorin_eq.config import new_output  # noqa: E402
from zorin_eq.engine import _HEADER, Engine  # noqa: E402

TMP = tempfile.mkdtemp(prefix="zoreq-test-")
NULL = "eqtest_null"
RATE = 48000


def tone(path, freq, secs=0.6, amp=0.25, start_silence=0.0):
    n0 = int(start_silence * RATE)
    n = int(secs * RATE)
    data = array.array("h", [0] * (2 * n0))
    for i in range(n):
        v = int(32767 * amp * math.sin(2 * math.pi * freq * i / RATE))
        data.extend((v, v))
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(data.tobytes())


def node_id(name):
    for o in json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True).stdout):
        if o.get("type", "").endswith(":Node") and o["info"]["props"].get("node.name") == name:
            return o["id"]
    return None


def measure(sink, wav, settle=0.25):
    raw = os.path.join(TMP, "rec.raw")
    rec = subprocess.Popen(["pw-record", "--target", NULL, "-P", "{ stream.capture.sink = true }",
                            "--rate", str(RATE), "--channels", "2", "--format", "f32", raw])
    time.sleep(0.5)
    t0 = time.monotonic()
    subprocess.run(["pw-play", "--target", sink, wav], timeout=10)
    time.sleep(0.3)
    rec.terminate()
    rec.wait(timeout=5)
    subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0"], capture_output=True)
    a = array.array("f")
    with open(raw, "rb") as f:
        b = f.read()
    a.frombytes(b[:len(b) // 4 * 4])
    left = a[0::2]
    on = [i for i, x in enumerate(left) if abs(x) > 1e-4]
    if not on:
        return 0.0, None
    mid = (on[0] + on[-1]) // 2           # centre of the tone: no start/stop clicks
    seg = left[mid - int(0.1 * RATE): mid + int(0.1 * RATE)]
    best = math.sqrt(sum(x * x for x in seg) / max(len(seg), 1))
    onset = on[0] / RATE
    return best, onset


def main():
    subprocess.run(["pw-cli", "create-node", "adapter",
                    "{ factory.name = support.null-audio-sink node.name = %s media.class = Audio/Sink "
                    "audio.position = [ FL FR ] audio.rate = %d object.linger = true "
                    "monitor.channel-volumes = false }" % (NULL, RATE)], capture_output=True, timeout=5)
    procs = []
    time.sleep(1)
    o = new_output(NULL, "test null")
    o["auto_headroom"] = False
    eng = Engine.__new__(Engine)
    eng.cfg = {"eq_enabled": True, "outputs": [o]}
    conf = os.path.join(TMP, "chain.conf")
    with open(conf, "w") as f:
        f.write(Engine._out_conf(eng, o))
    procs.append(subprocess.Popen(["pipewire", "-c", conf]))
    time.sleep(1.5)
    sink = "zoreq_out_" + o["id"]
    nid = node_id(sink)
    assert nid, "chain sink did not appear"

    def push():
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
        print(f"{'PASS' if ok else 'FAIL'}  {label}: {got:+.2f} (expected {want:+.2f} ±{tol})")

    w1k = os.path.join(TMP, "1k.wav")
    w100 = os.path.join(TMP, "100.wav")
    tone(w1k, 1000)
    tone(w100, 100)

    ref, on_ref = measure(sink, w1k)
    print(f"reference RMS {ref:.4f}")
    ref100, _ = measure(sink, w100)

    o["mode"] = "parametric"
    o["bands"] = [{"on": True, "type": "peaking", "freq": 1000.0, "gain": 6.0, "q": 1.0}]
    push()
    r, _ = measure(sink, w1k)
    check("peaking +6 dB @1 kHz", 20 * math.log10(r / ref), 6.0, 0.5)

    o["bands"] = [{"on": True, "type": "highpass", "freq": 1000.0, "gain": 0.0, "q": 0.707}]
    push()
    r, _ = measure(sink, w100)
    want = dsp.magnitude_db([dsp.coeffs("highpass", 1000, 0, 0.707)], 100)
    check("high-pass 1 kHz, tone @100 Hz", 20 * math.log10(max(r, 1e-6) / ref100), want, 1.5)

    o["mode"] = "basic"
    o["graphic"] = [0, 0, 0, 0, 0, -6, 0, 0, 0, 0]
    push()
    r, _ = measure(sink, w1k)
    check("basic EQ 1 kHz slider -6 dB", 20 * math.log10(r / ref), -6.0, 0.6)

    o["graphic"] = [0.0] * 10
    o["preamp_db"] = -10.0
    push()
    r, _ = measure(sink, w1k)
    check("preamp -10 dB", 20 * math.log10(r / ref), -10.0, 0.3)

    # Delay + multi-output: one tone into a combine sink feeding two chains
    # (0 ms and 500 ms). The gap between the two bursts is the delay.
    for p in procs:
        p.terminate()
    time.sleep(0.5)
    o1, o2 = new_output(NULL, "a"), new_output(NULL, "b")
    o2["delay_ms"] = 500.0
    eng.cfg["outputs"] = [o1, o2]
    procs.clear()
    for oo in (o1, o2):
        path = os.path.join(TMP, oo["id"] + ".conf")
        with open(path, "w") as f:
            f.write(Engine._out_conf(eng, oo))
        procs.append(subprocess.Popen(["pipewire", "-c", path]))
    main_conf = os.path.join(TMP, "main.conf")
    with open(main_conf, "w") as f:
        f.write(Engine._main_conf(eng).replace("zoreq_combined", "zoreqtest_combined"))
    procs.append(subprocess.Popen(["pipewire", "-c", main_conf]))
    time.sleep(2)
    burst = os.path.join(TMP, "burst.wav")
    tone(burst, 1000, secs=0.03)
    # pin the graph quantum so the test streams joining can't change it mid-burst
    subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "512"], capture_output=True)
    raw = os.path.join(TMP, "rec2.raw")
    rec = subprocess.Popen(["pw-record", "--target", NULL, "-P", "{ stream.capture.sink = true }",
                            "--rate", str(RATE), "--channels", "2", "--format", "f32", raw])
    time.sleep(0.5)
    subprocess.run(["pw-play", "--target", "zoreqtest_combined", burst], timeout=10)
    time.sleep(1.0)
    rec.terminate()
    rec.wait(timeout=5)
    subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0"], capture_output=True)
    a = array.array("f")
    with open(raw, "rb") as f:
        b = f.read()
    a.frombytes(b[:len(b) // 4 * 4])
    left = a[0::2]
    starts, prev = [], -RATE
    for i, x in enumerate(left):
        if abs(x) > 0.02:
            if i - prev > int(0.02 * RATE):
                starts.append(i)
            prev = i
    gap = (starts[1] - starts[0]) / RATE * 1000 if len(starts) >= 2 else -1
    check("two outputs, 2nd delayed 500 ms (burst gap, ms)", gap, 500.0, 5.0)

    for p in procs:
        p.terminate()
    subprocess.run(["pw-cli", "destroy", str(node_id(NULL))], capture_output=True)
    print("\nALL PASSED" if not fails else f"\n{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
