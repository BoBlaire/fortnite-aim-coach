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
