"""Audio engine: drives PipeWire's own DSP from the command line.

Backend = PipeWire's filter-chain and combine-stream modules, each run as a
`pipewire -c <generated.conf>` process, with live control through `pw-cli`:

    apps --> [Zorin EQ]  (combine-stream sink, the default output)
                 |---> [zoreq_out_<id>] filter-chain: preamp > 10 x bq_raw > delay --> primary device
                 '---> [zoreq_out_<id>] filter-chain: preamp > 10 x bq_raw > delay --> secondary device(s)

Every EQ band is a bq_raw biquad whose coefficients come from dsp.py, so
type, frequency, gain, Q, preamp and delay all change live. Only switching an
output's device restarts that output's process. The "Zorin EQ" sink the apps
play to is never restarted for an edit.
"""
import ctypes
import json
import os
import signal
import subprocess
import time

from gi.repository import GLib, GObject

from . import dsp
from .config import MAX_BANDS, MAX_DELAY_MS

RUNTIME_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/zorin-eq-{os.getuid()}", "zorin-eq")
COMBINED = "zoreq_combined"
OUT_PREFIX = "zoreq_out_"

_HEADER = """context.properties = {
    log.level = 2
    application.name = "Zorin EQ"
}
context.spa-libs = {
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}
context.modules = [
    { name = libpipewire-module-rt args = { } flags = [ ifexists nofail ] }
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-adapter }
"""


def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _die_with_parent():
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except OSError:
        pass


def _reap(pid, _status):
    GLib.spawn_close_pid(pid)


class Snapshot:
    """One parsed pw-dump."""

    def __init__(self, objs):
        self.nodes = {}       # node.name -> (id, props, info)
        self.links = []
        self.default_sink = None
        for o in objs:
            t = o.get("type", "")
            info = o.get("info") or {}
            if t.endswith(":Node"):
                props = info.get("props", {})
                name = props.get("node.name")
                if name:
                    self.nodes[name] = (o["id"], props, info)
            elif t.endswith(":Link"):
                self.links.append(info)
            elif t.endswith(":Metadata") and o.get("props", {}).get("metadata.name") == "default":
                for m in o.get("metadata", []):
                    if m.get("key") == "default.audio.sink":
                        v = m.get("value")
                        if isinstance(v, dict):
                            self.default_sink = v.get("name")
                        elif isinstance(v, str):
                            try:
                                self.default_sink = json.loads(v).get("name")
                            except ValueError:
                                pass

    def hardware_sinks(self):
        out = []
        for name, (nid, props, _info) in self.nodes.items():
            if props.get("media.class") == "Audio/Sink" and not name.startswith("zoreq_"):
                out.append({"name": name, "id": nid,
                            "desc": props.get("node.description") or props.get("node.nick") or name})
        out.sort(key=lambda d: d["desc"].lower())
        return out

    def node_id(self, name):
        n = self.nodes.get(name)
        return n[0] if n else None

    def is_linked_out(self, name):
        nid = self.node_id(name)
        return nid is not None and any(l.get("output-node-id") == nid and l.get("state") in ("active", "paused", "allocating", "negotiating", "init")
                                       for l in self.links)

    def state(self, name):
        n = self.nodes.get(name)
        return n[2].get("state") if n else None


class Proc:
    def __init__(self, key):
        self.key = key
        self.popen = None
        self.conf_sig = None
        self.failures = []
        self.stopping = False
        self.log = os.path.join(RUNTIME_DIR, f"{key}.log")

    @property
    def alive(self):
        return self.popen is not None


class Engine(GObject.Object):
    __gsignals__ = {
        "status-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, cfg, save_cb):
        super().__init__()
        self.cfg = cfg
        self.save_cb = save_cb
        self.snap = Snapshot([])
        self.procs = {}
        self.out_status = {}        # output id -> (level, text)  level: ok|idle|warn|error
        self.error = None           # global fatal error text
        self.running = False
        self._pending_params = set()
        self._param_src = None
        self._cli_queue = []
        self._cli_busy = False
        self._poll_src = None
        self._routed_once = False
        self.fast_poll = False
        os.makedirs(RUNTIME_DIR, exist_ok=True)

    # ---------------------------------------------------------------- polling
    def refresh(self):
        try:
            p = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=3)
            if p.returncode != 0:
                raise RuntimeError(p.stderr.strip() or "pw-dump failed")
            h = hash(p.stdout)
            if h != getattr(self, "_dump_hash", None):   # skip the parse when nothing changed
                self._dump_hash = h
                self.snap = Snapshot(json.loads(p.stdout or "[]"))
            if self.error and self.error.startswith("PipeWire"):
                self.error = None
            return True
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            self.error = f"PipeWire is not reachable: {e}"
            return False

    def _tick(self):
        if self.refresh() and self.running:
            self._reconcile()
        self.emit("status-changed")
        self._schedule_poll()
        return False

    def _schedule_poll(self):
        if self._poll_src:
            GLib.source_remove(self._poll_src)
        starting = self.running and time.monotonic() < getattr(self, "_fast_until", 0) and \
            self.overall()[0] != "ok"
        self._poll_src = GLib.timeout_add(400 if starting else (1500 if self.fast_poll else 4000),
                                          self._tick_wrapper)

    def _tick_wrapper(self):
        self._poll_src = None
        return self._tick()

    def poke(self):
        """Refresh soon (after a structural change or when the panel opens)."""
        if self._poll_src:
            GLib.source_remove(self._poll_src)
        self._poll_src = GLib.timeout_add(250, self._tick_wrapper)

    # -------------------------------------------------------------- lifecycle
    def start(self):
        self.refresh()
        outs = self.cfg["outputs"]
        if not outs:
            # First run: the primary output is whatever the user listens on now.
            sinks = self.snap.hardware_sinks()
            cur = self.snap.default_sink
            tgt = cur if cur and not cur.startswith("zoreq_") else (sinks[0]["name"] if sinks else "")
            desc = next((s["desc"] for s in sinks if s["name"] == tgt), tgt)
            from .config import new_output
            outs.append(new_output(tgt, desc))
            self.save_cb()
        self.running = True
        self._fast_until = time.monotonic() + 15   # poll quickly until everything is up
        self._reconcile()
        self._tick()

    def stop(self, restore_default=True):
        self.running = False
        if restore_default:
            self._restore_default()
        for p in list(self.procs.values()):
            self._kill(p)
        self.procs.clear()

    def restart(self):
        # Our sink vanishes for a moment and WirePlumber falls back to some
        # other sink: don't let that overwrite the remembered previous output.
        self._keep_prev = self.is_default
        self.stop(restore_default=False)
        self._routed_once = False
        self.error = None
        for o in self.cfg["outputs"]:
            self.out_status.pop(o["id"], None)
        self.start()

    def shutdown(self):
        self.stop(restore_default=True)

    # -------------------------------------------------------------- processes
    def _spawn(self, key, conf_text, sig):
        p = self.procs.get(key) or Proc(key)
        self.procs[key] = p
        if p.alive and p.conf_sig == sig:
            return
        if p.alive:
            self._kill(p)
        path = os.path.join(RUNTIME_DIR, f"{key}.conf")
        with open(path, "w") as f:
            f.write(conf_text)
        logf = open(p.log, "w")
        try:
            p.popen = subprocess.Popen(["pipewire", "-c", path], stdout=logf, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL, preexec_fn=_die_with_parent)
        except OSError as e:
            p.popen = None
            self.error = f"Cannot start pipewire: {e}"
            return
        finally:
            logf.close()
        p.conf_sig = sig
        p.stopping = False
        p.spawned_at = time.monotonic()
        p.node_id = None
        p.pushed_id = None
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, p.popen.pid, self._on_exit, p)

    def _kill(self, p):
        if p.popen:
            p.stopping = True
            try:
                p.popen.terminate()
            except OSError:
                pass
            p.popen = None
            p.conf_sig = None

    def _on_exit(self, pid, status, p):
        GLib.spawn_close_pid(pid)
        if p.popen is not None and p.popen.pid == pid:
            p.popen = None
            p.conf_sig = None
            if not p.stopping and self.running:
                now = time.monotonic()
                p.failures = [t for t in p.failures if now - t < 30] + [now]
                if len(p.failures) >= 3:
                    tail = self._log_tail(p)
                    msg = f"DSP process for {p.key} keeps crashing" + (f": {tail}" if tail else "")
                    if p.key == "main":
                        self.error = msg
                    else:
                        self.out_status[p.key] = ("error", msg)
                else:
                    GLib.timeout_add(1000, lambda: (self._reconcile(), False)[1])
                self.emit("status-changed")

    def _log_tail(self, p):
        try:
            with open(p.log) as f:
                lines = [l.strip() for l in f if l.strip()]
            return lines[-1][-160:] if lines else ""
        except OSError:
            return ""

    # ---------------------------------------------------------------- configs
    def _main_conf(self):
        return _HEADER + f"""    {{ name = libpipewire-module-combine-stream
      args = {{
        combine.mode = sink
        node.name = {COMBINED}
        node.description = "Zorin EQ"
        combine.props = {{ audio.position = [ FL FR ] priority.session = 2100 }}
        stream.props = {{ }}
        stream.rules = [
          {{ matches = [ {{ media.class = "Audio/Sink" node.name = "~{OUT_PREFIX}.*" }} ]
             actions = {{ create-stream = {{ }} }} }}
        ]
      }}
    }}
]
"""

    def _controls(self, o):
        """name -> value for every control of an output's graph."""
        bypass = not self.cfg.get("eq_enabled", True)
        cl = [] if bypass else dsp.band_coeffs(o)
        cl = (cl + [dsp.IDENTITY] * MAX_BANDS)[:MAX_BANDS]
        pre = 0.0 if bypass else float(o.get("preamp_db", 0.0))
        if not bypass and o.get("auto_headroom", True):
            pre -= dsp.max_boost_db(o)
        mult = 0.0 if o.get("mute") else 10 ** (pre / 20.0)
        c = {"pre:Mult": mult,
             "dly:Delay (s)": min(max(float(o.get("delay_ms", 0.0)), 0.0), MAX_DELAY_MS) / 1000.0}
        for i, co in enumerate(cl):
            for k, v in zip(("b0", "b1", "b2", "a0", "a1", "a2"), co):
                c[f"s{i}:{k}"] = v
        return c

    def _out_conf(self, o):
        ctl = self._controls(o)
        nodes = ['          { type = builtin name = pre label = linear control = { "Mult" = %r "Add" = 0.0 } }' % ctl["pre:Mult"]]
        for i in range(MAX_BANDS):
            keys = ("b0", "b1", "b2", "a0", "a1", "a2")
            vals = " ".join(f'"{k}" = {ctl[f"s{i}:{k}"]!r}' for k in keys)
            # bq_raw insists on a config section; the graph is pinned to SAMPLE_RATE
            cfgc = " ".join(f"{k} = {ctl[f's{i}:{k}']!r}" for k in keys)
            nodes.append(f"          {{ type = builtin name = s{i} label = bq_raw "
                         f"config = {{ coefficients = [ {{ rate = {dsp.SAMPLE_RATE} {cfgc} }} ] }} "
                         f"control = {{ {vals} }} }}")
        nodes.append('          { type = builtin name = dly label = delay config = { "max-delay" = %r } '
                     'control = { "Delay (s)" = %r } }' % (MAX_DELAY_MS / 1000.0, ctl["dly:Delay (s)"]))
        chain = ["pre"] + [f"s{i}" for i in range(MAX_BANDS)] + ["dly"]
        links = "\n".join(f'          {{ output = "{a}:Out" input = "{b}:In" }}' for a, b in zip(chain, chain[1:]))
        name = OUT_PREFIX + o["id"]
        desc = f"Zorin EQ → {o.get('name') or o['target']}"
        return _HEADER + f"""    {{ name = libpipewire-module-filter-chain
      args = {{
        node.description = {_q(desc)}
        media.name = {_q(desc)}
        audio.rate = {dsp.SAMPLE_RATE}
        audio.channels = 2
        audio.position = [ FL FR ]
        filter.graph = {{
          nodes = [
{chr(10).join(nodes)}
          ]
          links = [
{links}
          ]
        }}
        capture.props = {{
          node.name = {_q(name)}
          media.class = Audio/Sink
          priority.session = 0
          priority.driver = 0
        }}
        playback.props = {{
          node.name = {_q(name + '_play')}
          node.passive = true
          node.dont-reconnect = true
          target.object = {_q(o['target'])}
          stream.dont-remix = true
        }}
      }}
    }}
]
"""

    # -------------------------------------------------------------- reconcile
    def _reconcile(self):
        """Make the running processes match the config and the devices present."""
        if not self.running:
            return
        self._spawn("main", self._main_conf(), "main")
        self._check_zombie(self.procs["main"], COMBINED)
        present = {s["name"] for s in self.snap.hardware_sinks()}
        wanted = set()
        for o in self.cfg["outputs"]:
            oid = o["id"]
            p = self.procs.get(oid)
            if p and not p.alive and len(p.failures) >= 3:
                continue          # crash loop: stay in the error state until "Restart"
            if not o.get("enabled", True):
                self.out_status[oid] = ("idle", "Output turned off")
                continue
            if not o.get("target"):
                self.out_status[oid] = ("warn", "No device chosen")
                continue
            if o["target"] not in present:
                self.out_status[oid] = ("warn", "Device not connected")
                continue
            wanted.add(oid)
            p = self.procs.get(oid)
            sig = o["target"]            # only a device change needs a restart
            if p is None or not p.alive or p.conf_sig != sig:
                self._spawn(oid, self._out_conf(o), sig)
                self.out_status[oid] = ("idle", "Starting…")
                continue
            name = OUT_PREFIX + oid
            if self.snap.node_id(name) is None:
                self.out_status[oid] = ("idle", "Starting…")
            elif not self.snap.is_linked_out(name + "_play"):
                self.out_status[oid] = ("warn", "Not linked to the device yet")
            else:
                st = self.snap.state(name)
                self.out_status[oid] = ("ok", "Processing" if st == "running" else "Ready (idle)")
                p.node_id = self.snap.node_id(name)
                if getattr(p, "pushed_id", None) != p.node_id:
                    p.pushed_id = p.node_id
                    p.sent = {}
                    self.queue_params(o)   # node (re)appeared: make sure it is current
        for key in list(self.procs):
            if key != "main" and key not in wanted:
                self._kill(self.procs.pop(key))
        self._route_default()

    def _check_zombie(self, p, node_name):
        """The process is alive but its node is gone: WirePlumber errored the
        stream (for example, the device vanished), so the module unloaded itself.
        Respawn it; repeated failures land in the crash-loop error state."""
        if not p or not p.alive or self.snap.node_id(node_name) is not None:
            return False
        if time.monotonic() - getattr(p, "spawned_at", 0) < 5:
            return False
        sig = p.conf_sig
        self._kill(p)
        now = time.monotonic()
        p.failures = [t for t in p.failures if now - t < 60] + [now]
        if len(p.failures) >= 3:
            msg = f"{node_name} keeps disappearing" + (f": {self._log_tail(p)}" if self._log_tail(p) else "")
            if p.key == "main":
                self.error = msg
            else:
                self.out_status[p.key] = ("error", msg)
            return True
        if p.key == "main":
            self._spawn("main", self._main_conf(), sig)
        else:
            o = next((x for x in self.cfg["outputs"] if x["id"] == p.key), None)
            if o:
                self._spawn(p.key, self._out_conf(o), sig)
        return True

    # -------------------------------------------------------- default output
    def _route_default(self):
        cid = self.snap.node_id(COMBINED)
        if cid is None or not self.cfg.get("route_default", True) or self._routed_once:
            return
        self._routed_once = True     # route once per start; respect later user choices
        cur = self.snap.default_sink
        keep_prev, self._keep_prev = getattr(self, "_keep_prev", False), False
        if cur == COMBINED:
            return
        if cur and not cur.startswith("zoreq_") and not keep_prev:
            self.cfg["previous_default"] = cur
            self.save_cb()
        subprocess.run(["wpctl", "set-default", str(cid)], capture_output=True, timeout=3)

    def use_as_default(self):
        cid = self.snap.node_id(COMBINED)
        if cid is not None:
            cur = self.snap.default_sink
            if cur and not cur.startswith("zoreq_"):
                self.cfg["previous_default"] = cur
                self.save_cb()
            subprocess.run(["wpctl", "set-default", str(cid)], capture_output=True, timeout=3)
            self.poke()

    def _restore_default(self):
        prev = self.cfg.get("previous_default")
        if self.snap.default_sink not in (COMBINED, None) and not str(self.snap.default_sink).startswith("zoreq_"):
            return
        nid = self.snap.node_id(prev) if prev else None
        if nid is None:
            sinks = self.snap.hardware_sinks()
            prim = self.cfg["outputs"][0]["target"] if self.cfg["outputs"] else None
            nid = self.snap.node_id(prim) if prim else (sinks[0]["id"] if sinks else None)
        if nid is not None:
            subprocess.run(["wpctl", "set-default", str(nid)], capture_output=True, timeout=3)

    @property
    def is_default(self):
        return self.snap.default_sink == COMBINED

    # ------------------------------------------------------------- live params
    def queue_params(self, o=None):
        """Coalesce parameter pushes (slider drags) to ~30 per second."""
        ids = [o["id"]] if o else [x["id"] for x in self.cfg["outputs"]]
        self._pending_params.update(ids)
        if not self._param_src:
            self._param_src = GLib.timeout_add(33, self._flush_params)

    def _flush_params(self):
        """Send only the controls that changed since the last push, in small
        chunks (pw-cli silently drops a params pod bigger than ~1 KiB), through
        one serial queue so that updates can never arrive out of order."""
        self._param_src = None
        pending, self._pending_params = self._pending_params, set()
        for o in self.cfg["outputs"]:
            if o["id"] not in pending:
                continue
            p = self.procs.get(o["id"])
            nid = getattr(p, "node_id", None) if p and p.alive else None
            if nid is None:
                continue
            sent = p.__dict__.setdefault("sent", {})
            ctl = self._controls(o)
            diff = [(k, v) for k, v in ctl.items() if sent.get(k) != v]
            for i in range(0, len(diff), 16):
                chunk = diff[i:i + 16]
                params = " ".join(f'"{k}" {v!r}' for k, v in chunk)
                self._cli_queue.append(["pw-cli", "set-param", str(nid), "Props", f"{{ params = [ {params} ] }}"])
            sent.update(ctl)
        self._run_cli()
        return False

    def _run_cli(self):
        if self._cli_busy or not self._cli_queue:
            return
        cmd = self._cli_queue.pop(0)
        try:
            pr = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.error = f"pw-cli failed: {e}"
            self._cli_queue.clear()
            return
        self._cli_busy = True

        def done(pid, _status):
            GLib.spawn_close_pid(pid)
            self._cli_busy = False
            self._run_cli()
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, pr.pid, done)

    # ---------------------------------------------------------------- status
    def overall(self):
        """(level, text) for the tray icon and panel footer."""
        if self.error:
            return "error", self.error
        if not self.running:
            return "warn", "Engine stopped"
        if self.snap.node_id(COMBINED) is None:
            return "idle", "Starting audio engine…"
        levels = [self.out_status.get(o["id"], ("idle", ""))[0] for o in self.cfg["outputs"]]
        if "error" in levels:
            return "error", "An output failed (see the output's status)"
        if not self.is_default:
            if not self._routed_once and self.cfg.get("route_default", True):
                return "idle", "Routing audio\u2026"
            return "warn", "Zorin EQ is not the default output"
        return "ok", "Processing active" if "ok" in levels else "Waiting for devices"
