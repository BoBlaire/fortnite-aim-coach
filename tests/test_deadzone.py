import math
import unittest

from aimcoach.analysis import deadzone as dz

MS = 1_000_000


def sample(t_ms, lx=0, ly=0, rx=0, ry=0, buttons=0, lt=0, rt=0):
    return (int(t_ms * MS), 0, buttons, lt, rt, lx, ly, rx, ry)


class RecommendTests(unittest.TestCase):
    def test_floor_is_start_pct(self):
        self.assertEqual(dz.recommend(0.4), 5)
        self.assertEqual(dz.recommend(3.9), 5)        # 3.9 + 1 = 4.9 -> 5

    def test_rounds_up_to_whole_percent(self):
        self.assertEqual(dz.recommend(4.2), 6)        # 5.2 -> 6
        self.assertEqual(dz.recommend(7.0), 8)        # exactly 8.0 stays 8
        self.assertEqual(dz.recommend(7.01), 9)

    def test_float_noise_does_not_add_a_step(self):
        self.assertEqual(dz.recommend(4.000000001 - 1e-9, margin_pct=1.0), 5)


class AnalyzeTests(unittest.TestCase):
    def test_still_stick_uses_time_weighting(self):
        # Right stick sits at +1000 x for 9 s, then blips to +3000 for 1 s.
        s = [sample(0, rx=1000), sample(9000, rx=3000)]
        r = dz.analyze(s, t_end_ns=10_000 * MS)
        right = r["right"]
        self.assertAlmostEqual(right["offset_x_pct"], round((0.9 * 1000 + 0.1 * 3000) / 32767 * 100, 2), places=2)
        self.assertAlmostEqual(right["peak_pct"], round(3000 / 32767 * 100, 2), places=2)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(right["recommended_pct"], 11)   # 9.16 + 1 = 10.16 -> 11
        self.assertTrue(right["drift"])
        self.assertFalse(r["left"]["drift"])

    def test_peak_is_radial(self):
        s = [sample(0, lx=1200, ly=-1600)]                # 3-4-5 triangle: 2000 from centre
        r = dz.analyze(s, t_end_ns=1000 * MS)
        self.assertAlmostEqual(r["left"]["peak_pct"], round(2000 / 32767 * 100, 2), places=2)

    def test_noise_is_rms_distance_from_mean(self):
        # Equal time at -500 and +500: mean 0, RMS distance 500.
        s = [sample(0, lx=-500), sample(500, lx=500)]
        r = dz.analyze(s, t_end_ns=1000 * MS)
        self.assertAlmostEqual(r["left"]["offset_x_pct"], 0.0, places=3)
        self.assertAlmostEqual(r["left"]["noise_pct"], round(500 / 32767 * 100, 3), places=3)

    def test_touched_stick_is_flagged_not_trusted(self):
        s = [sample(0), sample(1000, lx=20000)]
        r = dz.analyze(s, t_end_ns=2000 * MS)
        self.assertEqual(r["status"], "moved")
        self.assertTrue(any("touched" in w for w in r["warnings"]))

    def test_all_zero_warns_about_hidden_deadzone(self):
        r = dz.analyze([sample(0)], t_end_ns=1000 * MS)
        self.assertTrue(any("exactly 0" in w for w in r["warnings"]))

    def test_min_value_clamps(self):
        r = dz.analyze([sample(0, ly=-32768)], t_end_ns=1000 * MS)
        self.assertLessEqual(r["left"]["peak_pct"], 100.0)

    def test_points_are_thinned(self):
        s = [sample(i, lx=i % 2000) for i in range(3000)]
        r = dz.analyze(s, t_end_ns=3001 * MS)
        self.assertLessEqual(len(r["points"]["left"]), dz.MAX_POINTS)

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            dz.analyze([], t_end_ns=0)


if __name__ == "__main__":
    unittest.main()
