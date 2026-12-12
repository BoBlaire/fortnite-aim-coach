"""Main-process side of the controller logger: starts the logger process, receives
its samples on a thread, keeps the latest state and a short history, and hands
samples to anything that is recording (deadzone test, rate test, later sessions)."""

from __future__ import annotations

import logging
import multiprocessing as mp
import threading
import time
from collections import deque

from .. import db
from ..analysis.rates import estimate_report_rate
from . import logger as logger_proc

log = logging.getLogger("controller")


class ControllerManager:
    def __init__(self, cfg):
        self.cfg = cfg
        c = cfg.raw["controller"]
        self.poll_hz = int(c["poll_hz"])
        self.idle_gap_ms = float(c["idle_gap_ms"])
        # The live buffer holds the last N seconds of reports (pads send at most ~1000/s).
        self.recent: deque[tuple] = deque(maxlen=int(c["live_buffer_s"] * 1000))
        self.latest: tuple | None = None
        self.device: dict | None = None        # info from the logger's "connected" event + device_id
        self.state = "starting"                 # starting / connected / none / disconnected / error
        self.message = ""
        self.stats: dict = {}
        self.disconnects = 0
        self._lock = threading.Lock()
        self._listeners: list = []
        self._proc = None
        self._stop = None
        self._db = db.connect(cfg.db_path)

    # -- lifecycle -------------------------------------------------------------------
    def start(self) -> None:
        ctx = mp.get_context("spawn")
        recv, send = ctx.Pipe(duplex=False)
        self._stop = ctx.Event()
        c = self.cfg.raw["controller"]
        self._proc = ctx.Process(target=logger_proc.run, name="aimcoach-controller-logger", daemon=True,
                                 args=(send, self._stop, self.poll_hz, c["slot"], c["stall_warn_ms"]))
        self._proc.start()
        send.close()  # the child holds the only send end, so recv() ends when the child exits
        threading.Thread(target=self._reader, args=(recv,), name="controller-reader", daemon=True).start()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._proc is not None:
            self._proc.join(timeout=2)
            if self._proc.is_alive():
                self._proc.terminate()

    # -- listeners (recorders) -------------------------------------------------------------
    def add_listener(self, fn) -> None:
        """fn(kind, payload): kind is 'samples' (list of tuples) or 'event' (dict)."""
        with self._lock:
            self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def _notify(self, kind, payload) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(kind, payload)
            except Exception:  # noqa: BLE001 - one bad recorder mustn't stop the reader
                log.exception("controller listener failed")

    # -- the reader thread ----------------------------------------------------------------
    def _reader(self, conn) -> None:
        while True:
            try:
                kind, payload = conn.recv()
            except (EOFError, OSError):
                if self._stop is not None and self._stop.is_set():
                    return  # we asked it to stop
                if self.state != "error":
                    self.state = "error"
                    self.message = "The controller logger stopped. Restart the app."
                    log.error(self.message)
                self._notify("event", {"kind": "logger_stopped"})
                return
            if kind == "samples":
                with self._lock:
                    self.recent.extend(payload)
                    self.latest = payload[-1]
                self._notify("samples", payload)
            elif kind == "stats":
                self.stats = payload
            elif kind == "event":
                self._on_event(payload)
                self._notify("event", payload)

    def _on_event(self, ev: dict) -> None:
        k = ev["kind"]
        if k == "connected":
            info = {key: v for key, v in ev.items() if key != "kind"}
            info["device_id"] = db.upsert_device(self._db, info["backend"], info["vid"], info["pid"],
                                                 info["name"], info["connection"])
            with self._lock:
                self.device = info
                self.recent.clear()
                self.latest = None
            self.state = "connected"
            self.message = ""
            log.info("controller connected: %s (slot %s, %s)", info["name"], info["slot"], info["connection"])
        elif k == "disconnected":
            self.stats = {}
            self.disconnects += 1
            self.state = "disconnected"
            self.message = "The controller was disconnected. Waiting for it to come back."
            log.warning("controller disconnected")
        elif k == "none":
            self.stats = {}
            self.state = "none"
            self.message = "No controller found. Turn it on or plug it in; the app checks every second."
        elif k == "error":
            self.state = "error"
            self.message = ev.get("message", "Controller error")
            log.error(self.message)

    # -- reading ---------------------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            latest = self.latest
            device = dict(self.device) if self.device else None
        out = {"state": self.state, "message": self.message, "device": device, "stats": self.stats,
               "poll_hz_target": self.poll_hz, "disconnects": self.disconnects,
               "logger_alive": bool(self._proc and self._proc.is_alive())}
        if device:
            row = self._db.execute("SELECT label, name FROM devices WHERE id = ?", (device["device_id"],)).fetchone()
            if row:
                device["display"] = row["label"] or row["name"]
        out["latest"] = latest
        return out

    def recent_samples(self, seconds: float) -> list[tuple]:
        cutoff = time.perf_counter_ns() - int(seconds * 1e9)
        with self._lock:
            return [s for s in self.recent if s[0] >= cutoff]

    def live_rate(self, seconds: float = 3.0) -> dict | None:
        """Report rate over the last few seconds (only while the sticks move)."""
        ts = [s[0] for s in self.recent_samples(seconds)]
        return estimate_report_rate(ts, idle_gap_ms=self.idle_gap_ms, min_intervals=20)


class Recorder:
    """Collects samples between start() and stop(). Remembers the state at the start
    (XInput sends nothing while the pad is perfectly still, so the starting state
    may be the only one) and whether the controller dropped out."""

    def __init__(self, mgr: ControllerManager):
        self.mgr = mgr
        self.samples: list[tuple] = []
        self.dropped = False
        self.t_start = self.t_end = 0
        self._lock = threading.Lock()

    def __call__(self, kind, payload):
        with self._lock:
            if kind == "samples":
                self.samples.extend(s for s in payload if s[0] >= self.t_start)
            elif kind == "event" and payload.get("kind") in ("disconnected", "logger_stopped", "error"):
                self.dropped = True

    def start(self) -> None:
        self.t_start = time.perf_counter_ns()
        with self.mgr._lock:
            if self.mgr.latest is not None:
                # Re-stamp the current state as the starting sample (it is still true now).
                self.samples.append((self.t_start,) + tuple(self.mgr.latest[1:]))
        self.mgr.add_listener(self)

    def stop(self) -> list[tuple]:
        self.t_end = time.perf_counter_ns()
        # Give the logger a few flush periods to deliver samples from before t_end.
        time.sleep(0.03)
        self.mgr.remove_listener(self)
        with self._lock:
            return [s for s in self.samples if s[0] <= self.t_end]
