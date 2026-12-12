"""Dashboard server (review Batch 2 on): connections, logging."""

import http.client
import logging
import logging.handlers
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from aimcoach import db, server
from aimcoach.__main__ import setup_logging
from aimcoach.config import load_config


class FakeManager:
    state = "none"
    message = ""
    device = None
    latest = None
    stats: dict = {}

    def snapshot(self):
        return {"state": self.state, "message": self.message, "device": None, "stats": {}, "latest": None}

    def live_rate(self, seconds=3.0):
        return None

    def timing_between(self, t0, t1):
        return {"worst_gap_ms": 1.2, "p99_gap_ms": 1.0, "stalls": 0, "skipped": 0, "seconds": 10}


def make_cfg(d: Path):
    (d / "config.toml").write_text("", encoding="utf-8")
    cfg = load_config(d / "config.toml", root=d)
    cfg.ensure_dirs()
    db.init_db(cfg.db_path).close()
    return cfg


class ConnectionTests(unittest.TestCase):
    def test_request_threads_close_their_connections(self):
        """F26: one sqlite connection per request thread, closed when the request ends."""
        made = []
        real_connect = db.connect

        def recording_connect(path):
            c = real_connect(path)
            made.append(c)
            return c

        with tempfile.TemporaryDirectory() as d:
            cfg = make_cfg(Path(d))
            app = server.App(cfg, FakeManager())
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app))
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with mock.patch("aimcoach.server.db.connect", side_effect=recording_connect):
                    for path in ("/api/devices", "/api/deadzone"):
                        c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                        c.request("GET", path, headers={"Host": f"127.0.0.1:{httpd.server_address[1]}"})
                        r = c.getresponse()
                        r.read()
                        self.assertEqual(r.status, 200, path)
                        c.close()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                t.join(5)
        self.assertTrue(made, "no connection was opened")
        still_open = []
        for c in made:
            try:
                c.execute("SELECT 1")
                still_open.append(c)
            except sqlite3.ProgrammingError:
                pass
        for c in still_open:
            c.close()
        self.assertEqual(len(still_open), 0, f"{len(still_open)} of {len(made)} connections were left open")


class LoggingTests(unittest.TestCase):
    def test_log_file_rotates(self):
        """F26: the log file must not grow forever."""
        root = logging.getLogger()
        before = list(root.handlers)
        with tempfile.TemporaryDirectory() as d:
            cfg = make_cfg(Path(d))
            try:
                setup_logging(cfg)
                added = [h for h in root.handlers if h not in before]
                files = [h for h in added if isinstance(h, logging.FileHandler)]
                self.assertTrue(files)
                self.assertTrue(all(isinstance(h, logging.handlers.RotatingFileHandler) and h.maxBytes > 0
                                    for h in files))
            finally:
                for h in root.handlers[:]:
                    if h not in before:
                        root.removeHandler(h)
                        h.close()


if __name__ == "__main__":
    unittest.main()


class DeadzoneJobTests(unittest.TestCase):
    def test_flick_phase_comes_first_and_feeds_the_analysis(self):
        """F3: hold and flick, then put down and rest; releases go into the result."""
        MS = 1_000_000
        flick = [(i * 1200 * MS + d, 0, 0, 0, 0, 0, 0, x, 0) for i in range(8) for d, x in ((0, 30000), (120 * MS, 1500))]
        rest = [(0, 0, 0, 0, 0, 0, 0, 300, 0)]
        phases = []

        class Rec:
            def __init__(self, t_end):
                self.t_start, self.t_end = 0, t_end

        with tempfile.TemporaryDirectory() as d:
            cfg = make_cfg(Path(d))
            app = server.App(cfg, FakeManager())
            app.job = {"phase": "starting"}

            def fake_record(seconds, phase, message):
                phases.append(phase)
                if phase == "flicking":
                    return flick, Rec(10_000 * MS), {"device_id": 1, "name": "pad"}
                return rest, Rec(10_000 * MS), {"device_id": 1, "name": "pad"}

            with mock.patch.object(app, "_record", side_effect=fake_record), \
                 mock.patch.object(app, "_wait"), mock.patch.object(app, "_phase", side_effect=lambda p, *a, **k: phases.append(p)), \
                 mock.patch("aimcoach.server.db.save_deadzone", return_value=7):
                result = app._deadzone_job()
            app.close_conn()
        self.assertEqual(phases, ["flicking", "letgo", "recording"])
        self.assertEqual(result["right"]["release_count"], 8)
        self.assertEqual(result["right"]["recommended_pct"], 6)   # 1500 raw = 4.58% + 1 -> 6
        self.assertTrue(result["saved"])
        self.assertEqual(result["timing"]["seconds"], 10)   # F11: logger timing kept with each test
