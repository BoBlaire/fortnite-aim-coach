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


def pct(p):
    return int(p / 100 * 32767)


def rest(seconds=10, rx=pct(1), **kw):
    """A resting pad: one report at the start (XInput sends nothing while still)."""
    return [sample(0, rx=rx, **kw)], int(seconds * 1000 * MS)


def flicks(n, settle=(0, 0), stick="right", start_ms=0, gap_ms=1200):
    """n flicks of one stick to the edge and back, each settling at `settle` (raw x, y)."""
    out = []
    for i in range(n):
        t = start_ms + i * gap_ms
        push = {f"{stick[0]}x": 30000}
        back = {f"{stick[0]}x": settle[0], f"{stick[0]}y": settle[1]}
        out += [sample(t, **push), sample(t + 120, **back)]
    return out, int((start_ms + n * gap_ms) * MS)


class DeadzoneV2Tests(unittest.TestCase):
    """F3: the deadzone result must not be fooled by touches, spikes or a resting thumb."""

    def test_one_ms_spike_is_ignored(self):
        s = [sample(0, rx=pct(1)), sample(5000, rx=pct(8)), sample(5001, rx=pct(1))]
        r = dz.analyze(s, 10_000 * MS)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["right"]["recommended_pct"], 5)

    def test_short_touch_to_15_pct_is_moved(self):
        s = [sample(0, rx=pct(1)), sample(4000, rx=pct(15)), sample(4200, rx=pct(1))]
        r = dz.analyze(s, 10_000 * MS)
        self.assertEqual(r["status"], "moved")

    def test_thumb_resting_at_18_pct_is_moved(self):
        s, end = rest(rx=pct(18))
        self.assertEqual(dz.analyze(s, end)["status"], "moved")

    def test_button_or_trigger_held_is_moved(self):
        for kw in ({"buttons": 0x1000}, {"lt": 200}, {"rt": 120}):
            s, end = rest(**kw)
            r = dz.analyze(s, end)
            self.assertEqual(r["status"], "moved", kw)

    def test_trigger_noise_below_threshold_is_fine(self):
        s, end = rest(lt=10)
        self.assertEqual(dz.analyze(s, end)["status"], "ok")

    def test_one_stick_all_zero_warns(self):
        """F21: the check was only for both sticks."""
        s, end = rest(rx=pct(1))
        r = dz.analyze(s, end)
        self.assertTrue(any("left stick read exactly 0" in w for w in r["warnings"]), r["warnings"])

    def test_release_spread_sets_the_recommendation(self):
        s, end = rest(rx=pct(1))
        fl, fl_end = flicks(8, settle=(pct(4.5), 0))
        r = dz.analyze(s, end, release_samples=fl, release_end_ns=fl_end)
        right = r["right"]
        self.assertEqual(right["release_count"], 8)
        self.assertAlmostEqual(right["release_max_pct"], 4.5, delta=0.05)
        self.assertEqual(right["recommended_pct"], 6)      # 4.5 + 1 = 5.5 -> 6
        self.assertEqual(r["status"], "ok")

    def test_repush_before_settling_is_not_a_release(self):
        s, end = rest()
        fl = [sample(0, rx=30000), sample(120, rx=0), sample(250, rx=30000), sample(400, rx=0)]
        r = dz.analyze(s, end, release_samples=fl, release_end_ns=1200 * MS)
        self.assertEqual(r["right"]["release_count"], 1)

    def test_too_few_releases_warns(self):
        s, end = rest()
        fl, fl_end = flicks(2)
        r = dz.analyze(s, end, release_samples=fl, release_end_ns=fl_end, min_releases=4)
        self.assertEqual(r["right"]["release_count"], 2)
        self.assertTrue(any("right stick" in w and "2" in w and "release" in w for w in r["warnings"]), r["warnings"])

    def test_result_says_it_is_a_starting_point(self):
        """F4: raw XInput % isn't known to equal Fortnite's slider %."""
        s, end = rest()
        r = dz.analyze(s, end)
        self.assertIn("starting point", r["note"])
