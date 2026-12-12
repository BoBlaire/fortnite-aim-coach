"""Controller report rate ("polling rate") from report timestamps.

XInput only gives us a new packet when the state changes, so a pad lying still
sends nothing and the gaps say nothing about its rate. We therefore only use
gaps shorter than idle_gap_ms (the sticks were moving) and take the median gap:

    rate_hz = 1e9 / median(gap_ns)

The 10th-percentile gap gives the fastest steady rate seen ("fast_hz"). Gaps are
measured by a loop polling at poll_hz, so a pad faster than about poll_hz / 2
reads as "at least" that fast; the result says so.

A stick resting off centre still wobbles and sends reports, but only when the value
changes, which can be every second report or less: that would read as half the
rate. Pass moving= (one flag per timestamp) to use only gaps between two reports
where a stick was clearly pushed (see moving_flags).
"""

from __future__ import annotations

import math

MOVING_PCT = 15     # a stick past this is being pushed, not resting


def _percentile(sorted_vals: list[float], q: float) -> float:
    """Linear-interpolated percentile of an already sorted list, q in [0, 1]."""
    if not sorted_vals:
        raise ValueError("empty")
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def moving_flags(samples: list[tuple], pct: float = MOVING_PCT) -> list[bool]:
    """For logger samples: True where either stick is pushed past pct of full tilt."""
    lim = pct / 100 * 32767
    return [math.hypot(s[5], s[6]) > lim or math.hypot(s[7], s[8]) > lim for s in samples]


def estimate_report_rate(ts_ns: list[int], idle_gap_ms: float = 40, min_intervals: int = 20,
                         poll_hz: float | None = None, moving: list[bool] | None = None) -> dict | None:
    pairs = sorted(zip(ts_ns, moving if moving is not None else [True] * len(ts_ns)))
    idle = idle_gap_ms * 1e6
    ts = [t for t, _ in pairs]
    gaps = sorted(b - a for (a, ma), (b, mb) in zip(pairs, pairs[1:]) if ma and mb and 0 < b - a <= idle)
    if len(gaps) < min_intervals:
        return None
    median_gap = _percentile(gaps, 0.5)
    fast_gap = _percentile(gaps, 0.1)
    median_hz = 1e9 / median_gap
    out = {
        "median_hz": round(median_hz, 1),
        "fast_hz": round(1e9 / fast_gap, 1),
        "median_gap_ms": round(median_gap / 1e6, 3),
        "reports": len(ts),
        "intervals": len(gaps),
        "active_s": round(sum(gaps) / 1e9, 2),
        "at_least": False,
    }
    if poll_hz and median_hz > poll_hz / 2:
        out["at_least"] = True  # the poll loop can't resolve gaps this short reliably
    return out
