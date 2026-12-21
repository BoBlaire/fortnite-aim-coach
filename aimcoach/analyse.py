"""Milestone 3: analyse one recorded session.

Reads the raw frames once, finds the target in each (analysis/targets.py), cleans the track
over the whole recording, tries the turn-rate calibration (analysis/turn.py), and writes
the "is this right?" check frames for the owner. Results go to the database (table
analyses); the raw frames stay until the owner's check says the boxes are right.

numpy comes from the project's .venv. Without it the rest of the app still works and this
says so, the same way sessions do.
"""

from __future__ import annotations

import logging
import shutil
import struct
import time
from pathlib import Path

from . import db, profiles, sessions
from .capture import frames as fr

log = logging.getLogger("analyse")

CHUNK = 64                      # frames read at a time (about 44 MB at 480 px)
SEEN_BOX = (0, 220, 0)          # BGR: green box = target found in this frame
FILLED_BOX = (0, 200, 255)      # BGR: yellow box = filled in between two found frames


# Per frame: box x0, y0, x1, y1 (crop px) and a flag (0 none, 1 seen, 2 filled). The same
# layout as analysis/targets.py TRACK, repeated here so the results page needs no numpy.
TRACK = struct.Struct("<hhhhB")


class AnalysisError(Exception):
    pass


def available() -> tuple[bool, str]:
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False, ("Analysis needs numpy from the project's .venv. Start the app with aim.cmd, which uses "
                       ".venv when it exists (README, Setup).")
    return True, ""


def check_indexes(frame_count: int, k: int, seed: int) -> list[int]:
    """k random frame numbers (the same ones every time for a session)."""
    import numpy as np
    if frame_count <= 0:
        return []
    rng = np.random.default_rng(seed)
    return sorted(int(i) for i in rng.choice(frame_count, min(k, frame_count), replace=False))


def check_dir(folder: Path) -> Path:
    return folder / "check"


def check_names(folder: Path) -> list[str]:
    d = check_dir(folder)
    return sorted(p.name for p in d.glob("[0-9]" * 6 + ".png")) if d.is_dir() else []


def aimed_at(samples, times_ns):
    """Per frame: was the left trigger past 25% (aiming in)? From the last report before it."""
    import numpy as np
    if not len(samples):
        return np.zeros(len(times_ns), bool)
    k = np.searchsorted(samples[:, 0], times_ns, side="right") - 1
    return (k >= 0) & (samples[np.clip(k, 0, None), 3] >= 64)


def run(conn, cfg, session_id: int, progress=lambda pct: None, cancelled=lambda: False) -> dict:
    """Analyse one session; returns the summary that is also saved."""
    import numpy as np

    from .analysis import targets, turn

    s = db.get_session(conn, session_id, with_data=True)
    if s is None:
        raise AnalysisError("No such session.")
    folder = cfg.sessions_dir / s["folder"]
    raw = folder / "frames.raw"
    if not s["recording"] or not raw.is_file():
        raise AnalysisError("This session's raw frames are gone, so it can't be analysed.")
    data = s.get("data") or {}
    records = fr.unpack(data.get("frames") or b"")
    crop = int(s["crop_px"])
    size = fr.frame_bytes(crop)
    n = min(len(records), raw.stat().st_size // size)
    if n == 0:
        raise AnalysisError("The recording has no frames.")
    times = np.array([r[0] for r in records[:n]], np.int64)
    a_cfg = cfg.raw["analysis"]

    started = time.perf_counter()
    boxes: list = []
    with open(raw, "rb") as fh:
        while len(boxes) < n:
            if cancelled():
                raise AnalysisError("cancelled")
            want = min(CHUNK, n - len(boxes))
            buf = fh.read(size * want)
            got = len(buf) // size
            if got == 0:
                break
            arr = np.frombuffer(buf[:got * size], np.uint8).reshape(got, crop, crop, 3)
            boxes += [targets.find_target(f) for f in arr]
            progress(len(boxes) / n)
    n = len(boxes)
    seconds = time.perf_counter() - started
    samples = np.array(sessions.unpack_samples(data.get("samples") or b""), np.int64).reshape(-1, 9)
    aimed = aimed_at(samples, times[:n])
    b, flag = targets.clean_track(boxes, times[:n], fill_ms=float(a_cfg["fill_gaps_ms"]), aimed=aimed)
    turn_result = turn.measure(b, flag, times[:n], samples)

    # The owner's check: random frames with their boxes drawn on.
    cdir = check_dir(folder)
    if cdir.exists():
        shutil.rmtree(cdir)
    cdir.mkdir()
    picks = check_indexes(n, int(a_cfg["check_frames"]), session_id)
    with open(raw, "rb") as fh:
        for i in picks:
            fh.seek(i * size)
            f = np.frombuffer(fh.read(size), np.uint8).reshape(crop, crop, 3)
            if flag[i]:
                f = targets.draw_box(f, b[i], SEEN_BOX if flag[i] == targets.SEEN else FILLED_BOX)
            fr.write_png(cdir / f"{i:06d}.png", f.tobytes(), crop, crop)

    seen, filled = int((flag == targets.SEEN).sum()), int((flag == targets.FILLED).sum())
    heights = b[flag > 0, 3] - b[flag > 0, 1] + 1
    row = {"version": targets.VERSION, "created_at": time.time(), "frames": n,
           "seen_pct": round(100 * seen / n, 1), "filled_pct": round(100 * filled / n, 1)}
    details = {
        "seen": seen, "filled": filled, "none": n - seen - filled,
        "target_height_px": {"median": float(np.median(heights)), "p5": float(np.percentile(heights, 5)),
                             "p95": float(np.percentile(heights, 95))} if len(heights) else None,
        "ms_per_frame": round(1000 * seconds / max(1, n), 2),
        "aimed_pct": round(100 * float(aimed.mean()), 1),
        "turn": turn_result,
        "check": {"frames": [f"{i:06d}.png" for i in picks], "wrong": []},
        "params": targets.DEFAULTS, "fill_gaps_ms": float(a_cfg["fill_gaps_ms"]),
    }
    db.save_analysis(conn, session_id, row, details, targets.pack_track(b, flag))
    log.info("session %s analysed: %s frames, %.1f%% seen, %.1f%% filled, %.1f s",
             session_id, n, row["seen_pct"], row["filled_pct"], seconds)
    m = score(conn, session_id)
    return {**row, "session_id": session_id, "turn_ok": turn_result["ok"], "score": m.get("score")}


def score(conn, session_id: int) -> dict:
    """Milestone 4: the aim metrics from the saved target track and controller reports (no raw
    frames needed), saved to the scores table. Returns the metrics."""
    import numpy as np

    from .analysis import metrics, targets

    a = db.get_analysis(conn, session_id, with_targets=True)
    s = db.get_session(conn, session_id, with_data=True)
    if a is None or s is None:
        raise AnalysisError("This session hasn't been analysed.")
    data = s.get("data") or {}
    b, flag = targets.unpack_track(a["targets"])
    times = np.array([r[0] for r in fr.unpack(data.get("frames") or b"")][:len(flag)], np.int64)
    samples = np.array(sessions.unpack_samples(data.get("samples") or b""), np.int64).reshape(-1, 9)
    t0 = data.get("t_start_ns")
    t_end = t0 + int(s["length_s"] * 1e9) if t0 is not None else None
    pv = profiles.version(conn, s["profile_version_id"]) if s.get("profile_version_id") else None
    m = metrics.compute(b[:len(times)], flag[:len(times)], times, samples, int(s["crop_px"]), t0, t_end,
                        settings=pv["settings"] if pv else None)
    db.save_score(conn, session_id, metrics.VERSION, a["version"], m, s.get("profile_version_id"))
    return m


def score_outdated(conn) -> list[int]:
    """Score every analysed session whose score is missing or from older definitions."""
    from .analysis import metrics
    done = []
    for sid in db.scores_to_make(conn, metrics.VERSION):
        try:
            score(conn, sid)
            done.append(sid)
        except Exception:  # noqa: BLE001 - one bad session doesn't stop the rest
            log.exception("scoring session %s failed", sid)
    return done


def save_check(conn, cfg, session_id: int, wrong: list, delete_video: bool) -> dict:
    """Store the owner's check. With nothing marked wrong (and the setting on), the raw frames
    have done their job and are deleted; otherwise they stay so the detector can be improved
    and the session analysed again."""
    a = db.get_analysis(conn, session_id)
    s = db.get_session(conn, session_id)
    if a is None or s is None:
        raise AnalysisError("This session hasn't been analysed.")
    shown = a["details"].get("check", {}).get("frames", [])
    bad = sorted({w for w in wrong if isinstance(w, str)})
    if any(w not in shown for w in bad):
        raise AnalysisError("Those frames aren't in this session's check.")
    db.set_check(conn, session_id, len(shown), bad, time.time())
    deleted = False
    if not bad and delete_video and s["recording"]:
        sessions.delete_recording(cfg.sessions_dir, s["folder"])
        db.set_recording_gone(conn, session_id)
        deleted = True
    return {"ok": True, "wrong": len(bad), "total": len(shown), "deleted": deleted}


def offsets(blob: bytes, records, t_start_ns: int, t_end_ns: int, crop_px: int, buckets: int = 1500) -> dict:
    """Where the target's centre was relative to the crosshair (the middle of the crop), per
    time bucket: px right (+) / left (-) and below (+) / above (-), and the horizontal distance
    in the target's own widths (dist_w). None where no target."""
    rows = list(TRACK.iter_unpack(blob))
    span = max(1, t_end_ns - t_start_ns)
    sums: dict[int, list] = {}
    half = crop_px / 2
    for (x0, y0, x1, y1, flag), rec in zip(rows, records):
        if not flag:
            continue
        k = min(buckets - 1, max(0, (rec[0] - t_start_ns) * buckets // span))
        e = sums.setdefault(k, [0.0, 0.0, 0, 0.0])
        e[0] += (x0 + x1) / 2 - half
        e[1] += (y0 + y1) / 2 - half
        e[2] += 1
        e[3] += abs((x0 + x1) / 2 - half) / max(1, x1 - x0 + 1)
    t, dx, dy, dist = [], [], [], []
    for k in range(buckets):
        t.append(round(k * span / buckets / 1e9, 3))
        e = sums.get(k)
        dx.append(None if e is None else round(e[0] / e[2], 1))
        dy.append(None if e is None else round(e[1] / e[2], 1))
        dist.append(None if e is None else round(e[3] / e[2], 2))
    return {"t": t, "dx": dx, "dy": dy, "dist_w": dist}

