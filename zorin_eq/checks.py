"""Dependency and PipeWire health checks.

Used by `zorin-eq --check`, by the package postinst, and by the tray at
start-up so the panel can say exactly why processing will not work.
"""
import glob
import json
import shutil
import subprocess

REQUIRED_BINARIES = {
    "pipewire": "pipewire",       # runs the filter-chain / combine-stream graphs
    "pw-cli": "pipewire-bin",     # live parameter changes
    "pw-dump": "pipewire-bin",    # device / node discovery
    "pw-record": "pipewire-bin",  # tray level meter
    "wpctl": "wireplumber",       # default-output switching
}
REQUIRED_MODULES = {
    "libpipewire-module-filter-chain.so": "libpipewire-0.3-modules",
    "libpipewire-module-combine-stream.so": "libpipewire-0.3-modules",
    "libpipewire-module-adapter.so": "libpipewire-0.3-modules",
}
MODULE_DIRS = ["/usr/lib/*/pipewire-0.3", "/usr/lib/pipewire-0.3", "/usr/lib64/pipewire-0.3",
               "/usr/local/lib/*/pipewire-0.3"]
AUDIOCONVERT_GLOBS = ["/usr/lib/*/spa-0.2/audioconvert/libspa-audioconvert.so",
                      "/usr/lib/spa-0.2/audioconvert/libspa-audioconvert.so",
                      "/usr/lib64/spa-0.2/audioconvert/libspa-audioconvert.so"]


class Result:
    def __init__(self, name, ok, detail="", fatal=True, fix=""):
        self.name, self.ok, self.detail, self.fatal, self.fix = name, ok, detail, fatal, fix

    def __repr__(self):
        return f"<{self.name} ok={self.ok}>"


def _find_module(name):
    for d in MODULE_DIRS:
        hits = glob.glob(f"{d}/{name}")
        if hits:
            return hits[0]
    return None


def _run(cmd, timeout=4):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)


def _pipewire_version():
    rc, out, _ = _run(["pipewire", "--version"])
    for line in out.splitlines():
        if "libpipewire" in line and "Linked" in line:
            return line.split()[-1]
    for line in out.splitlines():
        if "libpipewire" in line:
            return line.split()[-1]
    return None


def check_static():
    """Checks that need no running session (also used by the .deb postinst)."""
    res = []
    for b, pkg in REQUIRED_BINARIES.items():
        path = shutil.which(b)
        res.append(Result(f"command: {b}", bool(path), path or "not found",
                          fix=f"sudo apt install {pkg}"))
    for m, pkg in REQUIRED_MODULES.items():
        path = _find_module(m)
        res.append(Result(f"module: {m.replace('libpipewire-module-', '').replace('.so', '')}",
                          bool(path), path or "not found", fix=f"sudo apt install {pkg}"))
    ac = next((h for g in AUDIOCONVERT_GLOBS for h in glob.glob(g)), None)
    res.append(Result("spa plugin: audioconvert", bool(ac), ac or "not found",
                      fix="sudo apt install libspa-0.2-modules"))
    if shutil.which("pipewire"):
        v = _pipewire_version()
        ok = False
        if v:
            try:
                ok = tuple(int(x) for x in v.split(".")[:3]) >= (0, 3, 60)
            except ValueError:
                ok = True
        res.append(Result("PipeWire version >= 0.3.60", ok, v or "unknown",
                          fix="upgrade PipeWire (bq_raw + delay nodes are needed)"))
    try:
        import numpy  # noqa: F401
        res.append(Result("python: numpy (spectrograms)", True, "ok", fatal=False))
    except ImportError:
        res.append(Result("python: numpy (spectrograms)", False, "missing - meters work, spectrograms off",
                          fatal=False, fix="sudo apt install python3-numpy"))
    for mod, pkg in (("gi", "python3-gi"), ("cairo", "python3-gi-cairo")):
        try:
            __import__(mod)
            res.append(Result(f"python: {mod}", True, "ok"))
        except ImportError:
            res.append(Result(f"python: {mod}", False, "missing", fix=f"sudo apt install {pkg}"))
    return res


def check_session():
    """Checks against the running PipeWire / session manager."""
    res = []
    rc, out, err = _run(["pw-dump"], timeout=5)
    if rc != 0:
        res.append(Result("PipeWire daemon running", False, (err or "pw-dump failed").strip()[:200],
                          fix="systemctl --user restart pipewire pipewire-pulse wireplumber"))
        return res
    res.append(Result("PipeWire daemon running", True, "connected"))
    try:
        from .engine import parse_dump
        objs = parse_dump(out)
    except (ValueError, ImportError):
        objs = []
    clients = [o.get("info", {}).get("props", {}) for o in objs if o.get("type", "").endswith(":Client")]
    names = {c.get("application.name", "") for c in clients}
    sm = "WirePlumber" in names or "pipewire-media-session" in names
    res.append(Result("session manager (WirePlumber)", sm, "running" if sm else "not running",
                      fix="systemctl --user restart wireplumber"))
    sinks = [o for o in objs if o.get("type", "").endswith(":Node")
             and o.get("info", {}).get("props", {}).get("media.class") == "Audio/Sink"
             and not o["info"]["props"].get("node.name", "").startswith("zoreq_")]
    res.append(Result("hardware outputs found", bool(sinks), f"{len(sinks)} output(s)",
                      fix="check Settings > Sound; only a Dummy Output means the driver failed"))
    pulse = any(c.get("config.name") == "pipewire-pulse.conf" for c in clients) or \
        bool(shutil.which("pactl") and _run(["pactl", "info"])[0] == 0)
    res.append(Result("pipewire-pulse (desktop volume)", pulse, "running" if pulse else "not detected",
                      fatal=False, fix="sudo apt install pipewire-pulse"))
    return res


def run_all():
    res = check_static()
    if all(r.ok for r in res if r.fatal and r.name.startswith(("command: pw-dump", "command: pipewire"))):
        res += check_session()
    return res


def fatal_problems(results):
    return [r for r in results if not r.ok and r.fatal]


def print_report(results):
    width = max(len(r.name) for r in results) + 2
    for r in results:
        mark = "OK  " if r.ok else ("FAIL" if r.fatal else "WARN")
        print(f"[{mark}] {r.name.ljust(width)} {r.detail}")
        if not r.ok and r.fix:
            print(f"       fix: {r.fix}")
    bad = fatal_problems(results)
    print()
    print("Processing will work." if not bad else
          f"{len(bad)} problem(s): audio processing will NOT work until fixed.")
    return 0 if not bad else 1
