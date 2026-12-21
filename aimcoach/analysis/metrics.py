"""Milestone 4: aim metrics and the session score (needs numpy).

Built from the target track (analysis/targets.py: the dummy's box in every frame) and the
controller reports, so a session can be scored again whenever these definitions improve,
even after its raw frames are deleted.

The owner's aim map (2653-4796-4758) is a tracking drill: the dummies walk and can't be
killed (damage climbs to 800+ on one), and the owner aims in and fires almost all the time.
So the score is about staying on a moving target. The flick metrics from the review's
borrow list apply to re-finding a target after losing it.

The crosshair is the middle of the crop (it never moves on screen). "On target" means the
crosshair point is inside the target's box. The box is the detector's, which follows the
body's tall core: a fair yardstick between sessions on the same map, not an exact hitbox.

Definitions (times are frame-time weighted; one frame counts at most 50 ms, so a stall
or a pause doesn't weigh more than it showed):
  score            time on target as a share of the whole session. Losing the target
                   (it leaves the 480 px crop) costs too.
  on_in_view       time on target while a target is in view.
  miss_widths      how far the target's centre is from the crosshair, horizontally, in
                   target widths (median while in view). bias: the signed median; + means
                   the crosshair sits left of the target's centre.
  miss_mean, miss_p95  the average and the worst (95th percentile; the single worst frame is
                   noise) horizontal miss in target widths, while in view.
  jitter           shakiness around the target: how much the horizontal error wobbles around
                   its own 100 ms average, while within 1.5 widths of the target (RMS, % of a
                   target width). Moving targets and smooth tracking barely raise it; fast
                   small back-and-forth does.
  aim_height       where on the body the crosshair is (0 top of the box, 1 the feet), while
                   it's horizontally on the target.
  crossings        passing through the target: from more than half a width on one side to
                   more than half a width on the other within 250 ms (counted at most once
                   per 100 ms; one-frame box jumps are removed before), per minute in view.
  re-finds         every time a target comes into view with the crosshair not on it:
    first_on_ms    time until the crosshair first touches it;
    settle_ms      time until the crosshair touches it and stays on for 150 ms (the settle
                   rule of Fradet, Lee & Dounskaia 2008, review B1; its "under 5% of peak
                   speed" part is left out, because the targets keep moving);
    overshoot      after the first touch, it passed to the other side by more than half
                   a width before settling (review B4);
    undershoot     before the first touch, the approach stalled short of the target: its
                   closing speed fell under 20% of its peak for 50 ms or more while still more
                   than half a width away, then it moved on (the spec's "stops short, then
                   nudges forward");
    corrections    turns in the error's direction of travel before settling: reversals of
                   its speed (Meyer et al. 1988 via Fradet 2008, review B2), counted only
                   above a noise floor;
    path           the error's travelled path divided by the starting error (1 = straight;
                   the "path efficiency" of review B4, here on screen px);
    throughput     review B3, approximate: We = 4.133 x SD of where it settled, IDe =
                   log2(D / We + 1), TP = IDe / MT (Ramcharitar & Teather 2017; ISO 9241-9).
                   Only with 10 or more settled re-finds; aim-map re-finds don't come in fixed
                   distances and sizes, so it's a rough number for comparing sessions.
  stick            the right stick's tilt while a target is in view, the share of that time
                   at full tilt (95%+; a lot of it hints the look speed is too low), and its
                   left/right reversals per second (beyond 15% tilt).
  settings         with the session's profile: the share of right-stick movement (tilt above
                   0) within the Tweak Zone, and below the game's right-stick dead zone (input
                   the game ignores). Approximate: the raw tilt is compared with the slider
                   values, and Fortnite doesn't publish the exact shape of either.
  not measured     reaction time (target appears -> stick starts moving): the owner's right
                   stick is almost never at rest when a target comes into view, so there is no
                   start to time. Drift at rest: the deadzone test measures it.
"""

from __future__ import annotations

import numpy as np

from .targets import despike

VERSION = 2
STICK = 32767.0
RX, RY, LT = 7, 8, 3              # columns of a session sample (aimcoach/sessions.py SAMPLE)
MAX_FRAME_S = 0.05
REFIND_WINDOW_S = 1.5
SETTLE_S = 0.15


def _r(x, d=1):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), d)


def _med(a, d=1):
    return _r(float(np.median(a)), d) if len(a) else None


def frame_weights(times_ns: np.ndarray, t_end_ns: int | None = None) -> np.ndarray:
    """How long each frame was on screen (s), capped at MAX_FRAME_S."""
    t = np.asarray(times_ns, np.int64)
    if len(t) == 0:
        return np.zeros(0)
    nxt = np.append(t[1:], t_end_ns if t_end_ns is not None and t_end_ns > t[-1] else t[-1] + (
        int(np.median(np.diff(t))) if len(t) > 1 else 0))
    return np.clip((nxt - t) / 1e9, 0, MAX_FRAME_S)


def stick_at(samples: np.ndarray, t_ns: np.ndarray, col: int) -> np.ndarray:
    if not len(samples):
        return np.zeros(len(t_ns))
    k = np.searchsorted(samples[:, 0], t_ns, side="right") - 1
    return np.where(k >= 0, samples[np.clip(k, 0, None), col], 0).astype(float)


def crossings(ex: np.ndarray, vis: np.ndarray, t: np.ndarray) -> int:
    big = np.nonzero(vis & (np.abs(ex) > 0.5))[0]
    count, last = 0, None
    for a, b in zip(big, big[1:]):
        if np.sign(ex[a]) == np.sign(ex[b]) or (t[b] - t[a]) / 1e9 >= 0.25 or not vis[a:b + 1].all():
            continue
        if last is None or (t[b] - last) / 1e9 > 0.1:
            count += 1
            last = t[b]
    return count


def refinds(ex: np.ndarray, expx: np.ndarray, on: np.ndarray, vis: np.ndarray, t: np.ndarray) -> list[dict]:
    """One entry per target coming into view with the crosshair off it."""
    starts = np.nonzero(vis & ~np.r_[False, vis[:-1]])[0]
    out = []
    for s0 in starts:
        if s0 == 0 or on[s0]:
            continue
        end = s0
        while end + 1 < len(vis) and vis[end + 1] and (t[end + 1] - t[s0]) / 1e9 <= REFIND_WINDOW_S:
            end += 1
        seg = slice(s0, end + 1)
        ts = (t[seg] - t[s0]) / 1e9
        e, ep, o = ex[seg], expx[seg], on[seg]
        item = {"t_s": None, "start_widths": _r(abs(e[0]), 2), "start_px": _r(abs(ep[0]), 0),
                "first_on_ms": None, "settle_ms": None, "overshoot": False, "undershoot": False,
                "corrections": 0, "path": None, "end_px": None}
        hits = np.nonzero(o)[0]
        if len(hits):
            item["first_on_ms"] = _r(ts[hits[0]] * 1000, 0)
            item["undershoot"] = stalled(np.abs(ep[:hits[0] + 1]), ts[:hits[0] + 1], np.abs(ep[0] / e[0]) if e[0] else 0)
        settle = None
        for k in hits:                                  # on, and stays on for SETTLE_S
            stay = np.nonzero(ts >= ts[k] + SETTLE_S)[0]
            if len(stay) and o[k:stay[0] + 1].all():
                settle = k
                break
        last = settle if settle is not None else len(e) - 1
        if len(hits):
            side0 = np.sign(e[0])
            after = e[hits[0]:last + 1]
            item["overshoot"] = bool(((np.sign(after) == -side0) & (np.abs(after) > 0.5)).any())
        v = np.diff(ep[:last + 1])
        if len(v) > 2:
            floor = max(1.0, 0.1 * np.abs(v).max())
            sig = np.sign(v[np.abs(v) > floor])
            item["corrections"] = int((np.diff(sig) != 0).sum()) if len(sig) > 1 else 0
        if settle is not None:
            item["settle_ms"] = _r(ts[settle] * 1000, 0)
            item["end_px"] = _r(float(ep[settle] * np.sign(ep[0] or 1)), 1)   # + = short of the centre
            travelled = float(np.abs(np.diff(ep[:settle + 1])).sum())
            item["path"] = _r(travelled / max(1.0, abs(ep[0]) - abs(ep[settle])), 2) if travelled else None
        item["t_s"] = s0
        out.append(item)
    return out


def stalled(dist_px: np.ndarray, ts: np.ndarray, width_px: float, share: float = 0.2,
            min_s: float = 0.05) -> bool:
    """The approach (distance to the target over time) paused short of it: closing speed under
    `share` of its peak for `min_s` or longer, while more than half a width away."""
    if len(dist_px) < 4 or width_px <= 0:
        return False
    dt = np.diff(ts)
    dt[dt <= 0] = 1e-3
    closing = -np.diff(dist_px) / dt
    peak = closing.max()
    if peak <= 0:
        return False
    after = int(np.argmax(closing))
    slow = (closing < share * peak) & (dist_px[1:] > 0.5 * width_px)
    start = None
    for k in range(after + 1, len(slow)):
        if slow[k]:
            start = k if start is None else start
            if ts[k + 1] - ts[start] >= min_s:
                return True
        else:
            start = None
    return False


def jitter(ex: np.ndarray, vis: np.ndarray, half: int = 7, near: float = 1.5) -> float | None:
    """RMS (in target widths) of the horizontal error around its own moving average of
    2*half+1 frames (about 100 ms), where all those frames see the target and it's near."""
    n = len(ex)
    if n < 2 * half + 1:
        return None
    x = np.where(vis, ex, 0.0)
    cs = np.concatenate([[0.0], np.cumsum(x)])
    cv = np.concatenate([[0], np.cumsum(vis.astype(int))])
    i = np.arange(half, n - half)
    full = (cv[i + half + 1] - cv[i - half]) == 2 * half + 1
    avg = (cs[i + half + 1] - cs[i - half]) / (2 * half + 1)
    sel = full & (np.abs(ex[i]) <= near)
    if sel.sum() < 30:
        return None
    return float(np.sqrt(np.mean((ex[i][sel] - avg[sel]) ** 2)))


def throughput(items: list[dict]) -> dict | None:
    done = [i for i in items if i["settle_ms"] and i["start_px"]]
    if len(done) < 10:
        return None
    d = np.array([i["start_px"] for i in done], float)
    mt = np.array([i["settle_ms"] for i in done], float) / 1000
    end = np.array([i["end_px"] for i in done], float)
    we = 4.133 * float(np.std(end, ddof=1))
    if we <= 0 or mt.mean() <= 0:
        return None
    ide = float(np.log2(d.mean() / we + 1))
    return {"bits_per_s": _r(ide / mt.mean(), 2), "ide_bits": _r(ide, 2), "we_px": _r(we, 1),
            "mt_ms": _r(mt.mean() * 1000, 0), "n": len(done)}


def compute(boxes: np.ndarray, flag: np.ndarray, times_ns, samples, crop_px: int,
            t_start_ns: int | None = None, t_end_ns: int | None = None, settings: dict | None = None) -> dict:
    """All metrics of one session. boxes/flag as stored by the analysis; samples as in
    sessions.SAMPLE (rows), times_ns: each frame's present time; settings: the session's
    profile version (aimcoach/profiles.py), or None."""
    b = np.array(boxes, np.int32).reshape(-1, 4)
    f = np.array(flag, np.uint8)
    t = np.asarray(times_ns, np.int64)[:len(f)]
    s = np.asarray(samples, np.int64).reshape(-1, 9)
    despike(b, f)                                   # also cleans tracks from older detector versions
    n = len(f)
    out: dict = {"version": VERSION, "frames": n}
    if n == 0:
        out.update(score=None, note="No frames.")
        return out
    c = crop_px / 2.0
    w = frame_weights(t, t_end_ns)
    total = float(w.sum())
    vis = f > 0
    cx = (b[:, 0] + b[:, 2]) / 2.0
    width = np.maximum(1, b[:, 2] - b[:, 0] + 1).astype(float)
    height = np.maximum(1, b[:, 3] - b[:, 1] + 1).astype(float)
    on = vis & (b[:, 0] <= c) & (c <= b[:, 2]) & (b[:, 1] <= c) & (c <= b[:, 3])
    expx = cx - c                                   # + = target right of the crosshair
    ex = expx / width
    in_view = float(w[vis].sum())
    on_time = float(w[on].sum())
    aimed = stick_at(s, t, LT) >= 64                # left trigger past 25%

    def share(sel):
        tv = float(w[vis & sel].sum())
        return {"seconds": _r(tv, 1), "on_in_view": _r(100 * float(w[on & sel].sum()) / tv) if tv > 0 else None}

    half = t[0] + (t[-1] - t[0]) / 2
    halves = [100 * float(w[on & part].sum()) / max(1e-9, float(w[part].sum()))
              for part in (t < half, t >= half)]
    hin = vis & (np.abs(expx) <= width / 2)
    items = refinds(ex, expx, on, vis, t)
    for it in items:
        it["t_s"] = _r((t[it["t_s"]] - (t_start_ns if t_start_ns is not None else t[0])) / 1e9, 2)
    first = [i["first_on_ms"] for i in items if i["first_on_ms"] is not None]
    settle = [i["settle_ms"] for i in items if i["settle_ms"] is not None]
    touched = [i for i in items if i["first_on_ms"] is not None]
    rx, ry = stick_at(s, t, RX) / STICK, stick_at(s, t, RY) / STICK
    tilt = np.hypot(rx, ry)
    flips = 0
    if len(s):
        dirx = np.sign(s[:, RX]) * (np.abs(s[:, RX]) > 0.15 * STICK)
        nz = dirx[dirx != 0]
        flips = int((np.diff(nz) != 0).sum()) if len(nz) > 1 else 0
    span_s = max(1e-9, (s[-1, 0] - s[0, 0]) / 1e9) if len(s) > 1 else None
    tv = float(w[vis].sum())
    out.update(
        score=_r(100 * on_time / total) if total > 0 else None,
        seconds=_r(total, 1),
        in_view=_r(100 * in_view / total) if total > 0 else None,
        on_in_view=_r(100 * on_time / in_view) if in_view > 0 else None,
        aimed=share(aimed), hip=share(~aimed),
        aimed_share=_r(100 * float(w[aimed].sum()) / total) if total > 0 else None,
        halves=[_r(x) for x in halves],
        miss_widths=_med(np.abs(ex[vis]), 2), miss_p75=_r(float(np.percentile(np.abs(ex[vis]), 75)), 2) if vis.any() else None,
        miss_mean=_r(float(np.abs(ex[vis]).mean()), 2) if vis.any() else None,
        miss_p95=_r(float(np.percentile(np.abs(ex[vis]), 95)), 2) if vis.any() else None,
        jitter_pct=_r(100 * j, 1) if (j := jitter(ex, vis)) is not None else None,
        bias=_med(ex[vis], 2),
        aim_height=_med(((c - b[:, 1]) / height)[hin], 2),
        above_head=_r(100 * float((c < b[:, 1])[hin].mean())) if hin.any() else None,
        crossings_per_min=_r(crossings(ex, vis, t) / (tv / 60)) if tv > 0 else None,
        refinds={"count": len(items), "touched": len(touched),
                 "first_on_ms": _med(first, 0), "first_on_p75": _r(float(np.percentile(first, 75)), 0) if first else None,
                 "settle_ms": _med(settle, 0), "settled": len(settle),
                 "overshoot_pct": _r(100 * sum(i["overshoot"] for i in touched) / len(touched)) if touched else None,
                 "undershoot_pct": _r(100 * sum(i["undershoot"] for i in touched) / len(touched)) if touched else None,
                 "corrections": _med([i["corrections"] for i in items if i["settle_ms"] is not None], 1),
                 "path": _med([i["path"] for i in items if i["path"]], 2),
                 "throughput": throughput(items), "list": items[:200]},
        stick={"tilt_in_view": _med(tilt[vis] * 100, 0),
               "full_tilt_pct": _r(100 * float(w[vis & (tilt >= 0.95)].sum()) / tv) if tv > 0 else None,
               "reversals_per_s": _r(flips / span_s, 2) if span_s else None},
        settings=settings_use(settings, tilt, vis, w),
    )
    return out


def settings_use(settings: dict | None, tilt: np.ndarray, vis: np.ndarray, w: np.ndarray) -> dict | None:
    """With a profile: where the right stick's movement fell against its settings."""
    if not settings:
        return None
    moving = vis & (tilt > 0)
    tm = float(w[moving].sum())
    out = {"moving_s": _r(tm, 1)}
    tz, dz = settings.get("tweak_zone"), settings.get("deadzone_right")
    if tm > 0 and isinstance(tz, (int, float)):
        out["tweak_zone"] = tz
        out["in_tweak_zone_pct"] = _r(100 * float(w[moving & (tilt * 100 <= tz)].sum()) / tm)
    if tm > 0 and isinstance(dz, (int, float)):
        out["deadzone"] = dz
        out["under_deadzone_pct"] = _r(100 * float(w[moving & (tilt * 100 <= dz)].sum()) / tm)
    return out
