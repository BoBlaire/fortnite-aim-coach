"""Deadzone test: how far each stick moves while nobody touches it.

Input: logger samples (t_ns, packet, buttons, lt, rt, lx, ly, rx, ry) recorded
while the controller lay still, plus the test's end time.

XInput only reports changes, so each sample's value holds until the next sample.
Averages are therefore weighted by how long each value lasted, not by count.

Per stick, in % of full deflection (raw / 32767):
  offset   time-weighted mean x and y: where the stick sits at rest
  noise    RMS distance from that mean: how much it wobbles
  peak     largest distance from the centre (sqrt(x^2 + y^2)) seen at any moment

Recommendation (the owner's rule): the lowest whole % above the peak plus a
small margin, never below start_pct (5%):
  recommended = max(start_pct, ceil(peak + margin))
Fortnite's deadzone is set in whole %, hence the ceiling.
"""

from __future__ import annotations

import math

STICKS = {"left": (5, 6), "right": (7, 8)}
FULL = 32767.0
MAX_POINTS = 600


def _norm(v: int) -> float:
    return max(-1.0, v / FULL)  # -32768 would be -1.00003


def _durations(samples: list[tuple], t_end_ns: int) -> list[float]:
    ts = [s[0] for s in samples]
    d = [max(0, b - a) for a, b in zip(ts, ts[1:])] + [max(0, t_end_ns - ts[-1])]
    if sum(d) <= 0:
        return [1.0] * len(samples)  # all at one instant: count them equally
    return [float(x) for x in d]


def stick_stats(samples: list[tuple], weights: list[float], ix: int, iy: int) -> dict:
    xs = [_norm(s[ix]) for s in samples]
    ys = [_norm(s[iy]) for s in samples]
    w_total = sum(weights)
    mx = sum(w * x for w, x in zip(weights, xs)) / w_total
    my = sum(w * y for w, y in zip(weights, ys)) / w_total
    var = sum(w * ((x - mx) ** 2 + (y - my) ** 2) for w, x, y in zip(weights, xs, ys)) / w_total
    radial = [math.hypot(x, y) for x, y in zip(xs, ys)]
    return {
        "peak_pct": round(max(radial) * 100, 2),
        "peak_x_pct": round(max(abs(x) for x in xs) * 100, 2),
        "peak_y_pct": round(max(abs(y) for y in ys) * 100, 2),
        "offset_x_pct": round(mx * 100, 2),
        "offset_y_pct": round(my * 100, 2),
        "noise_pct": round(math.sqrt(var) * 100, 3),
        "all_zero": all(s[ix] == 0 and s[iy] == 0 for s in samples),
    }


def recommend(peak_pct: float, start_pct: float = 5, margin_pct: float = 1.0) -> int:
    # Round first so float noise (4.000000001) doesn't push a whole number up a step.
    return int(max(start_pct, math.ceil(round(peak_pct + margin_pct, 6))))


def _points(samples: list[tuple], ix: int, iy: int) -> list[list[float]]:
    """Distinct resting positions for the scatter plot, thinned to MAX_POINTS."""
    seen, pts = set(), []
    for s in samples:
        key = (s[ix], s[iy])
        if key not in seen:
            seen.add(key)
            pts.append([round(_norm(s[ix]) * 100, 3), round(_norm(s[iy]) * 100, 3)])
    if len(pts) > MAX_POINTS:
        step = len(pts) / MAX_POINTS
        pts = [pts[int(i * step)] for i in range(MAX_POINTS)]
    return pts


def analyze(samples: list[tuple], t_end_ns: int, start_pct: float = 5, margin_pct: float = 1.0,
            moved_abort_pct: float = 25) -> dict:
    if not samples:
        raise ValueError("No controller data was recorded.")
    samples = sorted(samples, key=lambda s: s[0])
    weights = _durations(samples, t_end_ns)
    result = {"reports": len(samples), "duration_s": round((t_end_ns - samples[0][0]) / 1e9, 2),
              "warnings": [], "points": {}}
    for name, (ix, iy) in STICKS.items():
        st = stick_stats(samples, weights, ix, iy)
        st["recommended_pct"] = recommend(st["peak_pct"], start_pct, margin_pct)
        st["drift"] = st["recommended_pct"] > start_pct
        result[name] = st
        result["points"][name] = _points(samples, ix, iy)

    moved = [n for n in STICKS if result[n]["peak_pct"] > moved_abort_pct]
    result["status"] = "moved" if moved else "ok"
    w = result["warnings"]
    if moved:
        w.append(f"The {' and '.join(moved)} stick moved {max(result[n]['peak_pct'] for n in moved):.0f}% "
                 "during the test, so it was probably touched. Put the controller down and run it again.")
    if any(s[3] or s[4] for s in samples):
        w.append("A trigger was pressed during the test. Stick values are still fine, but the controller wasn't resting.")
    if any(s[2] for s in samples):
        w.append("A button was pressed during the test.")
    if result["left"]["all_zero"] and result["right"]["all_zero"]:
        w.append("Both sticks read exactly 0 the whole time. Real sticks almost always wobble a little, "
                 "so something (Steam Input, a driver or the pad's firmware) may already apply a deadzone.")
    for n in STICKS:
        if result["status"] == "ok" and result[n]["drift"]:
            w.append(f"The {n} stick moved up to {result[n]['peak_pct']:.1f}% from centre while resting: "
                     f"that is drift, so its deadzone needs to be above {start_pct:g}%.")
    return result
