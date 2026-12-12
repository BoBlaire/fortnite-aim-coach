import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aimcoach import db
from aimcoach.analysis import deadzone as dz
from aimcoach.config import ConfigError, load_config

MS = 1_000_000


class ConfigTests(unittest.TestCase):
    def test_defaults_load(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = load_config(Path(d) / "missing.toml", root=Path(d))
            self.assertEqual(cfg.get("dashboard", "host"), "127.0.0.1")

    def test_dashboard_must_stay_local(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            p.write_text('[dashboard]\nhost = "0.0.0.0"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(p, root=Path(d))

    def test_project_config_is_valid(self):
        load_config()


class DbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_device_upsert_and_label(self):
        a = db.upsert_device(self.conn, "xinput", 0x045E, 0x02E0, "Xbox One S", "wireless")
        b = db.upsert_device(self.conn, "xinput", 0x045E, 0x02E0, "Xbox One S", "wired")
        self.assertEqual(a, b)
        db.set_label(self.conn, a, "  Xbox pad  ")
        dev = db.list_devices(self.conn)[0]
        self.assertEqual(dev["display"], "Xbox pad")
        self.assertEqual(dev["connection"], "wired")

    def test_unknown_ids_are_one_device(self):
        a = db.upsert_device(self.conn, "xinput", None, None, "XInput gamepad", "unknown")
        b = db.upsert_device(self.conn, "xinput", None, None, "XInput gamepad", "unknown")
        self.assertEqual(a, b)

    def test_deadzone_roundtrip(self):
        dev = db.upsert_device(self.conn, "xinput", 1, 2, "pad", "wired")
        res = dz.analyze([(0, 0, 0, 0, 0, 100, 0, 2500, 0)], t_end_ns=1000 * MS)
        db.save_deadzone(self.conn, dev, res)
        last = db.latest_deadzone(self.conn, dev)
        self.assertEqual(last["right_rec"], res["right"]["recommended_pct"])
        self.assertEqual(last["details"]["right"]["peak_pct"], res["right"]["peak_pct"])

    def test_reopen_keeps_schema_version(self):
        path = Path(self.tmp.name) / "t.db"
        db.init_db(path).close()
        c = db.connect(path)
        try:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], len(db.MIGRATIONS))
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main()


class MigrationSafetyTests(unittest.TestCase):
    """F8: a migration either applies completely or not at all."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "t.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_failed_migration_leaves_nothing_behind(self):
        broken = db.MIGRATIONS[0] + "\nTHIS IS NOT SQL;"
        with mock.patch.object(db, "MIGRATIONS", [broken]):
            with self.assertRaises(sqlite3.Error):
                db.init_db(self.path)
        conn = sqlite3.connect(self.path)
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertEqual(tables, [])
        db.init_db(self.path).close()  # the fixed code can still upgrade it

    def test_newer_database_is_refused(self):
        conn = sqlite3.connect(self.path)
        conn.execute(f"PRAGMA user_version = {len(db.MIGRATIONS) + 3}")
        conn.close()
        with self.assertRaises(db.StorageError) as cm:
            db.init_db(self.path)
        self.assertIn("newer", str(cm.exception))

    def test_corrupt_file_gives_a_clear_error(self):
        self.path.write_bytes(b"this is not a database at all" * 100)
        with self.assertRaises(db.StorageError) as cm:
            db.init_db(self.path)
        self.assertIn(str(self.path), str(cm.exception))


class StrictConfigTests(unittest.TestCase):
    """F18: every key is checked; nothing broken gets through, nothing crashes."""

    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            p.write_text(text, encoding="utf-8")
            return load_config(p, root=Path(d))

    def assertRejected(self, text, *words):
        with self.assertRaises(ConfigError) as cm:
            self.load(text)
        for w in words:
            self.assertIn(w, str(cm.exception))

    def test_wrong_types(self):
        self.assertRejected('[controller]\npoll_hz = "1000"\n', "controller.poll_hz")
        self.assertRejected('controller = 5\n', "controller")
        self.assertRejected('[dashboard]\nport = "x"\n', "dashboard.port")
        self.assertRejected('[deadzone]\nstart_pct = 5.5\n', "deadzone.start_pct", "whole")
        self.assertRejected('[capture]\ndelete_video_after_analysis = 1\n', "capture.delete_video_after_analysis")

    def test_bad_toml(self):
        self.assertRejected('[controller\npoll_hz = 1000\n', "TOML")

    def test_host_must_be_exactly_127_0_0_1(self):
        for host in ("::1", "127.0.0.2", "localhost"):
            self.assertRejected(f'[dashboard]\nhost = "{host}"\n', "127.0.0.1")
        self.assertEqual(self.load('[dashboard]\nhost = "127.0.0.1"\n').get("dashboard", "host"), "127.0.0.1")

    def test_ranges(self):
        self.assertRejected('[controller]\nlive_buffer_s = -1\n', "controller.live_buffer_s")
        self.assertRejected('[dashboard]\nport = 80\n', "dashboard.port")
        self.assertRejected('[dashboard]\nopen_in = "firefox"\n', "dashboard.open_in")
        self.assertRejected('[deadzone]\nmoved_abort_pct = 3\n', "moved_abort_pct")

    def test_unknown_sections_and_keys(self):
        self.assertRejected('[deadzon]\nstart_pct = 5\n', "deadzon")
        self.assertRejected('[controller]\npoll_hertz = 1000\n', "controller.poll_hertz")

    def test_backend_key_is_gone(self):
        """F28: the dead controller.backend key."""
        self.assertNotIn("backend", load_config().raw["controller"])
