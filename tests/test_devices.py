"""Logger timing and controller choice (review Batch 4: F11, F12, F13, F17, F25, F29)."""

import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aimcoach import db
from aimcoach.config import DEFAULTS, ConfigError, load_config
from aimcoach.controller import logger as logger_proc
from aimcoach.controller.manager import ControllerManager
from aimcoach.controller.xinput import ERROR_SUCCESS
from tests.test_controller import Collector, make_cfg

ERROR_DEVICE_NOT_CONNECTED = 1167
REAL = (0x045E, 0x02FD)      # Xbox One S pad
VIRTUAL = (0x045E, 0x028E)   # Xbox 360 ids, which Steam Input and ViGEm also report


class MultiPad:
    """Pads in several slots. Every poll of a connected slot gets a new report whose
    packet number goes up by `step`. battery(t) gives (connection, level)."""

    def __init__(self, pads, step=1, battery=lambda t: ("wireless", "full")):
        self.pads = dict(pads)
        self.step = step
        self.battery_fn = battery
        self.packets = {s: 0 for s in self.pads}
        self.t0 = time.perf_counter()

    def get_state(self, slot, st):
        if slot not in self.pads:
            return ERROR_DEVICE_NOT_CONNECTED, st
        self.packets[slot] += self.step
        st.dwPacketNumber = self.packets[slot]
        st.Gamepad.sThumbRX = self.packets[slot] % 100
        return ERROR_SUCCESS, st

    def battery(self, slot):
        return self.battery_fn(time.perf_counter() - self.t0)

    def describe(self, slot):
        vid, pid = self.pads[slot]
        conn, level = self.battery(slot)
        return {"slot": slot, "backend": "xinput", "dll": "fake", "vid": vid, "pid": pid, "subtype": None,
                "connection": conn, "battery": level, "name": f"pad {vid:04X}:{pid:04X}"}


def run_logger(fake, seconds, slot="auto"):
    out, stop = Collector(), threading.Event()
    t = threading.Thread(target=logger_proc.run, args=(out, stop, 1000, slot, 4),
                         kwargs={"xinput_factory": lambda: fake}, daemon=True)
    t.start()
    t.join(seconds)
    stop.set()
    t.join(2)
    return out


def events(out, kind):
    return [e for _, e in out.of("event") if e["kind"] == kind]


class TimingTests(unittest.TestCase):
    """F11: timing under load must be visible."""

    def test_stats_report_p99_gap_and_skipped_reports(self):
        out = run_logger(MultiPad({0: REAL}, step=3), 1.6)
        stats = [s for _, s in out.of("stats")]
        self.assertTrue(stats)
        self.assertIn("p99_gap_ms", stats[-1])
        self.assertGreater(stats[-1]["skipped"], 500)   # every report skipped 2 packet numbers

    def test_stall_threshold_is_4_ms(self):
        self.assertEqual(DEFAULTS["controller"]["stall_warn_ms"], 4)

    def test_timing_summary_over_a_test(self):
        with tempfile.TemporaryDirectory() as d:
            mgr = ControllerManager(make_cfg(Path(d)))
            try:
                for i, (gap, p99, stalls, skipped) in enumerate([(9.0, 2.0, 3, 1), (1.5, 1.2, 0, 0), (30.0, 9.0, 5, 7)]):
                    mgr._handle("stats", {"poll_hz": 1000, "worst_gap_ms": gap, "p99_gap_ms": p99,
                                          "stalls": stalls, "skipped": skipped, "t_ns": (i + 1) * 1_000_000_000})
                s = mgr.timing_between(500_000_000, 2_500_000_000)   # the first two seconds only
            finally:
                mgr._db.close()
        self.assertEqual(s, {"worst_gap_ms": 9.0, "p99_gap_ms": 2.0, "stalls": 3, "skipped": 1, "seconds": 2})


class SlotChoiceTests(unittest.TestCase):
    """F13: virtual pads report as Xbox pads; list every slot and let the owner pin one."""

    def test_auto_prefers_a_real_pad_over_a_maybe_virtual_one(self):
        out = run_logger(MultiPad({0: VIRTUAL, 1: REAL}), 1.3)
        conn = events(out, "connected")
        self.assertTrue(conn)
        self.assertEqual(conn[0]["slot"], 1)

    def test_slots_event_lists_every_connected_pad(self):
        with mock.patch.object(logger_proc, "SLOTS_NS", 200_000_000):
            out = run_logger(MultiPad({0: VIRTUAL, 1: REAL}), 1.5)
        lists = events(out, "slots")
        self.assertTrue(lists)
        slots = {s["slot"]: s for s in lists[-1]["slots"]}
        self.assertEqual(set(slots), {0, 1})
        self.assertTrue(slots[0]["maybe_virtual"])
        self.assertFalse(slots[1]["maybe_virtual"])

    def test_set_slot_respawns_once_with_the_new_slot(self):
        with tempfile.TemporaryDirectory() as d:
            mgr = ControllerManager(make_cfg(Path(d)))
            try:
                with mock.patch.object(mgr, "_spawn") as spawn, mock.patch.object(mgr, "stop"):
                    self.assertTrue(mgr.set_slot(3)["ok"])
                    self.assertEqual(mgr.logger_slot, 2)
                    self.assertEqual(spawn.call_count, 1)
                    self.assertFalse(mgr.set_slot(5)["ok"])
                    self.assertTrue(mgr.set_slot("auto")["ok"])
                    self.assertEqual(mgr.logger_slot, "auto")
                    # The old logger's reader noticing its pipe closed must not start a second logger.
                    spawn.reset_mock()
                    mgr._logger_ended(gen=mgr._gen - 1)
                    self.assertEqual(spawn.call_count, 0)
            finally:
                mgr._db.close()


class BatteryTests(unittest.TestCase):
    """F29: battery was read only on connect."""

    def test_battery_is_refreshed(self):
        fake = MultiPad({0: REAL}, battery=lambda t: ("wireless", "full" if t < 0.6 else "low"))
        with mock.patch.object(logger_proc, "BATTERY_NS", 300_000_000):
            out = run_logger(fake, 1.8)
        self.assertIn("low", [e["battery"] for e in events(out, "battery")])


class SlotNumberingTests(unittest.TestCase):
    """F25: slots are 1-4 everywhere, as on the pad's player light."""

    def load(self, text):
        d = tempfile.mkdtemp()
        (Path(d) / "config.toml").write_text(text, encoding="utf-8")
        return load_config(Path(d) / "config.toml", root=Path(d)), d

    def test_config_slot_is_1_to_4(self):
        with self.assertRaises(ConfigError):
            self.load("[controller]\nslot = 0\n")
        cfg, d = self.load("[controller]\nslot = 4\n")
        cfg.ensure_dirs()
        db.init_db(cfg.db_path).close()
        mgr = ControllerManager(cfg)
        try:
            self.assertEqual(mgr.logger_slot, 3)
        finally:
            mgr._db.close()


class DeviceIdentityTests(unittest.TestCase):
    """F12: the NULL-id upsert must be one statement; old duplicates are merged."""

    def test_null_id_upsert_gives_one_row_under_concurrency(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.db"
            db.init_db(path).close()
            rounds, workers = 40, 6
            barrier = threading.Barrier(workers)

            def work():
                c = db.connect(path)
                try:
                    for i in range(rounds):
                        barrier.wait()
                        db.upsert_device(c, f"b{i}", None, None, "clone", "wired")
                finally:
                    c.close()

            ts = [threading.Thread(target=work) for _ in range(workers)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            c = sqlite3.connect(path)
            n = c.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
            c.close()
        self.assertEqual(n, rounds)

    def test_migration_merges_duplicate_null_devices(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.db"
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:1]):
                c = db.init_db(path)
            for _ in range(2):
                c.execute("INSERT INTO devices (backend, vid, pid, name, first_seen, last_seen) "
                          "VALUES ('xinput', NULL, NULL, 'clone', 1, 2)")
            for dev in (1, 2):
                c.execute("INSERT INTO deadzone_tests (device_id, created_at, duration_s, reports, status) "
                          "VALUES (?, 1, 10, 5, 'ok')", (dev,))
            c.commit()
            c.close()
            c = db.init_db(path)
            devs = c.execute("SELECT id FROM devices").fetchall()
            owners = {r[0] for r in c.execute("SELECT device_id FROM deadzone_tests")}
            cols = [r[1] for r in c.execute("PRAGMA table_info(rate_tests)")]
            c.close()
        self.assertEqual(len(devs), 1)
        self.assertEqual(owners, {devs[0][0]})
        self.assertIn("at_least", cols)


class LiveRateTests(unittest.TestCase):
    """F17: a resting stick that wobbles must not be reported as a slow pad."""

    def mgr_with(self, d, samples):
        mgr = ControllerManager(make_cfg(Path(d)))
        mgr.recent.extend(samples)
        return mgr

    def test_resting_wobble_gives_no_live_rate(self):
        now = time.perf_counter_ns()
        wobble = [(now - 2_000_000_000 + i * 16_000_000, i, 0, 0, 0, 0, 0, 600 + (i % 2) * 40, 0) for i in range(120)]
        with tempfile.TemporaryDirectory() as d:
            mgr = self.mgr_with(d, wobble)
            try:
                self.assertIsNone(mgr.live_rate())
            finally:
                mgr._db.close()

    def test_moving_stick_gives_a_rate(self):
        now = time.perf_counter_ns()
        moving = [(now - 2_000_000_000 + i * 8_000_000, i, 0, 0, 0, 0, 0, 20000 - (i % 2) * 400, 0) for i in range(240)]
        with tempfile.TemporaryDirectory() as d:
            mgr = self.mgr_with(d, moving)
            try:
                self.assertAlmostEqual(mgr.live_rate()["median_hz"], 125, delta=1)
            finally:
                mgr._db.close()

    def test_rate_test_stores_at_least(self):
        with tempfile.TemporaryDirectory() as d:
            c = db.init_db(Path(d) / "t.db")
            dev = db.upsert_device(c, "xinput", *REAL, "pad", "wired")
            db.save_rate(c, dev, "wired", {"median_hz": 900, "fast_hz": 1000, "reports": 5000, "at_least": True})
            row = db.rate_history(c, dev)[0]
            c.close()
        self.assertEqual(row["at_least"], 1)


if __name__ == "__main__":
    unittest.main()
