"""The screen-capture process. It reads a centre crop of the main monitor with DXGI
Desktop Duplication (dxcam) and writes every new image plus its timing to the session
folder. Started fresh for each session, in its own process, so neither the dashboard
nor the 1000 Hz controller logger waits on it.

Passive: it only reads what Windows shows on screen, like a screen recorder. It never
touches the game, its process or its files.

Messages to the main process (dicts on the pipe):
  ready    {width, height, refresh_hz, region}   camera open, waiting for start
  stats    {frames, missed}                      once a second while recording
  warning  {t_ns, message}                       e.g. Windows took screen reading away for a moment
  done     {frames, pointer_only, cpu_s, grab_ms, warnings}
  error    {message}
"""

from __future__ import annotations

import ctypes
import logging
import os
import statistics
import time
import traceback
from ctypes import wintypes
from pathlib import Path

from . import TESTED_DXCAM
from .frames import FRAME, frame_bytes

POINTER_ONLY = "pointer"     # grab() result when only the mouse pointer changed
WARMUP_POLL_S = 0.001        # keep reading while waiting, so the first frame after start is fresh
IDLE_POLL_S = 0.0005         # nothing new on screen yet: try again this soon


# -- the real screen ------------------------------------------------------------------
class _DEVMODEW(ctypes.Structure):
    # Only the fields up to dmDisplayFrequency matter; the rest is padding.
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                ("dmPosition", wintypes.LONG * 2), ("dmDisplayOrientation", wintypes.DWORD),
                ("dmDisplayFixedOutput", wintypes.DWORD), ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short),
                ("dmFormName", wintypes.WCHAR * 32), ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD),
                ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
                ("dmDisplayFrequency", wintypes.DWORD), ("_rest", ctypes.c_byte * 64)]


def primary_mode() -> tuple[int, int, int | None]:
    """The main monitor's real resolution and refresh rate (a read-only Windows query)."""
    dm = _DEVMODEW()
    dm.dmSize = ctypes.sizeof(_DEVMODEW) - 64
    if not ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):   # ENUM_CURRENT_SETTINGS
        raise RuntimeError("couldn't read the main monitor's display mode")
    return int(dm.dmPelsWidth), int(dm.dmPelsHeight), int(dm.dmDisplayFrequency) or None


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.items: list[tuple[int, str]] = []

    def emit(self, record):
        self.items.append((time.perf_counter_ns(), record.getMessage()))


class DxSource:
    """dxcam camera on a centre crop of the main monitor.

    dxcam keeps only a merged timestamp, so a pointer-only update looks like a new frame.
    Swapping a subclass in for its DXGI_OUTDUPL_FRAME_INFO (in this process only) lets us
    read Windows' own LastPresentTime and AccumulatedFrames for each frame. Read-only.
    """

    def __init__(self, crop_px: int):
        from importlib.metadata import version
        v = version("dxcam")
        if v != TESTED_DXCAM:
            raise RuntimeError(f"dxcam {v} is installed, but the app was built and tested with {TESTED_DXCAM}")
        # dxcam's BGR conversion goes multi-threaded (OpenMP) above 128x128 pixels, and those
        # threads spin between frames: on a 480 px crop that took 12 cores, starved the
        # controller logger and halved the frame rate. One thread converts a crop in ~1 ms.
        os.environ["OMP_NUM_THREADS"] = "1"
        os.environ["OMP_WAIT_POLICY"] = "PASSIVE"
        os.environ["DXCAM_NUMPY_PARALLEL_THRESHOLD"] = str(1 << 60)
        import dxcam
        from dxcam.core import dxgi_duplicator as mod
        try:
            from dxcam.processor import _numpy_kernels
            _numpy_kernels.set_parallel_pixels_threshold(1 << 60)
        except ImportError:
            pass
        seen = self._seen = {}

        class Info(mod.DXGI_OUTDUPL_FRAME_INFO):
            def __init__(self, *args, **kw):
                super().__init__(*args, **kw)
                seen["last"] = self

        mod.DXGI_OUTDUPL_FRAME_INFO = Info
        qpf = ctypes.c_int64()
        ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(qpf))
        self._qpf = qpf.value
        self._log = _Collect()
        logging.getLogger("dxcam").addHandler(self._log)
        w, h, self.refresh_hz = primary_mode()
        if crop_px > min(w, h):
            raise RuntimeError(f"the crop ({crop_px} px) is bigger than the monitor ({w}x{h})")
        left, top = (w - crop_px) // 2, (h - crop_px) // 2
        self.width, self.height = w, h
        self.region = (left, top, left + crop_px, top + crop_px)
        self.cam = dxcam.create(region=self.region, output_color="BGR", processor_backend="numpy")

    def grab(self):
        """None (nothing new), POINTER_ONLY, or (buffer, present_ns, accumulated)."""
        frame = self.cam.grab(copy=False)
        if frame is None:
            return None
        info = self._seen.get("last")
        if info is None or not info.LastPresentTime or not info.AccumulatedFrames:
            return POINTER_ONLY
        if not frame.flags.c_contiguous:
            frame = frame.copy()
        # QueryPerformanceCounter ticks -> ns, the same clock as time.perf_counter_ns()
        return frame, int(info.LastPresentTime) * 1_000_000_000 // self._qpf, int(info.AccumulatedFrames)

    def take_warnings(self) -> list[tuple[int, str]]:
        items, self._log.items = self._log.items, []
        return items

    def release(self) -> None:
        self.cam.release()


# -- the loop (tested with a fake source) ---------------------------------------------
def capture_loop(source, start_evt, stop_evt, out_dir: Path, crop_px: int, send,
                 clock=time.perf_counter_ns, sleep=time.sleep) -> dict | None:
    """Wait for start, then write frames until stop. Returns the summary, or None when
    stopped before start (nothing written)."""
    size = frame_bytes(crop_px)
    while not start_evt.is_set():
        if stop_evt.is_set():
            return None
        source.grab()                       # discard: keeps the duplication current
        source.take_warnings()
        sleep(WARMUP_POLL_S)
    frames = pointer_only = missed = 0
    grab_ns: list[int] = []
    warnings: list[tuple[int, str]] = []
    cpu0 = time.process_time()
    next_stats = clock() + 1_000_000_000
    with open(out_dir / "frames.raw", "wb", buffering=8 << 20) as raw, \
            open(out_dir / "frames.idx", "wb", buffering=1 << 16) as idx:
        while not stop_evt.is_set():
            g0 = clock()
            r = source.grab()
            got = clock()
            if r is None:
                sleep(IDLE_POLL_S)
            elif r is POINTER_ONLY:
                pointer_only += 1
            else:
                buf, present_ns, acc = r
                n = memoryview(buf).nbytes
                if n != size:
                    raise RuntimeError(f"a frame had {n} bytes, expected {size}")
                raw.write(buf)
                idx.write(FRAME.pack(present_ns, got, acc))
                frames += 1
                missed += max(0, acc - 1)
                grab_ns.append(got - g0)
            for t, msg in source.take_warnings():
                warnings.append((t, msg))
                send({"kind": "warning", "t_ns": t, "message": msg})
            if got >= next_stats:
                next_stats = got + 1_000_000_000
                send({"kind": "stats", "frames": frames, "missed": missed})
    ms = [g / 1e6 for g in grab_ns]
    return {"frames": frames, "pointer_only": pointer_only, "cpu_s": round(time.process_time() - cpu0, 3),
            "grab_ms": {"median": round(statistics.median(ms), 3) if ms else None,
                        "p99": round(sorted(ms)[int(0.99 * len(ms))], 3) if ms else None},
            "warnings": [{"t_ns": t, "message": m} for t, m in warnings]}


def run(conn, start_evt, stop_evt, out_dir: str, crop_px: int) -> None:
    """Process entry point."""
    try:
        source = DxSource(crop_px)
    except Exception as e:  # noqa: BLE001 - reported to the dashboard
        conn.send({"kind": "error", "message": f"Screen capture couldn't start: {e}"})
        conn.close()
        return
    try:
        conn.send({"kind": "ready", "width": source.width, "height": source.height,
                   "refresh_hz": source.refresh_hz, "region": source.region})
        summary = capture_loop(source, start_evt, stop_evt, Path(out_dir), crop_px, conn.send)
        conn.send({"kind": "done", **(summary or {"frames": 0, "pointer_only": 0, "cpu_s": 0,
                                                  "grab_ms": {}, "warnings": []})})
    except Exception as e:  # noqa: BLE001 - reported to the dashboard
        conn.send({"kind": "error", "message": f"Screen capture stopped: {e}",
                   "trace": traceback.format_exc(limit=8)})
    finally:
        try:
            source.release()
        finally:
            conn.close()
