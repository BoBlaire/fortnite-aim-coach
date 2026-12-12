"""Dashboard server (review Batch 2 on): connections, logging."""

import http.client
import logging
import logging.handlers
import sqlite3
import tempfile
import threading
import time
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


class LiveServer:
    """The real handler on a free port, with a temp database and the fake manager."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(Path(self.tmp.name))
        self.app = server.App(self.cfg, FakeManager())
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.app))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.t.start()
        return self

    def raw(self, request: bytes, timeout=3.0) -> bytes:
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=timeout) as s:
            s.sendall(request)
            out = b""
            while True:
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                out += chunk
            return out

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": f"127.0.0.1:{self.port}", "X-Aim": "1", "Content-Type": "application/json"} | (headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.t.join(5)
        self.app.close_conn()
        self.tmp.cleanup()


class RequestHardeningTests(unittest.TestCase):
    """F19: bad requests get a clear 4xx, never a stuck thread or a Python error."""

    def test_negative_content_length_is_refused_at_once(self):
        with LiveServer() as srv:
            t0 = time.monotonic()
            out = srv.raw(f"POST /api/job/cancel HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\nX-Aim: 1\r\n"
                          "Content-Length: -5\r\nConnection: close\r\n\r\n".encode())
            self.assertTrue(out.startswith(b"HTTP/1.0 400") or out.startswith(b"HTTP/1.1 400"), out[:60])
            self.assertLess(time.monotonic() - t0, 2.5)

    def test_bad_bodies_and_ids(self):
        with LiveServer() as srv:
            r, _ = srv.request("POST", "/api/device/1/label", body="[1, 2]")
            self.assertEqual(r.status, 400)
            r, _ = srv.request("POST", "/api/device/abc/label", body='{"label": "x"}')
            self.assertEqual(r.status, 400)
            r, _ = srv.request("POST", "/api/device/999/label", body='{"label": "x"}')
            self.assertEqual(r.status, 404)
            r, data = srv.request("POST", "/api/device/1/label", body="{not json")
            self.assertEqual(r.status, 400)
            self.assertNotIn(b"Traceback", data)

    def test_backslash_and_drive_paths_are_refused(self):
        with LiveServer() as srv:
            for path in ("/..%5C..%5Cconfig.toml", "/C:/Windows/win.ini", "/vendor%5C..%5C..%5Cconfig.toml"):
                r, _ = srv.request("GET", path)
                self.assertEqual(r.status, 404, path)
            out = srv.raw(f"GET /a\\..\\..\\config.toml HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\nConnection: close\r\n\r\n".encode())
            self.assertIn(b" 404 ", out.split(b"\r\n", 1)[0])

    def test_security_headers(self):
        with LiveServer() as srv:
            for path in ("/", "/api/status", "/app.js"):
                r, _ = srv.request("GET", path)
                csp = r.getheader("Content-Security-Policy") or ""
                self.assertIn("frame-ancestors 'none'", csp, path)
                self.assertIn("script-src 'self'", csp, path)
                self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff", path)
                self.assertEqual(r.getheader("X-Frame-Options"), "DENY", path)

    def test_page_has_no_inline_script(self):
        html = (server.WEB / "index.html").read_text(encoding="utf-8")
        import re
        inline = [m for m in re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S) if "src=" not in m[0] or m[1].strip()]
        self.assertEqual(inline, [])


class PortInUseTests(unittest.TestCase):
    """F20: only open the existing page if the thing on the port is really the aim coach."""

    def test_other_program_on_the_port(self):
        from http.server import BaseHTTPRequestHandler

        class Other(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"<h1>some other app</h1>"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                cfg = make_cfg(Path(d))
                with mock.patch("aimcoach.server.open_window") as ow, mock.patch("aimcoach.server.ControllerManager") as cm:
                    rc = server.serve(cfg, open_window_flag=True, port=other.server_address[1])
                self.assertEqual(rc, 2)
                ow.assert_not_called()
                cm.assert_not_called()
        finally:
            other.shutdown()
            other.server_close()

    def test_aim_coach_already_running(self):
        with LiveServer() as srv:
            with mock.patch("aimcoach.server.open_window") as ow, mock.patch("aimcoach.server.ControllerManager") as cm:
                rc = server.serve(srv.cfg, open_window_flag=True, port=srv.port)
            self.assertEqual(rc, 0)
            ow.assert_called_once()
            cm.assert_not_called()


class WindowWatchTests(unittest.TestCase):
    """F9: stop when the dashboard has been gone a while, not when Edge's launcher exits."""

    def test_stops_only_after_the_last_page_is_gone_for_the_grace_time(self):
        with tempfile.TemporaryDirectory() as d:
            app = server.App(make_cfg(Path(d)), FakeManager())
            self.assertFalse(app.window_gone(now=100.0, grace=10))     # no page has connected yet
            app.client_joined(now=101.0)
            app.client_joined(now=102.0)                                  # two tabs
            app.client_left(now=103.0)
            self.assertFalse(app.window_gone(now=200.0, grace=10))     # one still open
            app.client_left(now=204.0)
            self.assertFalse(app.window_gone(now=210.0, grace=10))     # a reload looks like this
            app.client_joined(now=211.0)
            app.client_left(now=212.0)
            self.assertFalse(app.window_gone(now=221.0, grace=10))
            self.assertTrue(app.window_gone(now=222.5, grace=10))
            app.close_conn()
