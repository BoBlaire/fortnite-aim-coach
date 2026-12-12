"""Fakes for the Milestone 2 tests: a screen recorder, a connected controller, and a
capture-process target that a real spawned process can import."""

from __future__ import annotations

import os
import threading
import time

from aimcoach.capture import frames as fr
from aimcoach.capture.manager import CaptureError


class FakeCapture:
    """Stands in for CaptureProcess: writes small fake frames at ~fps on a thread."""

    def __init__(self, folder, crop, fail_open=None, fail_after=None, fps=200, warns=()):
        self.folder, self.crop, self.fps = folder, crop, fps
        self.fail_open, self.fail_after = fail_open, fail_after
        self.error = None
        self.warnings = [dict(w) for w in warns]
        self.frames = 0
        self._halt = threading.Event()
        self._t = None

    def open(self):
        if self.fail_open:
            raise CaptureError(self.fail_open)
        return {"width": 3440, "height": 1440, "refresh_hz": 165, "region": (1688, 688, 1752, 752)}

    def _run(self):
        size = fr.frame_bytes(self.crop)
        with open(self.folder / "frames.raw", "wb") as raw, open(self.folder / "frames.idx", "wb") as idx:
            while not self._halt.is_set():
                present = time.perf_counter_ns()
                raw.write(bytes([self.frames % 256]) * size)
                idx.write(fr.FRAME.pack(present, present + 1_000_000, 1))
                self.frames += 1
                if self.fail_after is not None and self.frames >= self.fail_after:
                    self.error = "Screen capture stopped: fake failure."
                    return
                time.sleep(1 / self.fps)

    def start(self):
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def signal_stop(self):
        self._halt.set()

    def stop(self):
        self._halt.set()
        if self._t:
            self._t.join(5)
        if self.error:
            return None
        return {"frames": self.frames, "pointer_only": 0, "cpu_s": 0.05, "grab_ms": {"median": 1.2, "p99": 3.0},
                "warnings": self.warnings}

    def kill(self):
        self._halt.set()


class LiveManager:
    """A connected controller that sends a report every 5 ms (the right stick sweeps)."""

    def __init__(self, device_id: int):
        self._lock = threading.Lock()
        self._listeners = []
        self.state, self.message = "connected", ""
        self.device = {"device_id": device_id, "name": "pad", "display": "pad", "connection": "wireless"}
        self.stats = {"poll_hz": 1000.0}
        self.latest = (time.perf_counter_ns(), 1, 0, 0, 0, 0, 0, 0, 0)
        self._stop = threading.Event()
        self._n = 0
        threading.Thread(target=self._feed, daemon=True).start()

    def _feed(self):
        while not self._stop.is_set():
            self._n += 1
            s = (time.perf_counter_ns(), self._n, 0, 0, 0, 1000, -1000, (self._n * 900) % 30000, 0)
            with self._lock:
                self.latest = s
                ls = list(self._listeners)
            for listener in ls:
                listener("samples", [s])
            time.sleep(0.005)

    def drop(self):
        self.state = "disconnected"
        for listener in list(self._listeners):
            listener("event", {"kind": "disconnected"})

    def close(self):
        self._stop.set()

    def remove_listener(self, fn):
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def snapshot(self):
        return {"state": self.state, "message": self.message, "device": self.device, "stats": {"poll_hz": 1000.0},
                "latest": self.latest, "slots": [], "slot_mode": "auto", "pinned": False}

    def live_rate(self, seconds=3.0):
        return {"median_hz": 133.0}

    def timing_between(self, t0, t1):
        return {"worst_gap_ms": 1.4, "p99_gap_ms": 1.1, "stalls": 0, "skipped": 0, "seconds": round((t1 - t0) / 1e9)}


# -- targets for a real spawned capture process (CaptureProcess(target=...)) -----------
def target_ok(conn, start_evt, stop_evt, out_dir, crop_px):
    conn.send({"kind": "ready", "width": 3440, "height": 1440, "refresh_hz": 165, "region": (0, 0, crop_px, crop_px)})
    start_evt.wait(10)
    n = 0
    while not stop_evt.is_set() and n < 1000:
        n += 1
        time.sleep(0.005)
    conn.send({"kind": "warning", "t_ns": time.perf_counter_ns(), "message": "fake interruption"})
    conn.send({"kind": "done", "frames": n, "pointer_only": 0, "cpu_s": 0.01, "grab_ms": {}, "warnings": []})
    conn.close()


def target_fail_start(conn, start_evt, stop_evt, out_dir, crop_px):
    conn.send({"kind": "error", "message": "Screen capture couldn't start: no screen"})
    conn.close()


def target_dies(conn, start_evt, stop_evt, out_dir, crop_px):
    conn.send({"kind": "ready", "width": 1, "height": 1, "refresh_hz": 60, "region": (0, 0, 1, 1)})
    start_evt.wait(10)
    time.sleep(0.2)
    os._exit(3)            # like a crash: no "done", no "error"
