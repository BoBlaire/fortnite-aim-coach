"""Recorded sessions (Milestone 2): controller reports and a screen crop on one clock.

The session job itself runs in server.App (like the deadzone and rate tests); this module
has the parts that don't need the server: packing, summaries, stills, clean-up, beeps.
"""

from __future__ import annotations

import logging
import re
import shutil
import struct
import threading
import time
from datetime import datetime
from pathlib import Path

from . import db
from .analysis.rates import estimate_report_rate, moving_flags
from .capture import frames as fr

log = logging.getLogger("sessions")

# One controller report: t_ns, packet, buttons, lt, rt, lx, ly, rx, ry (as the logger sends them)
SAMPLE = struct.Struct("<qIHBBhhhh")
FOLDER_RE = re.compile(r"^\d{8}-\d{6}(-\d+)?$")


def pack_samples(samples) -> bytes:
    return b"".join(SAMPLE.pack(*s) for s in samples)


def unpack_samples(blob: bytes) -> list[tuple]:
    return list(SAMPLE.iter_unpack(blob))


def new_folder(sessions_dir: Path, now: float | None = None) -> Path:
    base = datetime.fromtimestamp(now or time.time()).strftime("%Y%m%d-%H%M%S")
    sessions_dir.mkdir(parents=True, exist_ok=True)
    name, n = base, 1
    while (sessions_dir / name).exists():
        n += 1
        name = f"{base}-{n}"
    path = sessions_dir / name
    path.mkdir()
    return path


def space_needed(length_s: float, fps: float, crop_px: int) -> int:
    """Bytes a recording can take (frames at the monitor's rate, plus 20%)."""
    return int(length_s * fps * fr.frame_bytes(crop_px) * 1.2)


def check_space(sessions_dir: Path, length_s: float, fps: float, crop_px: int, spare_gb: float = 5) -> str | None:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    need = space_needed(length_s, fps, crop_px)
    free = shutil.disk_usage(sessions_dir).free
    if free - need < spare_gb * 2**30:
        return (f"Not enough free disk space: a {length_s:g} s recording needs up to {need / 2**30:.1f} GB "
                f"and only {free / 2**30:.1f} GB is free on that drive.")
    return None


def controller_summary(samples, t_start_ns: int, t_end_ns: int, timing: dict, idle_gap_ms: float,
                       poll_hz: float) -> dict:
    """How the controller side of a session went."""
    seconds = max(1e-9, (t_end_ns - t_start_ns) / 1e9)
    rate = None
    if len(samples) > 20:
        rate = estimate_report_rate([s[0] for s in samples], idle_gap_ms, min_intervals=20,
                                    poll_hz=poll_hz, moving=moving_flags(samples))
    return {"reports": len(samples), "seconds": round(seconds, 2),
            "report_hz": rate["median_hz"] if rate else None,
            "rate": rate, "timing": timing or {}}


def controller_warnings(c: dict, dropped: bool) -> list[str]:
    out = []
    if dropped:
        out.append("The controller disconnected during the session, so the recording stopped there.")
    t = c.get("timing") or {}
    if t.get("stalls"):
        out.append(f"The controller logger stalled {t['stalls']} time{'s' if t['stalls'] > 1 else ''} "
                   f"(worst gap {t.get('worst_gap_ms', 0):.1f} ms): the PC was busy.")
    if t.get("skipped"):
        out.append(f"{t['skipped']} controller report{'s' if t['skipped'] > 1 else ''} may have been skipped.")
    if c["reports"] <= 1:
        out.append("The controller sent (almost) nothing: were the sticks used?")
    return out


def make_stills(folder: Path, frame_count: int, crop_px: int, keep: int) -> list[str]:
    """Save a few evenly spaced frames as PNG; they stay after the raw recording is deleted."""
    raw = folder / "frames.raw"
    names = []
    if not raw.exists():
        return names
    stills = folder / "stills"
    stills.mkdir(exist_ok=True)
    for i in fr.still_indexes(frame_count, keep):
        name = f"{i:06d}.png"
        fr.write_png(stills / name, fr.read_frame(raw, i, crop_px), crop_px, crop_px)
        names.append(name)
    return names


def stills_of(folder: Path) -> list[str]:
    d = folder / "stills"
    return sorted(p.name for p in d.glob("*.png")) if d.is_dir() else []


def delete_recording(sessions_dir: Path, folder: str) -> None:
    """Delete only the raw frames (stills, numbers and timings stay)."""
    if not FOLDER_RE.match(folder):
        return
    for name in ("frames.raw", "frames.idx"):
        p = sessions_dir / folder / name
        if p.exists():
            p.unlink()


def delete_folder(sessions_dir: Path, folder: str) -> None:
    if FOLDER_RE.match(folder) and (sessions_dir / folder).is_dir():
        shutil.rmtree(sessions_dir / folder)


def prune_recordings(conn, sessions_dir: Path, keep: int) -> list[int]:
    """Keep the raw frames of the newest `keep` sessions only (until analysis exists)."""
    gone = []
    for row in db.sessions_with_recording(conn)[keep:]:
        delete_recording(sessions_dir, row["folder"])
        db.set_recording_gone(conn, row["id"])
        gone.append(row["id"])
    return gone


def cleanup_orphans(conn, sessions_dir: Path) -> list[str]:
    """Remove session folders with no saved session (left by a crash mid-session)."""
    if not sessions_dir.is_dir():
        return []
    known = db.session_folders(conn)
    removed = []
    for p in sessions_dir.iterdir():
        if p.is_dir() and FOLDER_RE.match(p.name) and p.name not in known:
            shutil.rmtree(p)
            removed.append(p.name)
    if removed:
        log.info("removed %d unsaved session folder(s): %s", len(removed), ", ".join(removed))
    return removed


def timeline(samples, frame_records, t_start_ns: int, t_end_ns: int, buckets: int = 1500) -> dict:
    """Downsampled series for the session chart: per time bucket, the longest frame gap
    and the largest stick tilt (%), both on the shared clock."""
    span = max(1, t_end_ns - t_start_ns)
    n = max(1, min(buckets, int(span / 10_000_000) or 1))          # at most one bucket per 10 ms
    width = span / n
    gap = [None] * n
    left = [0.0] * n
    right = [0.0] * n
    prev = t_start_ns
    for present, _got, _acc in frame_records:
        i = min(n - 1, max(0, int((present - t_start_ns) / width)))
        g = (present - prev) / 1e6
        gap[i] = g if gap[i] is None else max(gap[i], g)
        prev = present

    def tilt(x, y):
        return 100 * min(1.0, (x * x + y * y) ** 0.5 / 32767.0)

    # Largest tilt reported in each bucket; a stick held still sends no reports, so the
    # last known tilt also carries forward through quiet buckets.
    j, cur_l, cur_r = 0, 0.0, 0.0
    for i in range(n):
        left[i], right[i] = cur_l, cur_r
        while j < len(samples) and min(n - 1, max(0, int((samples[j][0] - t_start_ns) / width))) <= i:
            s = samples[j]
            cur_l, cur_r = tilt(s[5], s[6]), tilt(s[7], s[8])
            left[i], right[i] = max(left[i], cur_l), max(right[i], cur_r)
            j += 1
    return {"t": [round(i * width / 1e9, 3) for i in range(n)],
            "gap_ms": [None if g is None else round(g, 2) for g in gap],
            "left": [round(v, 1) for v in left], "right": [round(v, 1) for v in right]}


# -- beeps: a session's only signal while the game is in front -------------------------
def beep(kind: str, enabled: bool = True) -> None:
    """Short tones, played on their own thread (winsound.Beep blocks)."""
    if not enabled:
        return
    tones = {"count": [(880, 120)], "go": [(1320, 160)], "end": [(660, 600)],
             "error": [(330, 180), (330, 180)]}.get(kind, [])

    def play():
        try:
            import winsound
            for f, ms in tones:
                winsound.Beep(f, ms)
        except Exception:  # noqa: BLE001 - a beep is never worth failing over
            pass
    threading.Thread(target=play, name="beep", daemon=True).start()
