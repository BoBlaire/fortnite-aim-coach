"""Milestone 3: find the training dummy in every recorded frame (needs numpy, from .venv).

Built for the owner's aim map (2653-4796-4758): grey dummies standing in front of a plain
blue backdrop, seen from a fixed third-person camera, in the 480x480 centre crop.

One frame:
  1. Mask the pixels that differ from the backdrop. The backdrop is the frame's most common
     colour, so it adapts to light changes. Warm pixels (pink tracers, yellow casings,
     orange damage numbers) and near-white ones (tracer cores, the crosshair) are left out.
  2. Work on a coarse grid of cells (4x4 px). Rows that are mostly mask (the floor, the top
     edge of the wall) are dropped.
  3. Find the connected shapes. Pieces stacked above each other are joined (a tracer across
     the body cuts it in two). Each shape is trimmed to its tall core of columns (hit sparks
     beside the body add only a few cells per column).
  4. The target is the biggest shape that stands: taller than wide, big enough, and not cut
     by the crop's edge, and not the owner's own gun. In hip-fire the third-person camera
     shows the character at the crop's left edge: a dark shape coming in from there. Its skin
     is filtered out as a warm colour, which leaves the gun as a separate dark piece next to
     it. A dark box next to such a shape is the gun; a light-grey dummy there is kept (the
     dark floor edge also comes in from the left, and dummies stand next to it).

A whole recording (clean_track): boxes much smaller than the session's usual target (for
the same aim state: aiming in zooms the camera) are dropped (the respawn ring, the hit marker), a box that jumps away for 1-3 frames and comes
back (the muzzle flash at the left edge) is replaced, short misses between two matching
boxes are filled in, and a box stretched upward by a damage number is cut back to the usual
height.

The source of these steps is the Gate 2 prototype (tools/detect_spike.py); every rule was
checked against frames from the owner's session by eye (REVIEW.md, Milestone 3).
"""

from __future__ import annotations

import numpy as np

from ..analyse import TRACK    # x0, y0, x1, y1 (px in the crop), flag

VERSION = 3             # raise when the detector changes, so old analyses can be told apart

DEFAULTS = {
    "cell": 4,          # px per grid cell
    "diff": 40,         # how far (0-255, any channel) a pixel must be from the backdrop colour
    "warm": 20,         # red above green by more than this = tracer / casing / damage number
    "white": 215,       # all channels above this = tracer core / crosshair
    "fill": 0.2,        # share of a cell's pixels that must be masked
    "band": 0.6,        # a row of cells more masked than this is floor or wall edge
    "merge_gap": 5,     # cells between stacked pieces that still get joined
    "core": 0.35,       # columns with less than this share of the fullest column are trimmed
    "min_cells": 30,
    "min_height_px": 56,
    "aspect": 1.4,      # a standing figure is at least this much taller than wide
    "self_dark": 110,   # a shape from the left edge darker than this (0-255) is the owner's character
    "self_margin": 8,   # cells to the right of the character where a dark box is its gun
}

SEEN, FILLED = 1, 2     # flags per frame; 0 = no target


# -- one frame ---------------------------------------------------------------------------
def cell_mask(frame: np.ndarray, p: dict = DEFAULTS) -> np.ndarray:
    """frame: (h, w, 3) uint8 BGR. Returns a bool grid of cells, (h/cell, w/cell).
    Works on the 8-bit values directly (no conversion of the whole frame): about 1.4 ms."""
    b, g, r = frame[..., 0], frame[..., 1], frame[..., 2]
    bg = np.median(frame[::8, ::8].reshape(-1, 3), axis=0)
    d = p["diff"]
    far = np.zeros(b.shape, bool)               # |channel - backdrop| > diff in any channel
    for ch, v in ((b, bg[0]), (g, bg[1]), (r, bg[2])):
        if v - d > 0:
            far |= ch < v - d
        if v + d < 255:
            far |= ch > v + d
    warm = (r > g) & (np.subtract(r, g) > p["warm"])     # the subtraction only wraps where r <= g
    wt = p["white"]
    white = (b > wt) & (g > wt) & (r > wt)
    m = far & ~warm & ~white
    c = p["cell"]
    h, w = m.shape[0] // c, m.shape[1] // c
    m = m[:h * c, :w * c].reshape(h, c, w, c).sum((1, 3), dtype=np.int32) > p["fill"] * c * c
    m[m.mean(1) > p["band"]] = False
    return m


def components(m: np.ndarray) -> list[dict]:
    """4-connected shapes of a bool grid, by joining runs of cells row to row. Each shape is
    {"ys", "xs"} (cell coordinates) plus its box and cell count."""
    h, w = m.shape
    pad = np.zeros((h, w + 2), np.int8)
    pad[:, 1:-1] = m
    d = np.diff(pad, axis=1)
    rows, starts = np.nonzero(d == 1)
    _, ends = np.nonzero(d == -1)               # same order: row by row, left to right
    rows, starts, ends = rows.tolist(), starts.tolist(), ends.tolist()
    n = len(rows)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    first = [0] * (h + 1)                       # first run of each row
    k = 0
    for r in range(h + 1):
        while k < n and rows[k] < r:
            k += 1
        first[r] = k
    for r in range(1, h):
        i, i1, j, j1 = first[r - 1], first[r], first[r], first[r + 1]
        while i < i1 and j < j1:
            if starts[i] < ends[j] and starts[j] < ends[i]:
                a, b = find(i), find(j)
                if a != b:
                    parent[b] = a
            if ends[i] < ends[j]:
                i += 1
            else:
                j += 1
    groups: dict[int, list[int]] = {}
    for k in range(n):
        groups.setdefault(find(k), []).append(k)
    out = []
    for runs in groups.values():
        ys = np.concatenate([np.full(ends[k] - starts[k], rows[k]) for k in runs])
        xs = np.concatenate([np.arange(starts[k], ends[k]) for k in runs])
        out.append(_box({"ys": ys, "xs": xs}))
    return out


def _box(c: dict) -> dict:
    ys, xs = c["ys"], c["xs"]
    c.update(x0=int(xs.min()), x1=int(xs.max()), y0=int(ys.min()), y1=int(ys.max()), n=len(xs))
    return c


def merge(comps: list[dict], gap: int) -> list[dict]:
    """Join pieces stacked above each other (overlapping columns, a small gap between)."""
    comps = [c for c in comps if c["n"] >= 4]
    changed = True
    while changed:
        changed = False
        for i in range(len(comps)):
            for j in range(i + 1, len(comps)):
                a, b = comps[i], comps[j]
                ov = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]) + 1
                narrow = min(a["x1"] - a["x0"], b["x1"] - b["x0"]) + 1
                vgap = max(a["y0"], b["y0"]) - min(a["y1"], b["y1"])
                if ov >= 0.5 * narrow and vgap <= gap:
                    comps[i] = _box({"ys": np.concatenate([a["ys"], b["ys"]]),
                                     "xs": np.concatenate([a["xs"], b["xs"]])})
                    del comps[j]
                    changed = True
                    break
            if changed:
                break
    return comps


def trim(c: dict, core: float) -> dict:
    """Keep the tall core: the run of columns around the fullest one that hold at least
    `core` of its cells (one weaker column inside the run is allowed)."""
    cols = np.bincount(c["xs"] - c["x0"])
    keep = cols >= core * cols.max()
    peak = int(np.argmax(cols))
    lo = hi = peak
    while lo > 0 and (keep[lo - 1] or (lo > 1 and keep[lo - 2])):
        lo -= 1
    while hi < len(keep) - 1 and (keep[hi + 1] or (hi < len(keep) - 2 and keep[hi + 2])):
        hi += 1
    sel = (c["xs"] >= c["x0"] + lo) & (c["xs"] <= c["x0"] + hi)
    return _box({"ys": c["ys"][sel], "xs": c["xs"][sel]})


def own_character(frame: np.ndarray, comps: list[dict], p: dict = DEFAULTS) -> list[tuple[int, int, int, int]]:
    """Boxes (cells) of dark shapes coming in from the crop's left edge: the owner's character."""
    cell = p["cell"]
    out = []
    for c in comps:
        if c["x0"] != 0 or c["n"] < p["min_cells"]:
            continue
        if brightness(frame, c, cell) < p["self_dark"]:
            out.append((c["x0"], c["y0"], c["x1"], c["y1"]))
    return out


def brightness(frame: np.ndarray, c: dict, cell: int) -> float:
    """Median brightness (max channel, 0-255) of a shape, one pixel per cell."""
    ys, xs = c["ys"] * cell + cell // 2, c["xs"] * cell + cell // 2
    return float(np.median(frame[ys, xs].max(-1)))


def find_target(frame: np.ndarray, p: dict = DEFAULTS) -> tuple[int, int, int, int] | None:
    """The target's box in crop pixels (x0, y0, x1, y1, inclusive), or None."""
    m = cell_mask(frame, p)
    gw = m.shape[1]
    cell = p["cell"]
    comps = components(m)
    me = own_character(frame, comps, p)
    best = None
    for c in merge(comps, p["merge_gap"]):
        if c["n"] < p["min_cells"]:
            continue
        c = trim(c, p["core"])
        hgt, wid = c["y1"] - c["y0"] + 1, c["x1"] - c["x0"] + 1
        if hgt * cell < p["min_height_px"] or c["n"] < p["min_cells"]:
            continue
        if hgt < p["aspect"] * wid:
            continue
        if c["x0"] == 0 or c["x1"] >= gw - 1:       # cut by the crop's edge: can't place it
            continue
        if me and any(c["x0"] <= x1 + p["self_margin"] and c["y1"] >= y0 and c["y0"] <= y1 for _, y0, x1, y1 in me) \
                and brightness(frame, c, cell) < p["self_dark"]:
            continue                                # the owner's own gun, next to the character
        if best is None or c["n"] > best["n"]:
            best = c
    if best is None:
        return None
    return (best["x0"] * cell, best["y0"] * cell, (best["x1"] + 1) * cell - 1, (best["y1"] + 1) * cell - 1)


# -- a whole recording -------------------------------------------------------------------
def clean_track(boxes: list, times_ns, fill_ms: float = 50.0, min_share: float = 0.55,
                stretch: float = 1.15, aimed=None) -> tuple[np.ndarray, np.ndarray]:
    """boxes: per frame (x0, y0, x1, y1) or None; aimed: per frame True while aiming in
    (the left trigger), or None. Returns (boxes as an (n, 4) int array, flags: 0 none,
    SEEN, FILLED)."""
    n = len(boxes)
    b = np.zeros((n, 4), np.int32)
    flag = np.zeros(n, np.uint8)
    for i, x in enumerate(boxes):
        if x is not None:
            b[i] = x
            flag[i] = SEEN
    if not flag.any():
        return b, flag
    t = np.asarray(times_ns, np.int64)
    height = b[:, 3] - b[:, 1] + 1
    # Much smaller than the usual target: an effect (respawn ring, hit marker), not a dummy.
    # Aiming in zooms the camera, so each aim state has its own usual size.
    state = np.zeros(n, bool) if aimed is None else np.asarray(aimed, bool)
    for st in (False, True):
        sel = (flag == SEEN) & (state == st)
        if sel.any():
            usual = float(np.median(height[sel]))
            flag[sel & (height < min_share * usual)] = 0
    despike(b, flag)
    seen = np.nonzero(flag == SEEN)[0]
    if len(seen) == 0:
        return b, flag
    # A box stretched upward (a damage number above the head): the feet are right, so cut
    # the top back to the height of the boxes around it.
    for i in seen:
        lo, hi = np.searchsorted(seen, [i - 15, i + 16])
        near = height[seen[lo:hi]]
        local = float(np.median(near))
        if height[i] > stretch * local:
            b[i, 1] = b[i, 3] - int(round(local)) + 1
    height = b[:, 3] - b[:, 1] + 1
    # Fill short misses between two boxes that are clearly the same target.
    for a, c in zip(seen, seen[1:]):
        if c - a < 2 or (t[c] - t[a]) / 1e6 > fill_ms:
            continue
        ca, cc = (b[a, 0] + b[a, 2]) / 2, (b[c, 0] + b[c, 2]) / 2
        if abs(ca - cc) > 0.5 * max(height[a], height[c]):
            continue
        for k in range(a + 1, c):
            w = (t[k] - t[a]) / max(1, t[c] - t[a])
            b[k] = np.round(b[a] + w * (b[c] - b[a]))
            flag[k] = FILLED
    return b, flag


def despike(b: np.ndarray, flag: np.ndarray, max_len: int = 3) -> int:
    """In place: a box that jumps far away (more than 0.8 of the target's height) for 1 to
    max_len frames and then comes back (within half a height) is a mistake, usually the
    muzzle flash; those frames are replaced by the line between the frames around them and
    flagged FILLED. A jump that stays is a real move and is kept. Returns frames replaced."""
    n = len(flag)
    cx = (b[:, 0] + b[:, 2]) / 2.0
    h = (b[:, 3] - b[:, 1] + 1).astype(float)
    fixed = 0
    i = 1
    while i < n - 1:
        if flag[i] and flag[i - 1] and abs(cx[i] - cx[i - 1]) > 0.8 * h[i - 1]:
            ref = cx[i - 1]
            back = next((j for j in range(i + 1, min(n, i + max_len + 1))
                         if flag[j] and abs(cx[j] - ref) <= 0.5 * h[i - 1]), None)
            if back is not None:
                for k in range(i, back):
                    w = (k - i + 1) / (back - i + 1)
                    b[k] = np.round(b[i - 1] + w * (b[back] - b[i - 1]))
                    flag[k] = FILLED
                    cx[k] = (b[k, 0] + b[k, 2]) / 2.0
                fixed += back - i
                i = back
                continue
        i += 1
    return fixed


def pack_track(b: np.ndarray, flag: np.ndarray) -> bytes:
    return b"".join(TRACK.pack(int(x0), int(y0), int(x1), int(y1), int(f)) for (x0, y0, x1, y1), f in zip(b, flag))


def unpack_track(blob: bytes) -> tuple[np.ndarray, np.ndarray]:
    rows = list(TRACK.iter_unpack(blob))
    if not rows:
        return np.zeros((0, 4), np.int32), np.zeros(0, np.uint8)
    a = np.array(rows, np.int32)
    return a[:, :4], a[:, 4].astype(np.uint8)


def draw_box(frame: np.ndarray, box, color=(0, 255, 0), thick: int = 3) -> np.ndarray:
    """A copy of the frame with a box outline (BGR colour)."""
    out = frame.copy()
    h, w = out.shape[:2]
    x0, y0, x1, y1 = (int(v) for v in box)
    x0, x1 = max(0, x0), min(w - 1, x1)
    y0, y1 = max(0, y0), min(h - 1, y1)
    for d in range(thick):
        out[min(h - 1, y0 + d), x0:x1 + 1] = color
        out[max(0, y1 - d), x0:x1 + 1] = color
        out[y0:y1 + 1, min(w - 1, x0 + d)] = color
        out[y0:y1 + 1, max(0, x1 - d)] = color
    return out
