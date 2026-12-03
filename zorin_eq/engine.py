"""Audio engine: drives PipeWire's own DSP from the command line.

Backend = PipeWire's combine-stream and filter-chain modules, each run as a
`pipewire -c <generated.conf>` process, with live control through `pw-cli`:

    apps --> [Zorin EQ]  the only sink Zorin EQ adds (combine-stream module used
                 |        as a plain virtual sink; its channel volumes are the
                 |        master faders and also apply to its monitor)
                 | monitor
                 |---> device 1 stage: preamp > 10 x bq_raw > delay --> device 1
                 '---> device 2 stage: preamp > 10 x bq_raw > delay --> device 2 ...

Each device stage is a filter-chain whose input is an *internal* capture
stream (media.class Stream/Input/Audio/Internal) on the Zorin EQ monitor, not a
sink. So GNOME's output selector, and any other PulseAudio client, sees only "Zorin
EQ". Both stream ends are passive, so the hardware still suspends when idle.

Channel layouts follow the hardware. A device stage has as many channels as its
device (5.1, 7.1...). The Zorin EQ sink takes the widest layout among the
devices. Per-channel faders are adapter channelVolumes: the Zorin EQ sink's
for master channels, a device stage's capture stream's for device channels.
(filter-chain's playback stream ignores stream volume in PipeWire 1.0, while
the capture side applies it exactly. The stage is linear, so a fader in front
of the EQ gives the same result as one after it.)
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
# ZOREQ_NS lets the test-suite run a second, isolated graph next to a live one.
NS = os.environ.get("ZOREQ_NS", "")
PREFIX = f"zoreq{NS}_"
COMBINED = PREFIX + "combined"
FADER_MAX_DB = 10.0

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

DEFAULT_LAYOUTS = {
    1: ["MONO"], 2: ["FL", "FR"], 3: ["FL", "FR", "LFE"], 4: ["FL", "FR", "RL", "RR"],
    5: ["FL", "FR", "FC", "RL", "RR"], 6: ["FL", "FR", "FC", "LFE", "RL", "RR"],
    8: ["FL", "FR", "FC", "LFE", "RL", "RR", "SL", "SR"],
}


def cap_name(oid):
    return f"{PREFIX}cap_{oid}"


def play_name(oid):
    return f"{PREFIX}play_{oid}"


def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _die_with_parent():
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except OSError:
        pass


_CHILDREN = {}   # pid -> Popen, kept until GLib has reaped it


def watch_child(popen, cb=None, *data):
    """Let GLib reap a subprocess.Popen child. Python's own subprocess
    bookkeeping would otherwise race GLib for the exit status."""
    _CHILDREN[popen.pid] = popen

    def done(pid, status, *d):
        GLib.spawn_close_pid(pid)
        po = _CHILDREN.pop(pid, None)
        if po is not None:
            po.returncode = status      # tells subprocess not to reap it again
        if cb:
            cb(pid, status, *d)
    GLib.child_watch_add(GLib.PRIORITY_DEFAULT, popen.pid, done, *data)


def parse_dump(text):
    """pw-dump output; tolerate trailing data (pw-dump sometimes emits more
    than one JSON document when objects change while it runs)."""
    text = (text or "").lstrip()
    if not text:
        return []
    obj, _end = json.JSONDecoder().raw_decode(text)
    return obj if isinstance(obj, list) else []


def db_to_lin(db, mute=False):
    if mute or db is None or db <= -120:
        return 0.0
    return 10 ** (min(db, FADER_MAX_DB) / 20.0)


def lin_to_db(v):
    return 20 * __import__("math").log10(v) if v > 1e-6 else -float("inf")


def _positions(props, params):
    pos = props.get("audio.position")
    if isinstance(pos, str) and pos.strip():
        p = [x.strip() for x in pos.strip("[] ").replace(",", " ").split() if x.strip()]
        if p:
            return p
    if isinstance(pos, list) and pos:
        return [str(x) for x in pos]
    for pr in params:
        cm = pr.get("channelMap")
        if cm:
            return [str(x) for x in cm]
    try:
        n = int(props.get("audio.channels", 2))
    except (TypeError, ValueError):
        n = 2
    return DEFAULT_LAYOUTS.get(n, [f"AUX{i}" for i in range(n)])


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

    def _params(self, name):
        n = self.nodes.get(name)
        return n[2].get("params", {}).get("Props", []) if n else []

    def hardware_sinks(self):
        out = []
        for name, (nid, props, info) in self.nodes.items():
            if props.get("media.class") == "Audio/Sink" and not name.startswith("zoreq"):
                out.append({"name": name, "id": nid,
                            "desc": props.get("node.description") or props.get("node.nick") or name,
                            "positions": _positions(props, info.get("params", {}).get("Props", []))})
        out.sort(key=lambda d: d["desc"].lower())
        return out

    def node_id(self, name):
        n = self.nodes.get(name)
        return n[0] if n else None

    def channel_volumes(self, name):
        for p in self._params(name):
            cv = p.get("channelVolumes")
            if cv:
                return [float(x) for x in cv]
        return None

    def is_linked_out(self, name):
        nid = self.node_id(name)
        return nid is not None and any(l.get("output-node-id") == nid for l in self.links)

    def is_linked_in(self, name):
        nid = self.node_id(name)
        return nid is not None and any(l.get("input-node-id") == nid for l in self.links)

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
        self.node_id = None
        self.pushed_id = None
        self.play_id = None
        self.sent = {}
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
        self.out_status = {}        # device id -> (level, text)  level: ok|idle|warn|error
        self.error = None
        self.running = False
        self._pending_params = set()
        self._param_src = None
        self._poll_src = None
        self._routed_once = False
        self._cli_queue = []
        self._cli_busy = False
        self._master_applied = False
        self.fast_poll = False
        self.positions_cache = {}   # device id -> positions (last seen)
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
                self.snap = Snapshot(parse_dump(p.stdout))
            if self.error and self.error.startswith("PipeWire"):
                self.error = None
            return True
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            self.error = f"PipeWire is not reachable: {e}"
            return False

    def _tick(self):
        if self.refresh() and self.running:
            self._reconcile()
            self._sync_master_from_snapshot()
        self.emit("status-changed")
        self._schedule_poll()
        return False

    def _schedule_poll(self):
        if self._poll_src:
            GLib.source_remove(self._poll_src)
        starting = self.running and time.monotonic() < getattr(self, "_fast_until", 0) and \
            self.overall()[0] != "ok"
        self._poll_src = GLib.timeout_add(400 if starting else (1000 if self.fast_poll else 4000),
                                          self._tick_wrapper)

    def _tick_wrapper(self):
        self._poll_src = None
        return self._tick()

    def poke(self):
        if self._poll_src:
            GLib.source_remove(self._poll_src)
        self._poll_src = GLib.timeout_add(250, self._tick_wrapper)

    # ------------------------------------------------------------- devices
    def device_positions(self, o):
        """Channel layout of a device's hardware (cached while it's unplugged)."""
        for s in self.snap.hardware_sinks():
            if s["name"] == o.get("target"):
                self.positions_cache[o["id"]] = s["positions"]
                return s["positions"]
        return self.positions_cache.get(o["id"], ["FL", "FR"])

    def master_positions(self):
        """The Zorin EQ sink takes the widest layout among the devices."""
        best = ["FL", "FR"]
        for o in self.cfg["outputs"]:
            p = self.device_positions(o)
            if len(p) > len(best):
                best = p
        return best

    # -------------------------------------------------------------- lifecycle
    def start(self):
        self.refresh()
        outs = self.cfg["outputs"]
        if not outs:
            # First run: device 1 is whatever the user listens on now.
            sinks = self.snap.hardware_sinks()
            cur = self.snap.default_sink
            tgt = cur if cur and not cur.startswith("zoreq") else (sinks[0]["name"] if sinks else "")
            desc = next((s["desc"] for s in sinks if s["name"] == tgt), tgt)
            from .config import new_output
            outs.append(new_output(tgt, desc))
            self.save_cb()
        self.running = True
        self._master_applied = False
        self._fast_until = time.monotonic() + 15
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
        path = os.path.join(RUNTIME_DIR, f"{NS}{key}.conf")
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
        p.node_id = p.pushed_id = p.play_id = None
        p.sent = {}
        if key == "main":
            self._master_applied = False
        watch_child(p.popen, self._on_exit, p)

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
    def _main_conf(self, positions):
        return _HEADER + f"""    {{ name = libpipewire-module-combine-stream
      args = {{
        combine.mode = sink
        node.name = {COMBINED}
        node.description = "Zorin EQ"
        combine.props = {{
          audio.position = [ {' '.join(positions)} ]
          monitor.channel-volumes = true
          priority.session = 2100
        }}
        # used only as a plain virtual sink: the device stages read its monitor
        stream.rules = [
          {{ matches = [ {{ node.name = "{PREFIX}no-such-node" }} ] actions = {{ create-stream = {{ }} }} }}
        ]
      }}
    }}
]
"""

    def _controls(self, o):
        """name -> value for every DSP control of a device stage."""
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

    def device_channel_volumes(self, o):
        pos = self.device_positions(o)
        g, m = o.get("ch_gains", {}), o.get("ch_mutes", {})
        return [db_to_lin(g.get(p, 0.0), m.get(p, False)) for p in pos]

    def _out_conf(self, o, positions):
        ctl = self._controls(o)
        nodes = ['          { type = builtin name = pre label = linear control = { "Mult" = %r "Add" = 0.0 } }' % ctl["pre:Mult"]]
        keys = ("b0", "b1", "b2", "a0", "a1", "a2")
        for i in range(MAX_BANDS):
            vals = " ".join(f'"{k}" = {ctl[f"s{i}:{k}"]!r}' for k in keys)
            cfgc = " ".join(f"{k} = {ctl[f's{i}:{k}']!r}" for k in keys)
            nodes.append(f"          {{ type = builtin name = s{i} label = bq_raw "
                         f"config = {{ coefficients = [ {{ rate = {dsp.SAMPLE_RATE} {cfgc} }} ] }} "
                         f"control = {{ {vals} }} }}")
        nodes.append('          { type = builtin name = dly label = delay config = { "max-delay" = %r } '
                     'control = { "Delay (s)" = %r } }' % (MAX_DELAY_MS / 1000.0, ctl["dly:Delay (s)"]))
        chain = ["pre"] + [f"s{i}" for i in range(MAX_BANDS)] + ["dly"]
        links = "\n".join(f'          {{ output = "{a}:Out" input = "{b}:In" }}' for a, b in zip(chain, chain[1:]))
        desc = f"Zorin EQ → {o.get('name') or o['target']}"
        return _HEADER + f"""    {{ name = libpipewire-module-filter-chain
      args = {{
        node.description = {_q(desc)}
        media.name = {_q(desc)}
        audio.rate = {dsp.SAMPLE_RATE}
        audio.channels = {len(positions)}
        audio.position = [ {' '.join(positions)} ]
        filter.graph = {{
          nodes = [
{chr(10).join(nodes)}
          ]
          links = [
{links}
          ]
        }}
        capture.props = {{
          node.name = {_q(cap_name(o['id']))}
          media.class = "Stream/Input/Audio/Internal"
          stream.capture.sink = true
          target.object = {_q(COMBINED)}
          node.passive = true
          node.dont-reconnect = true
          state.restore-props = false
          state.restore-target = false
        }}
        playback.props = {{
          node.name = {_q(play_name(o['id']))}
          target.object = {_q(o['target'])}
          node.passive = true
          node.dont-reconnect = true
          stream.dont-remix = true
          state.restore-props = false
          state.restore-target = false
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
        mpos = self.master_positions()
        self._spawn("main", self._main_conf(mpos), ("main", tuple(mpos)))
        self._check_zombie(self.procs["main"], COMBINED)
        main_up = self.snap.node_id(COMBINED) is not None
        if main_up and not self._master_applied:
            self._master_applied = True
            self._apply_saved_master()
        present = {s["name"] for s in self.snap.hardware_sinks()}
        wanted = set()
        for o in self.cfg["outputs"]:
            oid = o["id"]
            p = self.procs.get(oid)
            if p and not p.alive and len(p.failures) >= 3:
                continue          # crash loop: stay in the error state until "Restart"
            if not o.get("target"):
                self.out_status[oid] = ("warn", "No device chosen")
                continue
            if o["target"] not in present:
                self.out_status[oid] = ("warn", "Device not connected")
                continue
            if not main_up:
                self.out_status[oid] = ("idle", "Starting…")
                continue
            wanted.add(oid)
            pos = self.device_positions(o)
            # a new device, a new channel layout or a restarted Zorin EQ sink needs a fresh stage
            sig = (o["target"], tuple(pos), self.procs["main"].spawned_at)
            if p is None or not p.alive or p.conf_sig != sig:
                self._spawn(oid, self._out_conf(o, pos), sig)
                self.out_status[oid] = ("idle", "Starting…")
                continue
            cap, play = cap_name(oid), play_name(oid)
            if self.snap.node_id(cap) is None:
                self.out_status[oid] = ("idle", "Restarting…" if self._check_zombie(p, cap) else "Starting…")
            elif not (self.snap.is_linked_out(play) and self.snap.is_linked_in(cap)):
                self.out_status[oid] = ("warn", "Not linked yet")
            else:
                st = self.snap.state(cap)
                if o.get("mute"):
                    self.out_status[oid] = ("idle", "Muted")
                else:
                    self.out_status[oid] = ("ok", "Processing" if st == "running" else "Ready (idle)")
                p.node_id = self.snap.node_id(cap)
                p.play_id = self.snap.node_id(play)
                if p.pushed_id != (p.node_id, p.play_id):
                    p.pushed_id = (p.node_id, p.play_id)
                    p.sent = {}
                    self.queue_params(o)
        for key in list(self.procs):
            if key != "main" and key not in wanted:
                self._kill(self.procs.pop(key))
        self._route_default()

    def _check_zombie(self, p, node_name):
        """Process alive but its node is gone: WirePlumber errored the stream
        (e.g. its device vanished) and the module unloaded itself. Respawn."""
        if not p or not p.alive or self.snap.node_id(node_name) is not None:
            return False
        if time.monotonic() - getattr(p, "spawned_at", 0) < 5:
            return False
        self._kill(p)
        now = time.monotonic()
        p.failures = [t for t in p.failures if now - t < 60] + [now]
        if len(p.failures) >= 3:
            msg = f"{node_name} keeps disappearing" + (f": {self._log_tail(p)}" if self._log_tail(p) else "")
            if p.key == "main":
                self.error = msg
            else:
                self.out_status[p.key] = ("error", msg)
        return True     # the next _reconcile pass respawns it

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
        if cur and not cur.startswith("zoreq") and not keep_prev:
            self.cfg["previous_default"] = cur
            self.save_cb()
        subprocess.run(["wpctl", "set-default", str(cid)], capture_output=True, timeout=3)

    def use_as_default(self):
        cid = self.snap.node_id(COMBINED)
        if cid is not None:
            cur = self.snap.default_sink
            if cur and not cur.startswith("zoreq"):
                self.cfg["previous_default"] = cur
                self.save_cb()
            subprocess.run(["wpctl", "set-default", str(cid)], capture_output=True, timeout=3)
            self.poke()

    def _restore_default(self):
        prev = self.cfg.get("previous_default")
        if self.snap.default_sink not in (COMBINED, None) and not str(self.snap.default_sink).startswith("zoreq"):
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

    # ---------------------------------------------------------- channel faders
    def channel_state(self, src, pos):
        """(dB, muted) of one fader. src = "M" (Zorin EQ / master) or a device id."""
        if src == "M":
            mpos = self.master_positions()
            m = self.cfg["master"]
            if m["mutes"].get(pos):
                return m["gains"].get(pos, 0.0), True
            cv = self.snap.channel_volumes(COMBINED)
            if cv and pos in mpos and len(cv) == len(mpos):
                return max(lin_to_db(cv[mpos.index(pos)]), -120.0), False
            return m["gains"].get(pos, 0.0), False
        o = self._out(src)
        if not o:
            return 0.0, False
        return o["ch_gains"].get(pos, 0.0), bool(o["ch_mutes"].get(pos, False))

    def set_channel(self, src, pos, db=None, mute=None):
        if src == "M":
            m = self.cfg["master"]
            cur_db, cur_mute = self.channel_state("M", pos)
            m["gains"][pos] = cur_db if db is None else float(db)
            if mute is not None:
                m["mutes"][pos] = bool(mute)
            self._push_master(changed=pos)
        else:
            o = self._out(src)
            if not o:
                return
            if db is not None:
                o["ch_gains"][pos] = float(db)
            if mute is not None:
                o["ch_mutes"][pos] = bool(mute)
            self.queue_params(o)
        self.save_cb()

    def _master_vector(self, changed=None):
        """Channel volumes for the Zorin EQ sink. Channels other than the one
        being changed keep their live value (GNOME may have moved them)."""
        mpos = self.master_positions()
        m = self.cfg["master"]
        cv = self.snap.channel_volumes(COMBINED)
        live = cv if cv and len(cv) == len(mpos) else None
        out = []
        for i, p in enumerate(mpos):
            if m["mutes"].get(p):
                out.append(0.0)
            elif live and p != changed and changed is not None and live[i] > 0:
                out.append(live[i])
            elif p in m["gains"]:
                out.append(db_to_lin(m["gains"][p]))
            else:
                out.append(live[i] if live else 1.0)
        return out

    def _push_master(self, changed=None):
        cid = self.snap.node_id(COMBINED)
        if cid is None:
            return
        vec = ", ".join(repr(v) for v in self._master_vector(changed))
        self._cli_queue.append(["pw-cli", "set-param", str(cid), "Props", f"{{ channelVolumes = [ {vec} ] }}"])
        self._run_cli()

    def _apply_saved_master(self):
        if self.cfg["master"]["gains"] or any(self.cfg["master"]["mutes"].values()):
            self._push_master()

    def _sync_master_from_snapshot(self):
        """GNOME's volume slider also moves the master faders: keep cfg in step."""
        cv = self.snap.channel_volumes(COMBINED)
        mpos = self.master_positions()
        if not cv or len(cv) != len(mpos):
            return
        m = self.cfg["master"]
        changed = False
        for p, v in zip(mpos, cv):
            if m["mutes"].get(p):
                continue
            db = round(max(lin_to_db(v), -120.0), 2)
            if abs(m["gains"].get(p, 0.0) - db) > 0.05:
                m["gains"][p] = db
                changed = True
        if changed:
            self.save_cb()

    def _out(self, oid):
        return next((o for o in self.cfg["outputs"] if o["id"] == oid), None)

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
        if self._cli_busy or self._cli_queue:
            return True      # earlier updates still in flight: merge this one into the next try
        self._param_src = None
        pending, self._pending_params = self._pending_params, set()
        for o in self.cfg["outputs"]:
            if o["id"] not in pending:
                continue
            p = self.procs.get(o["id"])
            if not p or not p.alive or p.node_id is None:
                continue
            ctl = self._controls(o)
            diff = [(k, v) for k, v in ctl.items() if p.sent.get(k) != v]
            for i in range(0, len(diff), 16):
                params = " ".join(f'"{k}" {v!r}' for k, v in diff[i:i + 16])
                self._cli_queue.append(["pw-cli", "set-param", str(p.node_id), "Props",
                                        f"{{ params = [ {params} ] }}"])
            p.sent.update(ctl)
            cv = self.device_channel_volumes(o)
            if p.sent.get("__cv") != cv:
                vec = ", ".join(repr(v) for v in cv)
                self._cli_queue.append(["pw-cli", "set-param", str(p.node_id), "Props",
                                        f"{{ channelVolumes = [ {vec} ] }}"])
                p.sent["__cv"] = cv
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

        def done(_pid, _status):
            self._cli_busy = False
            self._run_cli()
        watch_child(pr, done)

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
            return "error", "A device failed (see its status)"
        if not self.is_default:
            if not self._routed_once and self.cfg.get("route_default", True):
                return "idle", "Routing audio…"
            return "warn", "Zorin EQ is not the default output"
        return "ok", "Processing active" if "ok" in levels else "Waiting for devices"
