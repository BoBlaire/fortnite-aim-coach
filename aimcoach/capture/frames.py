"""Recorded frames: file format, timing summary and still pictures. Standard library only,
so the main app, the tests and the analysis can use it without the capture packages.

A recording is two files in data/sessions/<folder>/:
  frames.raw  every new image of the crop, back to back, BGR bytes, crop_px x crop_px each
  frames.idx  one FRAME record per image: when Windows presented it, when we got it, and
              AccumulatedFrames (more than 1 = Windows merged frames we never saw)

Both times are QueryPerformanceCounter ticks converted to nanoseconds: the same clock as
time.perf_counter_ns(), which timestamps the controller reports. That is the sync.
"""

from __future__ import annotations

import statistics
import struct
import zlib
from pathlib import Path

FRAME = struct.Struct("<qqI")       # present_ns, got_ns, accumulated
CHANNELS = 3                        # BGR


def frame_bytes(crop_px: int) -> int:
    return crop_px * crop_px * CHANNELS


def pack(records) -> bytes:
    return b"".join(FRAME.pack(*r) for r in records)


def unpack(blob: bytes) -> list[tuple[int, int, int]]:
    return list(FRAME.iter_unpack(blob))


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def _r(x, d=2):
    return None if x is None else round(x, d)


def summarise(records, t_start_ns: int, t_end_ns: int, expected_fps: float, big_gap_ms: float) -> dict:
    """Timing of one recording. records: (present_ns, got_ns, accumulated) in order."""
    seconds = max(1e-9, (t_end_ns - t_start_ns) / 1e9)
    present = [r[0] for r in records]
    gaps = [((b - a) / 1e6, a) for a, b in zip(present, present[1:])]
    # The time before the first frame and after the last one are gaps too. The first frame
    # may be the image already on screen at the start, presented a moment before it.
    if present:
        gaps.insert(0, (max(0, present[0] - t_start_ns) / 1e6, t_start_ns))
        gaps.append(((t_end_ns - present[-1]) / 1e6, present[-1]))
    else:
        gaps.append(((t_end_ns - t_start_ns) / 1e6, t_start_ns))
    gap_ms = [g for g, _ in gaps]
    big = [(g, at) for g, at in gaps if g > big_gap_ms]
    age = [(got - pres) / 1e6 for pres, got, _ in records]
    n = len(records)
    fps = n / seconds
    return {
        "frames": n,
        "fps": _r(fps, 1),
        "expected_fps": expected_fps,
        "missed": sum(a - 1 for _, _, a in records if a > 1),
        "gap_ms": {"median": _r(statistics.median(gap_ms)) if gap_ms else None,
                   "p99": _r(_pct(gap_ms, 0.99)), "max": _r(max(gap_ms, default=None))},
        "big_gap_ms": big_gap_ms,
        "big_gaps": [{"at_s": _r((at - t_start_ns) / 1e9, 2), "ms": _r(g, 1)} for g, at in big[:50]],
        "big_gap_count": len(big),
        "age_ms": {"median": _r(statistics.median(age)) if age else None, "p99": _r(_pct(age, 0.99))},
        # Sync check: a frame can't arrive before Windows presented it, and every frame is
        # inside the recording. Both should always be 0 when the clocks really are one clock.
        "clock_errors": sum(1 for pres, got, _ in records if got < pres),
        "outside": sum(1 for p in present[1:] if p < t_start_ns) + sum(1 for p in present if p > t_end_ns),
    }


def trim_after(records, t_end_ns: int) -> list:
    """Drop the frame or two the recorder caught after the end (they're only ever at the end)."""
    n = len(records)
    while n and records[n - 1][0] > t_end_ns:
        n -= 1
    return list(records[:n])


def capture_warnings(s: dict) -> list[str]:
    """Plain-language problems with a recording's timing (empty when it's clean)."""
    out = []
    if not s["frames"]:
        return ["No frames were recorded. Is the game on the main monitor?"]
    if s["fps"] < 0.8 * s["expected_fps"]:
        out.append(f"Only {s['fps']:g} new frames per second (expected about {s['expected_fps']:g}). "
                   "Check that Fortnite is in Windowed Fullscreen on the main monitor with its frame rate "
                   "limit at your refresh rate, and that nothing else is busy.")
    if s["missed"]:
        out.append(f"Windows merged {s['missed']} frame{'s' if s['missed'] > 1 else ''} that the recorder never saw.")
    if s["big_gap_count"]:
        worst = max(s["big_gaps"], key=lambda g: g["ms"])
        out.append(f"{s['big_gap_count']} gap{'s' if s['big_gap_count'] > 1 else ''} longer than "
                   f"{s['big_gap_ms']:g} ms between frames (longest {worst['ms']:g} ms, at {mmss(worst['at_s'])}).")
    if s["clock_errors"] or s["outside"]:
        out.append(f"{s['clock_errors'] + s['outside']} frame times don't fit the recording; the screen and "
                   "controller timelines may not line up. Please report this.")
    return out


def mmss(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60}:{seconds % 60:02d}"


# -- frames on disk -------------------------------------------------------------------
def read_frame(raw_path: Path, index: int, crop_px: int) -> bytes:
    size = frame_bytes(crop_px)
    with open(raw_path, "rb") as fh:
        fh.seek(index * size)
        data = fh.read(size)
    if len(data) != size:
        raise IndexError(f"frame {index} isn't in {raw_path.name}")
    return data


def write_png(path: Path, bgr: bytes, width: int, height: int) -> None:
    """A plain 8-bit RGB PNG (standard library only)."""
    row = width * CHANNELS
    if len(bgr) != row * height:
        raise ValueError("picture size doesn't match")
    rgb = bytearray(bgr)
    rgb[0::3], rgb[2::3] = bgr[2::3], bgr[0::3]          # BGR -> RGB
    scan = b"".join(b"\x00" + bytes(rgb[y * row:(y + 1) * row]) for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(scan, 6)) + chunk(b"IEND", b""))
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(png)
    tmp.replace(path)


def still_indexes(frame_count: int, keep: int) -> list[int]:
    """Evenly spaced frame numbers for the stills, never the very first or last frame."""
    if frame_count <= 0 or keep <= 0:
        return []
    keep = min(keep, frame_count)
    return sorted({int((i + 0.5) * frame_count / keep) for i in range(keep)})
