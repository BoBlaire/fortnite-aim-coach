import tempfile
import unittest
from pathlib import Path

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
