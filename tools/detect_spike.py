"""Gate 2 prototype (Milestone 3 spike, not app code): find the grey training dummy on the
blue backdrop of map 2653-4796-4758 in a recorded session.
Run: .venv\\Scripts\\python -X utf8 tools\\detect_spike.py <frames.raw> <sheet.png> [step] [seed]"""
import sys, time
import numpy as np
from pathlib import Path
from aimcoach.capture.frames import frame_bytes, write_png

DS = 4  # work on a 120x120 grid

def mask_of(f):
    """Pixels that differ from the backdrop colour (the frame's most common colour),
    leaving out warm colours: tracers, casings and damage numbers are pink, yellow, orange."""
    f = f.astype(np.int16)
    bg = np.median(f[::8, ::8].reshape(-1, 3), axis=0)
    diff = np.abs(f - bg).max(-1)
    b, g, r = f[..., 0], f[..., 1], f[..., 2]
    warm = r > g + 20                      # pink/orange/yellow: tracers, casings, numbers
    white = f.min(-1) > 215                # tracer cores, crosshair
    m = (diff > 40) & ~warm & ~white
    h = m.shape[0] // DS
    m = m.reshape(h, DS, h, DS).mean((1, 3)) > 0.2
    m[m.mean(1) > 0.6] = False             # floor / wall-edge bands across the crop
    return m

def label(m):
    """Connected components (4-neighbour) by min-label propagation."""
    h, w = m.shape
    big = h * w + 1
    lab = np.where(m, np.arange(h * w).reshape(h, w), big)
    while True:
        p = np.pad(lab, 1, constant_values=big)
        n = np.minimum.reduce([lab, p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
        n = np.where(m, n, big)
        if np.array_equal(n, lab):
            return lab, big
        lab = n

def components(m):
    lab, big = label(m)
    out = []
    for v in np.unique(lab[lab != big]):
        ys, xs = np.nonzero(lab == v)
        out.append(dict(ys=ys, xs=xs))
    return [box(c) for c in out]

def box(c):
    ys, xs = c["ys"], c["xs"]
    c.update(x0=xs.min(), x1=xs.max(), y0=ys.min(), y1=ys.max(), n=len(xs))
    return c

def merge(comps, gap=5):
    """Join pieces stacked above each other (a tracer across the body cuts it in two)."""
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
                    comps[i] = box(dict(ys=np.concatenate([a["ys"], b["ys"]]), xs=np.concatenate([a["xs"], b["xs"]])))
                    del comps[j]; changed = True; break
            if changed: break
    return comps

def trim(c):
    """Keep the tall core: columns with at least 35% of the fullest column's cells
    (hit sparks beside the body add only a few cells per column)."""
    cols = np.bincount(c["xs"] - c["x0"])
    keep = cols >= 0.35 * cols.max()
    peak = int(np.argmax(cols)); lo = hi = peak
    while lo > 0 and (keep[lo - 1] or (lo > 1 and keep[lo - 2])): lo -= 1
    while hi < len(keep) - 1 and (keep[hi + 1] or (hi < len(keep) - 2 and keep[hi + 2])): hi += 1
    sel = (c["xs"] >= c["x0"] + lo) & (c["xs"] <= c["x0"] + hi)
    return box(dict(ys=c["ys"][sel], xs=c["xs"][sel]))

def pick(comps):
    best = None
    for c in merge(comps):
        if c["n"] < 30: continue
        c = trim(c)
        hgt = c["y1"] - c["y0"] + 1; wid = c["x1"] - c["x0"] + 1
        if hgt < 14 or c["n"] < 30: continue       # 14 cells = 56 px: smaller is a marker or effect
        if hgt < 1.4 * wid: continue              # a standing figure is taller than wide
        if c["x0"] == 0 or c["x1"] >= 119: continue  # cut by the crop edge: skip
        if best is None or c["n"] > best["n"]: best = c
    return best

if __name__ == "__main__":
    raw = Path(sys.argv[1]); out = Path(sys.argv[2]); fb = frame_bytes(480)
    n = raw.stat().st_size // fb
    found = 0; centres = []; t0 = time.perf_counter()
    step = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    rng = np.random.default_rng(int(sys.argv[4]) if len(sys.argv) > 4 else 0); sheet_idx = set((rng.choice(n // step, 16, replace=False) * step).tolist())
    tiles = []
    with open(raw, "rb") as fh:
        for i in range(0, n, step):
            fh.seek(i * fb)
            f = np.frombuffer(fh.read(fb), np.uint8).reshape(480, 480, 3)
            c = pick(components(mask_of(f)))
            if c:
                found += 1
                centres.append((i, (c["x0"] + c["x1"] + 1) * DS / 2, (c["y0"] + c["y1"] + 1) * DS / 2, (c["y1"] - c["y0"] + 1) * DS))
            else:
                centres.append((i, None, None, None))
            if i in sheet_idx:
                t = f.copy()
                if c:
                    x0, x1, y0, y1 = c["x0"] * DS, (c["x1"] + 1) * DS - 1, c["y0"] * DS, (c["y1"] + 1) * DS - 1
                    for d in range(4):
                        for yy in (y0 + d, y1 - d): t[yy, x0:x1 + 1] = (0, 255, 0)
                        for xx in (x0 + d, x1 - d): t[y0:y1 + 1, xx] = (0, 255, 0)
                tiles.append(t)
    dt = time.perf_counter() - t0
    tot = len(centres)
    print(f"frames checked {tot}, target found in {found} ({100*found/tot:.1f}%), {1000*dt/tot:.1f} ms/frame")
    hs = [c[3] for c in centres if c[3]]
    print("target height px: median", np.median(hs), "p5/p95", np.percentile(hs, [5, 95]))
    # jumps: consecutive found frames where the centre moves > 60 px (likely a mis-pick)
    jumps = 0; pairs = 0
    for a, b in zip(centres, centres[1:]):
        if a[1] is not None and b[1] is not None:
            pairs += 1
            if np.hypot(a[1] - b[1], a[2] - b[2]) > 60: jumps += 1
    print(f"jumps > 60 px between neighbouring checks: {jumps} of {pairs}")
    misses = [c[0] for c in centres if c[1] is None]
    np.save(out.with_suffix(".npy"), np.array([[c[0], c[1] or -1, c[2] or -1, c[3] or -1] for c in centres], float))
    while len(tiles) < 16: tiles.append(np.zeros((480, 480, 3), np.uint8))
    g = np.vstack([np.hstack(tiles[r * 4:(r + 1) * 4]) for r in range(4)])[::2, ::2].copy()
    write_png(out, g.tobytes(), g.shape[1], g.shape[0])
    print("misses sample", misses[:: max(1, len(misses) // 20)][:20])
