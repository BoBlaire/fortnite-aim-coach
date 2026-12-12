"""Main-process side of the controller logger: starts the logger process, receives
its samples on a thread, keeps the latest state and a short history, and hands
samples to anything that is recording (deadzone test, rate test, later sessions)."""

from __future__ import annotations

import logging
import multiprocessing as mp
import sqlite3
import threading
import time
from collections import deque

from .. import db
from ..analysis.rates import estimate_report_rate, moving_flags
from . import logger as logger_proc

log = logging.getLogger("controller")

RESTART_DELAYS_S = (1, 2, 5, 10, 30)  # backoff between restarts of a logger that died; then give up
STABLE_S = 60                         # a logger that ran this long resets the restart count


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
        self.stats_history: deque[dict] = deque(maxlen=600)   # last 10 minutes of per-second stats
        self.slots: list[dict] = []             # every pad the logger sees (it lists them every 2 s)
        self.disconnects = 0
        # Slots are 1-4 for people (config, dashboard, probe) and 0-3 for XInput.
        self.logger_slot = "auto" if c["slot"] == "auto" else int(c["slot"]) - 1
        self.pinned = False                     # True when the dashboard pinned a slot (until restart)
        self._gen = 0                           # which logger child the reader threads belong to
        self._lock = threading.Lock()
        self._listeners: list = []
        self._proc = None
        self._stop = None                       # the current child's stop event (one per child)
        self._stopping = threading.Event()      # set when the app stops the logger
        self._restarts = 0
        self._fatal = False
        # One connection, used by the reader thread and by dashboard request threads:
        # sqlite3 connections must not be used by two threads at once, hence the lock.
        self._db = db.connect(cfg.db_path)
        self._db_lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------------------
    def start(self) -> None:
        self._stopping.clear()
        self._spawn()

    def _spawn(self) -> None:
        ctx = mp.get_context("spawn")
        recv, send = ctx.Pipe(duplex=False)
        # A fresh event per child: a child killed while inside stop_event.wait() leaves
        # that event's internal lock held, and set() on it would then block forever.
        self._stop = ctx.Event()
        c = self.cfg.raw["controller"]
        self._gen += 1
        self._proc = ctx.Process(target=logger_proc.run, name="aimcoach-controller-logger", daemon=True,
                                 args=(send, self._stop, self.poll_hz, self.logger_slot, c["stall_warn_ms"]))
        self._proc.start()
        self._spawned_at = time.monotonic()
        send.close()  # the child holds the only send end, so recv() ends when the child exits
        threading.Thread(target=self._reader, args=(recv, self._gen), name="controller-reader", daemon=True).start()

    def set_slot(self, slot) -> dict:
        """Pin the logger to slot 1-4, or "auto". Lasts until the app restarts."""
        if slot != "auto" and (type(slot) is not int or slot not in (1, 2, 3, 4)):
            return {"ok": False, "message": "Slot must be 1-4 or auto."}
        self.stop()
        self.logger_slot = "auto" if slot == "auto" else slot - 1
        self.pinned = slot != "auto"
        self._restarts = 0
        self._fatal = False
        self.state, self.message = "starting", ""
        with self._lock:
            self.device = None
            self.latest = None
            self.recent.clear()
        self.start()
        return {"ok": True}

    def stop(self) -> None:
        self._stopping.set()
        if self._stop is not None:
            # Never block shutdown on the child's event (see _spawn).
            t = threading.Thread(target=self._stop.set, daemon=True)
            t.start()
            t.join(1)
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
    def _reader(self, conn, gen: int | None = None) -> None:
        while True:
            try:
                kind, payload = conn.recv()
            except (EOFError, OSError):
                self._logger_ended(gen)
                return
            if gen is not None and gen != self._gen:
                return  # a logger we already replaced (slot change): ignore the rest
            # One bad message must never kill this thread: if it died, the dashboard
            # would show frozen values and the logger would block on a full pipe.
            try:
                self._handle(kind, payload)
            except Exception as e:  # noqa: BLE001 - shown on the dashboard and logged
                log.exception("handling a controller %s message failed", kind)
                self.state = "error"
                self.message = f"Controller data couldn't be handled ({type(e).__name__}: {e})."
                if isinstance(e, sqlite3.Error):
                    self.message = f"The controller couldn't be saved in the database ({e})."

    def _handle(self, kind, payload) -> None:
        if kind == "samples":
            with self._lock:
                self.recent.extend(payload)
                self.latest = payload[-1]
            self._notify("samples", payload)
        elif kind == "stats":
            self.stats = payload
            self.stats_history.append(payload)
        elif kind == "event":
            self._on_event(payload)
            self._notify("event", payload)

    def _logger_ended(self, gen: int | None = None) -> None:
        """The pipe closed: either we stopped the logger, or it died."""
        if self._stopping.is_set() or (gen is not None and gen != self._gen):
            return  # we asked it to stop, or it's a logger we already replaced
        self._notify("event", {"kind": "logger_stopped"})
        if time.monotonic() - self._spawned_at >= STABLE_S:
            self._restarts = 0
        if self._fatal or self._restarts >= len(RESTART_DELAYS_S):
            if self.state != "error" or not self.message:
                self.message = "The controller logger stopped. Restart the app."
            self.state = "error"
            log.error("controller logger stopped for good: %s", self.message)
            return
        delay = RESTART_DELAYS_S[self._restarts]
        self._restarts += 1
        log.warning("controller logger stopped; restarting in %s s (restart %s)", delay, self._restarts)
        self.state = "starting"
        self.message = "The controller logger stopped and is being restarted."
        if self._stopping.wait(delay):
            return  # the app is shutting down
        self._spawn()

    def _on_event(self, ev: dict) -> None:
        k = ev["kind"]
        if k == "connected":
            info = {key: v for key, v in ev.items() if key != "kind"}
            with self._db_lock:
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
            if ev.get("slot") is not None:
                self.message = (f"No controller in slot {ev['slot'] + 1}, the slot the app is pinned to. "
                                "Pick another slot on the Devices page, or set controller.slot to \"auto\".")
            else:
                self.message = "No controller found. Turn it on or plug it in; the app checks every second."
        elif k == "slots":
            self.slots = ev["slots"]
        elif k == "battery":
            with self._lock:
                if self.device:
                    self.device = {**self.device, "connection": ev["connection"], "battery": ev["battery"]}
        elif k == "error":
            self.state = "error"
            self.message = ev.get("message", "Controller error")
            self._fatal = bool(ev.get("fatal", True))
            log.error("%s%s", self.message, "\n" + ev["traceback"] if ev.get("traceback") else "")

    # -- reading ---------------------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            latest = self.latest
            device = dict(self.device) if self.device else None
        out = {"state": self.state, "message": self.message, "device": device, "stats": self.stats,
               "slots": self.slots, "slot_mode": "auto" if self.logger_slot == "auto" else self.logger_slot + 1,
               "pinned": self.pinned,
               "poll_hz_target": self.poll_hz, "disconnects": self.disconnects,
               "logger_alive": bool(self._proc and self._proc.is_alive())}
        if device:
            with self._db_lock:
                row = self._db.execute("SELECT label, name FROM devices WHERE id = ?",
                                       (device["device_id"],)).fetchone()
            if row:
                device["display"] = row["label"] or row["name"]
        out["latest"] = latest
        return out

    def recent_samples(self, seconds: float) -> list[tuple]:
        cutoff = time.perf_counter_ns() - int(seconds * 1e9)
        with self._lock:
            return [s for s in self.recent if s[0] >= cutoff]

    def live_rate(self, seconds: float = 3.0) -> dict | None:
        """Report rate over the last few seconds (only while a stick is pushed)."""
        samples = self.recent_samples(seconds)
        return estimate_report_rate([s[0] for s in samples], idle_gap_ms=self.idle_gap_ms, min_intervals=20,
                                    moving=moving_flags(samples))

    def timing_between(self, t0_ns: int, t1_ns: int) -> dict:
        """Logger timing over a test: worst gap and worst per-second p99, summed stalls and skips."""
        # Each stats row covers the second before its t_ns.
        rows = [s for s in list(self.stats_history) if t0_ns < s.get("t_ns", 0) <= t1_ns]
        if not rows:
            return {"worst_gap_ms": None, "p99_gap_ms": None, "stalls": 0, "skipped": 0, "seconds": 0}
        return {"worst_gap_ms": round(max(s["worst_gap_ms"] for s in rows), 2),
                "p99_gap_ms": round(max(s.get("p99_gap_ms", 0) for s in rows), 2),
                "stalls": sum(s["stalls"] for s in rows), "skipped": sum(s.get("skipped", 0) for s in rows),
                "seconds": len(rows)}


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
                before = [s for s in payload if s[0] < self.t_start]
                if before:
                    # Made before start() but still in the pipe: newer than mgr.latest was,
                    # so it is the real starting state.
                    first = (self.t_start,) + tuple(before[-1][1:])
                    if self.samples and self.samples[0][0] == self.t_start:
                        self.samples[0] = first
                    else:
                        self.samples.insert(0, first)
                self.samples.extend(s for s in payload if s[0] >= self.t_start)
            elif kind == "event" and payload.get("kind") in ("disconnected", "logger_stopped", "error"):
                self.dropped = True

    def start(self) -> None:
        # Under the manager's lock, so no batch can slip in between reading `latest`
        # and starting to listen; every sample already delivered is older than t_start.
        with self.mgr._lock:
            self.t_start = time.perf_counter_ns()
            if self.mgr.latest is not None:
                # Re-stamp the current state as the starting sample (it is still true now).
                self.samples.append((self.t_start,) + tuple(self.mgr.latest[1:]))
            self.mgr._listeners.append(self)

    def stop(self) -> list[tuple]:
        self.t_end = time.perf_counter_ns()
        # Give the logger a few flush periods to deliver samples from before t_end.
        time.sleep(0.03)
        self.mgr.remove_listener(self)
        with self._lock:
            return [s for s in self.samples if s[0] <= self.t_end]
