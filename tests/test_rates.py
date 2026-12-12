import unittest

from aimcoach.analysis.rates import estimate_report_rate

MS = 1_000_000


class RateTests(unittest.TestCase):
    def test_steady_125hz(self):
        ts = [i * 8 * MS for i in range(200)]
        r = estimate_report_rate(ts)
        self.assertAlmostEqual(r["median_hz"], 125.0, places=1)
        self.assertEqual(r["intervals"], 199)

    def test_idle_gaps_are_ignored(self):
        # Two bursts at 250 Hz with a 2-second still period between them.
        a = [i * 4 * MS for i in range(100)]
        b = [a[-1] + 2000 * MS + i * 4 * MS for i in range(100)]
        r = estimate_report_rate(a + b)
        self.assertAlmostEqual(r["median_hz"], 250.0, places=1)
        self.assertEqual(r["intervals"], 198)

    def test_jittery_bluetooth_median(self):
        gaps = [7, 8, 8, 8, 9] * 40
        ts, t = [], 0
        for g in gaps:
            t += g * MS
            ts.append(t)
        r = estimate_report_rate(ts)
        self.assertAlmostEqual(r["median_hz"], 125.0, places=1)
        self.assertGreater(r["fast_hz"], r["median_hz"])

    def test_too_few_reports(self):
        self.assertIsNone(estimate_report_rate([0, 8 * MS, 16 * MS]))

    def test_at_least_flag_when_poll_loop_limits(self):
        ts = [i * 1 * MS for i in range(100)]
        self.assertTrue(estimate_report_rate(ts, poll_hz=1000)["at_least"])
        self.assertFalse(estimate_report_rate([i * 8 * MS for i in range(100)], poll_hz=1000)["at_least"])


if __name__ == "__main__":
    unittest.main()
