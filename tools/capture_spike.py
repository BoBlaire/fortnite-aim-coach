"""Capture spike (review Batch 7, Gate 1): can the screen be read fast enough?

A throwaway measuring tool, not part of the app. It reads a centre crop of the
primary monitor with DXGI Desktop Duplication (dxcam) for a while and reports
how many *new* frames arrived per second, how many frames Windows says were
missed, how old each frame was when it reached us, and how much CPU it took.

Passive: it only reads the screen, like a screen recorder. It never touches the
game, its process or its files. **No pictures are kept**: each frame is dropped
as soon as it has been counted; only the numbers are saved.

Run it from the project folder with the project's own Python environment:

    .venv\\Scripts\\python -X utf8 tools\\capture_spike.py --mode fullscreen

--mode is only a label for the report (fullscreen, borderless, desktop...).
It waits --delay seconds (default 10, two beeps) so you can switch to the game,
measures for --seconds (default 60, one long beep at the end), then prints the
report and saves it as JSON in data/spikes/.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import statistics
import sys
import time
import winsound
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATE_FPS = 120   # REVIEW.md Gate 1: at least about 120 new frames/s of a 480 px crop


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
    """The primary monitor's real resolution and refresh rate (read-only Windows query)."""
    dm = _DEVMODEW()
    dm.dmSize = ctypes.sizeof(_DEVMODEW) - 64
    if not ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):   # ENUM_CURRENT_SETTINGS
        raise SystemExit("Couldn't read the primary monitor's display mode.")
    return int(dm.dmPelsWidth), int(dm.dmPelsHeight), int(dm.dmDisplayFrequency) or None


def watch_frame_info():
    """Keep Windows' DXGI_OUTDUPL_FRAME_INFO of the last AcquireNextFrame.

    dxcam reads it but only keeps a merged time, so a pointer-only update looks
    like a new frame. Swapping in a subclass that remembers itself lets us tell
    a new image (LastPresentTime set) from a pointer move. Measuring only.
    """
    from dxcam.core import dxgi_duplicator as mod
    seen = {}

    class Info(mod.DXGI_OUTDUPL_FRAME_INFO):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            seen["last"] = self

    mod.DXGI_OUTDUPL_FRAME_INFO = Info
    return seen


class _Count(logging.Handler):
    """Counts dxcam's warnings (lost access, output changes) instead of printing them."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def summarise(mode, size, seconds, hz, res, frames, pointer_only, polls, wall_s, cpu_s, warnings):
    """frames: (got_ns, present_ns, accumulated, grab_ns) per new image."""
    n = len(frames)
    present = [f[1] for f in frames if f[1] > 0]
    gaps_ms = [(b - a) / 1e6 for a, b in zip(present, present[1:]) if b > a]
    age_ms = [(f[0] - f[1]) / 1e6 for f in frames if f[1] > 0]
    acc = [f[2] for f in frames]
    grab_ms = [f[3] / 1e6 for f in frames]
    fps = n / wall_s if wall_s else 0.0
    r = {
        "mode": mode, "crop_px": size, "seconds": round(wall_s, 2), "monitor": res,
        "refresh_hz": hz, "when": datetime.now().isoformat(timespec="seconds"),
        "new_frames": n, "new_fps": round(fps, 1), "pointer_only_updates": pointer_only, "polls": polls,
        "missed_frames": sum(a - 1 for a in acc if a > 1),
        "frames_with_missed": sum(1 for a in acc if a > 1),
        "frame_gap_ms": {"median": pct(gaps_ms, .5), "p99": pct(gaps_ms, .99), "max": max(gaps_ms, default=None)},
        "frame_age_ms": {"median": pct(age_ms, .5), "p99": pct(age_ms, .99), "max": max(age_ms, default=None)},
        "grab_ms": {"median": pct(grab_ms, .5), "p99": pct(grab_ms, .99)},
        "cpu_pct_of_one_core": round(100 * cpu_s / wall_s, 1) if wall_s else None,
        "warnings": warnings[:20], "warning_count": len(warnings),
        "gate1_fps": GATE_FPS, "gate1_pass": fps >= GATE_FPS,
        "above_refresh": bool(hz) and fps > hz * 1.05,
    }
    for k in ("frame_gap_ms", "frame_age_ms", "grab_ms"):
        r[k] = {a: (round(b, 2) if b is not None else None) for a, b in r[k].items()}
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", required=True, help="label: fullscreen, borderless, desktop ...")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--delay", type=float, default=10)
    ap.add_argument("--size", type=int, default=480, help="square crop, in pixels")
    ap.add_argument("--quiet", action="store_true", help="no beeps")
    a = ap.parse_args(argv)

    import dxcam   # imported here so --help works without it

    seen = watch_frame_info()
    qpf = ctypes.c_int64()
    ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(qpf))
    qpf = qpf.value
    count = _Count()
    logging.getLogger("dxcam").addHandler(count)
    w, h, hz = primary_mode()
    left, top = (w - a.size) // 2, (h - a.size) // 2
    cam = dxcam.create(region=(left, top, left + a.size, top + a.size),
                       output_color="BGRA", processor_backend="numpy")
    print(f"Monitor {w}x{h} at {hz} Hz; centre crop {a.size}x{a.size}. Mode label: {a.mode}.")
    print(f"Switch to the game now. Measuring starts in {a.delay:g} s and runs {a.seconds:g} s.")
    if not a.quiet:
        winsound.Beep(880, 150); winsound.Beep(880, 150)
    time.sleep(a.delay)
    if not a.quiet:
        winsound.Beep(1320, 120)

    frames, polls, pointer_only = [], 0, 0
    for _ in range(50):              # warm-up: the first frame counts everything since capture began
        if cam.grab() is not None:
            break
        time.sleep(0.002)
    t_end = time.perf_counter_ns() + int(a.seconds * 1e9)
    cpu0, wall0 = time.process_time(), time.perf_counter()
    while time.perf_counter_ns() < t_end:
        polls += 1
        g0 = time.perf_counter_ns()
        frame = cam.grab()           # None when nothing on screen changed since the last one
        got = time.perf_counter_ns()
        if frame is not None:
            del frame                # nothing is kept
            info = seen["last"]
            if info.LastPresentTime and info.AccumulatedFrames:
                # QueryPerformanceCounter ticks -> ns, the same clock as perf_counter_ns
                present_ns = int(info.LastPresentTime) * 1_000_000_000 // qpf
                frames.append((got, present_ns, int(info.AccumulatedFrames), got - g0))
            else:
                pointer_only += 1    # only the mouse pointer changed
        else:
            time.sleep(0.0005)
    wall_s, cpu_s = time.perf_counter() - wall0, time.process_time() - cpu0
    cam.release()
    if not a.quiet:
        winsound.Beep(660, 600)

    r = summarise(a.mode, a.size, a.seconds, hz, (w, h), frames, pointer_only, polls, wall_s, cpu_s, count.messages)
    out_dir = ROOT / "data" / "spikes"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"capture-{a.mode}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(r, indent=2), encoding="utf-8")

    print(f"\nNew frames: {r['new_frames']} in {r['seconds']} s = {r['new_fps']} per second "
          f"(monitor {hz} Hz; Gate 1 wants about {GATE_FPS}: {'PASS' if r['gate1_pass'] else 'NOT MET'})")
    if r["above_refresh"]:
        print(f"  (More than the monitor's {hz} Hz: Windows was updating the desktop faster than this monitor shows it,"
              " maybe for another display. In a game, the game's own frame rate is the limit.)")
    print(f"Pointer-only updates (not counted as frames): {r['pointer_only_updates']}")
    print(f"Missed (Windows' AccumulatedFrames > 1): {r['missed_frames']} frames, in {r['frames_with_missed']} grabs")
    print(f"Gap between frames, ms: median {r['frame_gap_ms']['median']}, p99 {r['frame_gap_ms']['p99']}, max {r['frame_gap_ms']['max']}")
    print(f"Frame age when read, ms: median {r['frame_age_ms']['median']}, p99 {r['frame_age_ms']['p99']}")
    print(f"Copying one crop, ms: median {r['grab_ms']['median']}, p99 {r['grab_ms']['p99']}")
    print(f"CPU: {r['cpu_pct_of_one_core']}% of one core")
    if r["warning_count"]:
        print(f"dxcam warnings ({r['warning_count']}): {r['warnings'][0]}")
    print(f"Saved {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
