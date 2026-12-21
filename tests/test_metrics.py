"""Milestone 4: aim metrics on synthetic tracks with known answers (needs numpy)."""

from __future__ import annotations

import unittest

try:
    import numpy as np
except ImportError:
    np = None

CROP = 480
C = CROP / 2
W, H = 40, 160                 # target box size in px
DT = 7_000_000                 # ~143 fps


def track(centres, top=None, visible=None):
    """Boxes around the given horizontal centres (None = not in view)."""
    n = len(centres)
    b = np.zeros((n, 4), np.int32)
    f = np.zeros(n, np.uint8)
    for i, cx in enumerate(centres):
        if cx is None or (visible is not None and not visible[i]):
            continue
        y0 = C - 0.5 * H if top is None else top
        b[i] = (round(cx - W / 2), round(y0), round(cx + W / 2 - 1), round(y0 + H - 1))
        f[i] = 1
    return b, f, np.arange(n, dtype=np.int64) * DT


def samples(n_frames, rx=0.0, lt=255, per_frame=3):
    """Controller reports over the same time span: constant right-stick x and left trigger."""
    m = n_frames * per_frame
    s = np.zeros((m, 9), np.int64)
    s[:, 0] = np.arange(m) * (DT // per_frame)
    s[:, 3] = lt
    s[:, 7] = np.round(np.asarray(rx if np.ndim(rx) else [rx] * m) * 32767)
    return s


@unittest.skipIf(np is None, "numpy isn't installed (use the project's .venv)")
class MetricTests(unittest.TestCase):
    def setUp(self):
        from aimcoach.analysis import metrics
        self.M = metrics

    def run_(self, b, f, t, s=None):
        s = samples(len(f)) if s is None else s
        return self.M.compute(b, f, t, s, CROP, t[0], t[-1] + DT)

    def test_time_on_target_and_in_view(self):
        # 1000 frames: 400 on target, 350 in view but off (2 widths right), 250 out of view
        cs = [C] * 400 + [C + 2 * W] * 350 + [None] * 250
        r = self.run_(*track(cs))
        self.assertAlmostEqual(r["score"], 40.0, delta=0.2)
        self.assertAlmostEqual(r["in_view"], 75.0, delta=0.2)
        self.assertAlmostEqual(r["on_in_view"], 53.3, delta=0.2)
        self.assertAlmostEqual(r["miss_widths"], 0.0, delta=0.01)           # median of 400 zeros and 350 twos
        self.assertAlmostEqual(r["bias"], 0.0, delta=0.02)   # integer boxes: centres half a px off

    def test_long_frames_weigh_at_most_50_ms(self):
        b, f, t = track([C] * 10 + [C + 3 * W] * 10)
        t = t.copy()
        t[10:] += 5_000_000_000            # a 5 s stall before the off-target frames
        r = self.M.compute(b, f, t, samples(20), CROP, t[0], t[-1] + DT)
        self.assertLess(r["seconds"], 0.25)             # 20 frames of 7 ms, the stalled one as 50 ms

    def test_miss_and_bias_in_widths(self):
        r = self.run_(*track([C + 1.5 * W] * 100))        # target 1.5 widths right of the crosshair
        self.assertEqual(r["score"], 0.0)
        self.assertAlmostEqual(r["miss_widths"], 1.5, delta=0.03)
        self.assertAlmostEqual(r["bias"], 1.5, delta=0.03)

    def test_aim_height_on_the_body(self):
        r = self.run_(*track([C] * 50, top=C - 0.25 * H))  # crosshair a quarter down the box
        self.assertAlmostEqual(r["aim_height"], 0.25, delta=0.02)
        self.assertEqual(r["above_head"], 0.0)

    def test_crossings(self):
        # the error swings from +1 to -1 width and back every 200 ms: 2 crossings per 400 ms
        cs = []
        for k in range(10):
            cs += [C + W] * 29 + [C - W] * 29
        r = self.run_(*track(cs))
        minutes = len(cs) * DT / 1e9 / 60
        self.assertAlmostEqual(r["crossings_per_min"] * minutes, 19, delta=1)
        # a slow drift from one side to the other (over 1 s) isn't a crossing
        slow = list(np.linspace(C + 2 * W, C - 2 * W, 143))
        self.assertEqual(self.run_(*track(slow))["crossings_per_min"], 0.0)

    def test_refind_first_on_settle_and_no_overshoot(self):
        # out of view, then appears 3 widths right and comes straight in over ~200 ms, then stays
        approach = list(np.linspace(C + 3 * W, C, 30))
        cs = [None] * 20 + approach + [C] * 60
        r = self.run_(*track(cs))
        rf = r["refinds"]
        self.assertEqual((rf["count"], rf["touched"], rf["settled"]), (1, 1, 1))
        one = rf["list"][0]
        first = one["first_on_ms"]
        self.assertTrue(150 <= first <= 200, first)            # inside once within half a width
        self.assertEqual(one["settle_ms"], first)
        self.assertFalse(one["overshoot"])
        self.assertEqual(one["corrections"], 0)
        self.assertAlmostEqual(one["path"], 1.0, delta=0.15)
        self.assertAlmostEqual(one["start_widths"], 3.0, delta=0.05)

    def test_refind_with_overshoot_and_a_correction(self):
        approach = list(np.linspace(C + 3 * W, C - 1.5 * W, 25)) + list(np.linspace(C - 1.5 * W, C, 15))
        cs = [None] * 20 + approach + [C] * 60
        one = self.run_(*track(cs))["refinds"]["list"][0]
        self.assertTrue(one["overshoot"])
        self.assertEqual(one["corrections"], 1)
        self.assertGreater(one["path"], 1.4)
        self.assertGreater(one["settle_ms"], one["first_on_ms"])

    def test_on_already_is_not_a_refind_and_a_quick_loss_never_settles(self):
        rf = self.run_(*track([None] * 5 + [C] * 50))["refinds"]
        self.assertEqual(rf["count"], 0)
        cs = [None] * 5 + [C + 2 * W] * 5 + [C] * 10 + [None] * 5         # on for 70 ms, then gone
        rf = self.run_(*track(cs))["refinds"]
        self.assertEqual((rf["count"], rf["touched"], rf["settled"]), (1, 1, 0))

    def test_throughput_formula(self):
        # 12 re-finds from 120 px, each settles after ~300 ms at alternating +-10 px
        cs = []
        for k in range(12):
            end = C + (10 if k % 2 else -10)
            cs += [None] * 10 + list(np.linspace(C + 120, end, 43)) + [end] * 40
        tp = self.run_(*track(cs))["refinds"]["throughput"]
        self.assertIsNotNone(tp)
        self.assertEqual(tp["n"], 12)
        rf = self.run_(*track(cs))["refinds"]["list"]
        d = np.mean([i["start_px"] for i in rf])
        we = 4.133 * np.std([i["end_px"] for i in rf], ddof=1)
        mt = np.mean([i["settle_ms"] for i in rf]) / 1000
        self.assertAlmostEqual(tp["bits_per_s"], np.log2(d / we + 1) / mt, delta=0.02)
        # fewer than 10 settled re-finds: no throughput
        self.assertIsNone(self.run_(*track(cs[:83 * 5]))["refinds"]["throughput"])

    def test_aim_state_split_and_stick(self):
        n = 200
        cs = [C] * 100 + [C + 2 * W] * 100
        s = samples(n)
        s[len(s) // 2:, 3] = 0                                   # second half: hip-fire
        rx = np.zeros(len(s))
        rx[: len(s) // 4] = 1.0                                  # full tilt for the first quarter
        rx[len(s) // 4: len(s) // 2] = -0.5
        s[:, 7] = np.round(rx * 32767)
        r = self.run_(*track(cs), s=s)
        self.assertAlmostEqual(r["aimed"]["on_in_view"], 100.0, delta=1)
        self.assertAlmostEqual(r["hip"]["on_in_view"], 0.0, delta=1)
        self.assertAlmostEqual(r["aimed_share"], 50.0, delta=1)
        self.assertAlmostEqual(r["stick"]["full_tilt_pct"], 25.0, delta=1.5)
        self.assertGreater(r["stick"]["reversals_per_s"], 0)
        self.assertEqual(r["halves"], [100.0, 0.0])

    def test_one_frame_jump_does_not_count(self):
        b, f, t = track([C] * 20 + [C + 5 * W] + [C] * 20)          # the muzzle flash for one frame
        r = self.M.compute(b, f, t, samples(41), CROP, t[0], t[-1] + DT)
        self.assertEqual(r["score"], 100.0)
        self.assertEqual(r["crossings_per_min"], 0.0)

    def test_jitter_smooth_versus_shaky(self):
        smooth = [C + 0.5 * W * np.sin(k / 60) for k in range(600)]           # slow drift around the target
        shaky = [C + (0.3 * W if k % 2 else -0.3 * W) for k in range(600)]    # fast left-right wobble
        js, jk = self.run_(*track(smooth))["jitter_pct"], self.run_(*track(shaky))["jitter_pct"]
        self.assertLess(js, 2)
        self.assertAlmostEqual(jk, 30, delta=3)        # +-0.3 widths around a 0 average

    def test_average_and_worst_miss(self):
        cs = [C] * 90 + [C + 4 * W] * 10                 # 10% of the time 4 widths off
        r = self.run_(*track(cs))
        self.assertAlmostEqual(r["miss_mean"], 0.4, delta=0.03)
        self.assertAlmostEqual(r["miss_p95"], 4.0, delta=0.05)

    def test_undershoot_stall_then_nudge(self):
        approach = list(np.linspace(C + 3 * W, C + 1.2 * W, 15)) + [C + 1.2 * W] * 12 + list(np.linspace(C + 1.2 * W, C, 10))
        one = self.run_(*track([None] * 20 + approach + [C] * 60))["refinds"]["list"][0]
        self.assertTrue(one["undershoot"])
        straight = list(np.linspace(C + 3 * W, C, 30))
        one = self.run_(*track([None] * 20 + straight + [C] * 60))["refinds"]["list"][0]
        self.assertFalse(one["undershoot"])

    def test_settings_use_tweak_zone_and_deadzone(self):
        n = 300
        s = samples(n)
        tilt = np.zeros(len(s))
        q = len(s) // 4
        tilt[:q], tilt[q:2 * q], tilt[2 * q:3 * q], tilt[3 * q:] = 0.0, 0.10, 0.18, 0.60   # rest, 10%, 18%, 60%
        s[:, 7] = np.round(tilt * 32767)
        b, f, t = track([C] * n)
        r = self.M.compute(b, f, t, s, CROP, t[0], t[-1] + DT, settings={"tweak_zone": 21, "deadzone_right": 12})
        u = r["settings"]
        self.assertAlmostEqual(u["in_tweak_zone_pct"], 66.7, delta=2)     # 10% and 18% of the moving time
        self.assertAlmostEqual(u["under_deadzone_pct"], 33.3, delta=2)    # only the 10%
        self.assertIsNone(self.run_(b, f, t)["settings"])                 # no profile, no numbers

    def test_empty(self):
        r = self.M.compute(np.zeros((0, 4)), np.zeros(0), [], np.zeros((0, 9)), CROP)
        self.assertIsNone(r["score"])


if __name__ == "__main__":
    unittest.main()
