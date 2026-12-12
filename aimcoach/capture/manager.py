"""Main-process side of the screen capture: one capture process per session."""

from __future__ import annotations

import logging
import multiprocessing as mp
import threading
from pathlib import Path

from . import worker

log = logging.getLogger("capture")


class CaptureError(Exception):
    pass


class CaptureProcess:
    """open() starts the process and waits until the camera is ready; start() begins
    recording; stop() ends it and returns the summary. `error` is set if the process
    reports a failure (or dies) while recording."""

    def __init__(self, out_dir: Path, crop_px: int, target=worker.run):
        self.out_dir, self.crop_px, self._target = Path(out_dir), crop_px, target
        self.ready: dict | None = None
        self.summary: dict | None = None
        self.error: str | None = None
        self.warnings: list[dict] = []
        self.stats: dict = {}
        self._ready_evt = threading.Event()
        self._done_evt = threading.Event()
        self._proc = None

    def open(self, timeout: float = 20.0) -> dict:
        ctx = mp.get_context("spawn")
        recv, send = ctx.Pipe(duplex=False)
        self._start, self._stop = ctx.Event(), ctx.Event()
        self._proc = ctx.Process(target=self._target, name="aimcoach-capture", daemon=True,
                                 args=(send, self._start, self._stop, str(self.out_dir), self.crop_px))
        self._proc.start()
        send.close()   # the child holds the only send end: recv() ends when it exits
        threading.Thread(target=self._reader, args=(recv,), name="capture-reader", daemon=True).start()
        if not self._ready_evt.wait(timeout):
            self.kill()
            raise CaptureError("The screen recorder didn't start in time.")
        if self.ready is None:
            self.kill()
            raise CaptureError(self.error or "The screen recorder stopped while starting.")
        return self.ready

    def _reader(self, conn) -> None:
        try:
            while True:
                try:
                    msg = conn.recv()
                except (EOFError, OSError):
                    break
                kind = msg.get("kind")
                if kind == "ready":
                    self.ready = msg
                    self._ready_evt.set()
                elif kind == "stats":
                    self.stats = msg
                elif kind == "warning":
                    self.warnings.append(msg)
                    log.warning("capture: %s", msg.get("message"))
                elif kind == "done":
                    self.summary = msg
                    self._done_evt.set()
                elif kind == "error":
                    self.error = msg.get("message") or "The screen recorder failed."
                    log.error("%s\n%s", self.error, msg.get("trace", ""))
        finally:
            if self.summary is None and self.error is None:
                self.error = "The screen recorder stopped unexpectedly."
            self._ready_evt.set()
            self._done_evt.set()

    def start(self) -> None:
        self._start.set()

    def signal_stop(self) -> None:
        """Tell the process to stop now, without waiting (stop() then collects the summary)."""
        if self._proc is not None:
            self._stop.set()

    def stop(self, timeout: float = 15.0) -> dict | None:
        """Stop recording; the summary, or None if the process failed (see `error`)."""
        if self._proc is None:
            return None
        self._stop.set()
        self._done_evt.wait(timeout)
        self._proc.join(5)
        if self._proc.is_alive():
            self.kill()
        return self.summary

    def kill(self) -> None:
        if self._proc is not None and self._proc.is_alive():
            self._proc.terminate()
            self._proc.join(5)
