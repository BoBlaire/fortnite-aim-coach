"""Milestone 3 calibration: how fast the camera turns for each right-stick tilt (needs numpy).

The owner stands still, and the training dummies stand still in the world, so when the
dummy slides across the screen, it's the camera turning. Matching that slide against the
right stick gives:
  - delay_ms: how long after a stick movement the screen shows it (input to screen);
  - curve: median turn speed (screen px per second, horizontal) for each 5% of stick tilt;
  - starts_at_pct: the smallest tilt that turns the camera at all. That is the pad's own
    deadzone and Fortnite's deadzone together, which the deadzone test can't see when the
    pad trims small values itself (the G7 Pro does);
  - smallest_tilt_pct: the smallest right-stick value the pad sent all session. A pad with
    its own deadzone jumps from 0 to about this value.

This only works when the targets stand still. Before measuring, it checks: in the moments
after the right stick comes to rest, the camera must stop within the delay. If the target
keeps sliding (the owner's aim map 2653-4796-4758 has walking dummies: about 600 px/s,
measured 2026-12-21), it refuses instead of drawing a wrong curve.

Only moments with the left stick at rest count (moving the character also slides the
dummy). Hip-fire and aimed-in (left trigger) turning are measured separately: aiming in
zooms the camera and Fortnite has its own aimed-in look speed. Speeds are in screen pixels at the owner's resolution, so they compare runs on the
same monitor and FOV; they aren't angles, because Fortnite's FOV isn't published.
"""

from __future__ import annotations

import numpy as np

from .targets import SEEN

STICK = 32767.0
LX, LY, RX, RY = 5, 6, 7, 8          # columns of a session sample (see aimcoach/sessions.py)


def velocities(boxes: np.ndarray, flag: np.ndarray, times_ns: np.ndarray, half: int = 2,
               max_span_ms: float = 60.0) -> tuple[np.ndarray, np.ndarray]:
    """Horizontal speed of the target's centre (px/s), from a straight-line fit over
    2*half+1 frames that all saw the target. Returns (frame indexes, speeds)."""
    n = len(flag)
    if n < 2 * half + 1:
        return np.zeros(0, int), np.zeros(0)
    t = np.asarray(times_ns, np.int64)
    cx = (boxes[:, 0] + boxes[:, 2]) / 2.0
    hgt = boxes[:, 3] - boxes[:, 1] + 1
    ok = flag == SEEN
    idx, out = [], []
    for i in range(half, n - half):
        w = slice(i - half, i + half + 1)
        if not ok[w].all():
            continue
        tw = (t[w] - t[i]) / 1e9
        if (tw[-1] - tw[0]) * 1000 > max_span_ms:
            continue
        xw = cx[w]
        if np.abs(np.diff(xw)).max() > 0.5 * hgt[i]:        # a respawn jump, not a turn
            continue
        tt = tw - tw.mean()
        idx.append(i)
        out.append(float((tt * (xw - xw.mean())).sum() / (tt * tt).sum()))
    return np.array(idx, int), np.array(out)


def stick_at(samples: np.ndarray, t_ns: np.ndarray, col: int) -> np.ndarray:
    """The stick value (-1..1) from the last report at or before each time."""
    st = samples[:, 0]
    k = np.searchsorted(st, t_ns, side="right") - 1
    v = samples[np.clip(k, 0, len(st) - 1), col] / STICK
    return np.where(k >= 0, v, 0.0)


def rest_speed(v_times: np.ndarray, v: np.ndarray, samples: np.ndarray, after_ms: int = 100,
               min_rest_ms: int = 200) -> tuple[float | None, int]:
    """Median target speed from `after_ms` into each pause of the right stick (at least
    `min_rest_ms` long) to its end. With still targets that is only measuring noise: the
    camera has stopped by then. Returns (speed px/s or None, number of pauses used)."""
    st = samples[:, 0]
    rest = np.hypot(samples[:, RX], samples[:, RY]) == 0
    edges = np.diff(rest.astype(np.int8))
    begins = np.nonzero(edges == 1)[0] + 1
    ends = np.nonzero(edges == -1)[0] + 1
    speeds = []
    for b0 in begins:
        later = ends[ends > b0]
        t1 = st[later[0]] if len(later) else st[-1]
        t0 = st[b0] + after_ms * 1_000_000
        if (t1 - st[b0]) / 1e6 < min_rest_ms:
            continue
        sel = (v_times >= t0) & (v_times < t1)
        if sel.sum() >= 5:
            speeds.append(float(np.median(np.abs(v[sel]))))
    return (float(np.median(speeds)) if speeds else None), len(speeds)


def _curve(x: np.ndarray, y: np.ndarray, v: np.ndarray, sign: float, noise: float | None,
           bin_pct: int, min_points: int) -> dict | None:
    speed = v * sign * np.sign(x)                   # positive = turning the way the stick points
    flat = np.abs(y) < 0.15                         # mostly horizontal stick
    tilt = np.abs(x) * 100
    curve = []
    for lo in range(0, 100, bin_pct):
        sel = flat & (tilt > lo) & (tilt <= lo + bin_pct)
        if sel.sum() >= min_points:
            curve.append({"pct": lo + bin_pct / 2, "speed": round(float(np.median(speed[sel])), 1),
                          "n": int(sel.sum())})
    if not curve:
        return None
    top = max(c["speed"] for c in curve)
    floor = max(0.05 * top, noise or 0.0)
    starts = next((c["pct"] - bin_pct / 2 for c in curve if c["speed"] > floor), None)
    full = [c["speed"] for c in curve if c["pct"] >= 90]
    return {"curve": curve, "starts_at_pct": starts,
            "full_speed": round(float(np.median(full)), 0) if full else None, "points": int(flat.sum())}


def measure(boxes: np.ndarray, flag: np.ndarray, times_ns, samples, max_delay_ms: int = 150,
            bin_pct: int = 5, min_points: int = 15, still_limit: float = 120.0) -> dict:
    """The turn-rate calibration of one session. samples: rows as in sessions.SAMPLE."""
    times = np.asarray(times_ns, np.int64)
    s = np.asarray(samples, np.int64)
    out = {"ok": False, "points": 0, "delay_ms": None, "hip": None, "aimed": None,
           "smallest_tilt_pct": None, "target_rest_speed": None, "note": ""}
    if len(s):
        r = np.hypot(s[:, RX], s[:, RY]) / STICK
        nz = r[r > 0]
        out["smallest_tilt_pct"] = round(float(nz.min()) * 100, 2) if len(nz) else None
    idx, v = velocities(boxes, flag, times)
    if len(idx) < 200 or not len(s):
        out["note"] = "Too few moments with the target in view to measure the turn rate."
        return out
    t = times[idx]
    still_speed, pauses = rest_speed(t, v, s)
    out["target_rest_speed"] = None if still_speed is None else round(still_speed, 0)
    if pauses < 5:
        out["note"] = ("The right stick was almost never left at rest, so there was no way to check that "
                       "the targets stand still; the turn rate wasn't measured.")
        return out
    if still_speed > still_limit:
        out["note"] = (f"The targets move by themselves (about {still_speed:.0f} px/s on screen while your "
                       "stick rests), so their movement isn't only your camera turning. The turn rate needs "
                       "a recording with targets or objects that stand still.")
        return out
    left = np.hypot(stick_at(s, t, LX), stick_at(s, t, LY))
    keep = left < 0.15
    t, v = t[keep], v[keep]
    if len(v) < 200:
        out["note"] = "The character was moving most of the time (left stick), so the turn rate can't be measured."
        return out
    best = (0.0, 0)
    for lag in range(0, max_delay_ms + 1, 2):       # the delay: where the stick best explains the slide
        x = stick_at(s, t - lag * 1_000_000, RX)
        if x.std() == 0:
            continue
        c = float(np.corrcoef(x, v)[0, 1])
        if abs(c) > abs(best[0]):
            best = (c, lag)
    corr, lag = best
    if abs(corr) < 0.5:
        out["note"] = (f"The stick and the target's movement don't line up well (correlation {corr:.2f}), "
                       "so the turn rate wasn't measured.")
        return out
    sign = float(np.sign(corr))
    shifted = t - lag * 1_000_000
    x, y = stick_at(s, shifted, RX), stick_at(s, shifted, RY)
    aimed = stick_at(s, shifted, 3) * STICK / 255 >= 0.25      # left trigger past 25%: aimed in
    rest = (x == 0) & (y == 0)
    noise = float(np.percentile(np.abs(v[rest]), 90)) if rest.sum() >= 20 else None
    for name, sel in (("hip", ~aimed), ("aimed", aimed)):
        if sel.sum() >= 200:
            out[name] = _curve(x[sel], y[sel], v[sel], sign, noise, bin_pct, min_points)
    out.update(ok=bool(out["hip"] or out["aimed"]), points=int(len(v)), delay_ms=lag,
               correlation=round(corr, 2), rest_noise=None if noise is None else round(noise, 1),
               note="Screen pixels per second, horizontal, at your resolution: compare runs on the same "
                    "monitor and settings.")
    return out
