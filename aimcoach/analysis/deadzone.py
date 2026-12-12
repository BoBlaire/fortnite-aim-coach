"""Deadzone test: how far each stick sits from centre when nobody holds it, and
where it comes to rest after being flicked and let go.

Input: logger samples (t_ns, packet, buttons, lt, rt, lx, ly, rx, ry).
  rest samples      the controller lying still on a flat surface
  release samples   (optional) the owner flicking each stick to the edge and letting go

XInput only reports changes, so each sample's value holds until the next sample.
Averages are therefore weighted by how long each value lasted, not by count.

Per stick, in % of full deflection (raw / 32767):
  offset   time-weighted mean x and y: where the stick sits at rest
  noise    RMS distance from that mean: how much it wobbles
  peak     time-weighted 99.5th percentile of the distance from centre: the
           largest resting movement, ignoring blips shorter than 0.5% of the test
           (50 ms of a 10 s test). max_pct is the plain largest value, kept for show.
  release  after each flick (stick past 50%, back under 25%), the distance from
           centre 150 ms after it came back, if it wasn't pushed again by then.
           Sticks often stop a little off centre after a flick, which a resting
           test alone never sees.

The test counts as "moved" (not saved) when a button or trigger is pressed, or a
stick sits more than moved_abort_pct from centre for at least 20 ms: a thumb, a
nudge, or a controller that wasn't lying flat.

Recommendation (the owner's rule): the lowest whole % above the larger of the
resting peak and the worst release, plus a small margin, never below start_pct:
  recommended = max(start_pct, ceil(max(peak, worst release) + margin))
This is raw XInput %. Nobody has confirmed that Fortnite's slider uses the same
scale or shape (radial or per axis), so the result is a starting point to check in
game, not a proven setting.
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


TRIGGER_PRESSED = 30      # XINPUT_GAMEPAD_TRIGGER_THRESHOLD: lower values are trigger noise
PEAK_QUANTILE = 0.995
HELD_MS = 20              # a value held this long counts as a real position, not a blip
PUSH_PCT = 50             # a flick goes past this...
BACK_PCT = 25             # ...and comes back under this
SETTLE_MS = 150           # the release position is read this long after it came back
NOTE = ("Measured in raw controller values: a starting point for Fortnite's deadzone slider, not a proven "
        "match, because Fortnite's scale and shape aren't published. Check it in game: set the slider to "
        "this number, let go of the stick, and the view shouldn't move.")


def _weighted_quantile(values: list[float], weights: list[float], q: float) -> float:
    pairs = sorted(zip(values, weights))
    target = q * sum(weights)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= target:
            return v
    return pairs[-1][0]


def stick_stats(samples: list[tuple], weights: list[float], ix: int, iy: int) -> dict:
    xs = [_norm(s[ix]) for s in samples]
    ys = [_norm(s[iy]) for s in samples]
    w_total = sum(weights)
    mx = sum(w * x for w, x in zip(weights, xs)) / w_total
    my = sum(w * y for w, y in zip(weights, ys)) / w_total
    var = sum(w * ((x - mx) ** 2 + (y - my) ** 2) for w, x, y in zip(weights, xs, ys)) / w_total
    radial = [math.hypot(x, y) for x, y in zip(xs, ys)]
    held = [r for r, w in zip(radial, weights) if w >= HELD_MS * 1e6]
    return {
        "peak_pct": round(_weighted_quantile(radial, weights, PEAK_QUANTILE) * 100, 2),
        "max_pct": round(max(radial) * 100, 2),
        "held_max_pct": round(max(held) * 100, 2) if held else 0.0,
        "peak_x_pct": round(max(abs(x) for x in xs) * 100, 2),
        "peak_y_pct": round(max(abs(y) for y in ys) * 100, 2),
        "offset_x_pct": round(mx * 100, 2),
        "offset_y_pct": round(my * 100, 2),
        "noise_pct": round(math.sqrt(var) * 100, 3),
        "all_zero": all(s[ix] == 0 and s[iy] == 0 for s in samples),
    }


def releases(samples: list[tuple], t_end_ns: int, ix: int, iy: int) -> list[float]:
    """Distance from centre (%) SETTLE_MS after each flick came back, per completed release."""
    out: list[float] = []
    pushed = False
    back_at = None            # time the stick came back under BACK_PCT after a push
    for k, s in enumerate(samples):
        r = math.hypot(_norm(s[ix]), _norm(s[iy])) * 100
        if back_at is not None and s[0] >= back_at + SETTLE_MS * 1_000_000:
            # The value in force at back_at + SETTLE_MS is the previous sample's.
            prev = samples[k - 1]
            out.append(round(math.hypot(_norm(prev[ix]), _norm(prev[iy])) * 100, 2))
            back_at = None
        if r >= PUSH_PCT:
            pushed, back_at = True, None
        elif back_at is not None and r >= BACK_PCT:
            back_at = None    # pushed out again before it settled: not a clean release
        elif pushed and r < BACK_PCT:
            pushed, back_at = False, s[0]
    if back_at is not None and t_end_ns >= back_at + SETTLE_MS * 1_000_000:
        last = samples[-1]
        out.append(round(math.hypot(_norm(last[ix]), _norm(last[iy])) * 100, 2))
    return out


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
            moved_abort_pct: float = 12, release_samples: list[tuple] | None = None,
            release_end_ns: int | None = None, min_releases: int = 4) -> dict:
    if not samples:
        raise ValueError("No controller data was recorded.")
    samples = sorted(samples, key=lambda s: s[0])
    weights = _durations(samples, t_end_ns)
    flicked = release_samples is not None
    rel_samples = sorted(release_samples or [], key=lambda s: s[0])
    result = {"reports": len(samples), "duration_s": round((t_end_ns - samples[0][0]) / 1e9, 2),
              "warnings": [], "points": {}, "note": NOTE, "flick_phase": flicked}
    w = result["warnings"]
    for name, (ix, iy) in STICKS.items():
        st = stick_stats(samples, weights, ix, iy)
        rel = releases(rel_samples, release_end_ns or 0, ix, iy) if rel_samples else []
        kept = [r for r in rel if r <= moved_abort_pct]
        if len(kept) < len(rel):
            w.append(f"{len(rel) - len(kept)} of the {name} stick's releases stopped more than "
                     f"{moved_abort_pct:g}% from centre and were left out (a thumb still on it?). If that "
                     "happens every time, the stick needs repair: a deadzone that big would hide small aim.")
        st["releases"] = kept
        st["release_count"] = len(kept)
        st["release_max_pct"] = max(kept) if kept else None
        base = max(st["peak_pct"], st["release_max_pct"] or 0.0)
        st["basis"] = "release" if (st["release_max_pct"] or 0.0) > st["peak_pct"] else "rest"
        st["recommended_pct"] = recommend(base, start_pct, margin_pct)
        st["drift"] = st["recommended_pct"] > start_pct
        result[name] = st
        result["points"][name] = _points(samples, ix, iy)

    reasons = []
    touched = [n for n in STICKS if max(result[n]["held_max_pct"], result[n]["peak_pct"]) > moved_abort_pct]
    if touched:
        far = max(max(result[n]["held_max_pct"], result[n]["peak_pct"]) for n in touched)
        reasons.append(f"the {' and '.join(touched)} stick sat {far:.0f}% from centre, so it was "
                       "probably touched (or a thumb rested on it)")
    if any(s[2] for s in samples):
        reasons.append("a button was pressed")
    if any(s[3] > TRIGGER_PRESSED or s[4] > TRIGGER_PRESSED for s in samples):
        reasons.append("a trigger was pressed")
    result["status"] = "moved" if reasons else "ok"
    if reasons:
        w.append("While it should have been resting, " + "; ".join(reasons)
                 + ". Put the controller down on a flat surface, let go completely and run it again.")

    zero = [n for n in STICKS if result[n]["all_zero"]]
    hidden = ("Real sticks almost always wobble a little, so something (Steam Input, a driver or the "
              "pad's firmware) may already apply a deadzone.")
    if len(zero) == 2:
        w.append("Both sticks read exactly 0 the whole time. " + hidden)
    elif zero:
        w.append(f"The {zero[0]} stick read exactly 0 the whole time. " + hidden)
    if flicked:
        for n in STICKS:
            if result[n]["release_count"] < min_releases:
                w.append(f"Only {result[n]['release_count']} clean release(s) of the {n} stick were found "
                         f"(at least {min_releases} needed), so its number comes mostly from resting. Push it "
                         "all the way to the edge and let go completely each time.")
    if result["status"] == "ok":
        for n in STICKS:
            st = result[n]
            if not st["drift"]:
                continue
            if st["basis"] == "release":
                w.append(f"After a flick the {n} stick stopped up to {st['release_max_pct']:.1f}% from centre, "
                         f"so its deadzone needs to be above {start_pct:g}%.")
            else:
                w.append(f"The {n} stick moved up to {st['peak_pct']:.1f}% from centre while resting: that is "
                         f"drift, so its deadzone needs to be above {start_pct:g}%.")
    return result
