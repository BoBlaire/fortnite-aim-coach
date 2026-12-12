"""The capture spike's report maths (review Batch 7). Needs no dxcam: only summarise()."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import capture_spike as cs  # noqa: E402

MS = 1_000_000


def frames_at(gaps_ms, acc=None, age_ms=1.0, grab_ms=0.3):
    t, out = 10_000 * MS, []
    for i, g in enumerate([0] + list(gaps_ms)):
        t += int(g * MS)
        out.append((t + int(age_ms * MS), t, (acc or {}).get(i, 1), int(grab_ms * MS)))
    return out


class SummaryTests(unittest.TestCase):
    def run_it(self, frames, wall_s=1.0, hz=165, pointer=0):
        return cs.summarise("test", 480, wall_s, hz, (3440, 1440), frames, pointer, 5000, wall_s, wall_s * 0.2, [])

    def test_steady_165_passes_the_gate(self):
        r = self.run_it(frames_at([1000 / 165] * 164))
        self.assertEqual(r["new_frames"], 165)
        self.assertTrue(r["gate1_pass"])
        self.assertFalse(r["above_refresh"])
        self.assertAlmostEqual(r["frame_gap_ms"]["median"], 6.06, places=1)
        self.assertAlmostEqual(r["frame_age_ms"]["median"], 1.0, places=2)
        self.assertEqual(r["missed_frames"], 0)
        self.assertEqual(r["cpu_pct_of_one_core"], 20.0)

    def test_missed_frames_are_counted_from_accumulated(self):
        r = self.run_it(frames_at([10] * 99, acc={5: 3, 40: 2}))
        self.assertEqual(r["missed_frames"], 3)       # 2 + 1 frames Windows folded together
        self.assertEqual(r["frames_with_missed"], 2)
        self.assertFalse(r["gate1_pass"])             # 100 new frames/s < 120

    def test_faster_than_the_monitor_is_flagged(self):
        r = self.run_it(frames_at([4.2] * 237))
        self.assertTrue(r["above_refresh"])

    def test_pointer_updates_are_reported_not_counted(self):
        r = self.run_it(frames_at([8] * 10), pointer=50)
        self.assertEqual(r["new_frames"], 11)
        self.assertEqual(r["pointer_only_updates"], 50)

    def test_no_frames_at_all(self):
        r = self.run_it([])
        self.assertEqual(r["new_frames"], 0)
        self.assertIsNone(r["frame_gap_ms"]["median"])
        self.assertFalse(r["gate1_pass"])


if __name__ == "__main__":
    unittest.main()
