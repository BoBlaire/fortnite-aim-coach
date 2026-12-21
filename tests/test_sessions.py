"""Milestone 2: screen capture + sync, sessions, hotkeys, nothing live during play (F15)."""

import ctypes
import http.client
import json
import os
import subprocess
import sys
import textwrap
import struct
import tempfile
import threading
import time
import unittest
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path

from aimcoach import db, server, sessions
from aimcoach.capture import frames as fr
from aimcoach.capture import worker
from aimcoach.capture.manager import CaptureError
from aimcoach.config import ConfigError, load_config
from aimcoach.hotkeys import VK, HotkeyWatcher
from tests.capture_fakes import FakeCapture, LiveManager
from tests.test_controller import ROOT

MS = 1_000_000
S = 1_000_000_000


def frames_at(gaps_ms, start=10 * S, acc=None):
    t, out = start, []
    for i, g in enumerate(gaps_ms):
        t += int(g * MS)
        out.append((t, t + MS, (acc or {}).get(i, 1)))
    return out


class FrameSummaryTests(unittest.TestCase):
    def test_steady_recording(self):
        recs = frames_at([6] * 165)
        s = fr.summarise(recs, 10 * S, 10 * S + S, 165, 25)
        self.assertEqual(s["frames"], 165)
        self.assertAlmostEqual(s["fps"], 165, delta=0.5)
        self.assertEqual((s["missed"], s["big_gap_count"], s["clock_errors"], s["outside"]), (0, 0, 0, 0))
        self.assertAlmostEqual(s["gap_ms"]["median"], 6.0, places=1)
        self.assertEqual(s["age_ms"]["median"], 1.0)
        self.assertEqual(fr.capture_warnings(s), [])

    def test_big_gap_missed_and_low_fps_are_reported_with_times(self):
        gaps = [6] * 50 + [80] + [6] * 50
        recs = frames_at(gaps, acc={10: 4})
        s = fr.summarise(recs, 10 * S, recs[-1][0], 165, 25)
        self.assertEqual(s["missed"], 3)
        self.assertEqual(s["big_gap_count"], 1)
        self.assertAlmostEqual(s["big_gaps"][0]["at_s"], 0.3, places=2)
        w = " ".join(fr.capture_warnings(s))
        self.assertIn("merged 3 frames", w)
        self.assertIn("longest 80 ms, at 0:00", w)
        self.assertNotIn("new frames per second", w)            # 148.5/s is fine (above 80% of 165)
        slow = frames_at([12] * 80)
        w = " ".join(fr.capture_warnings(fr.summarise(slow, 10 * S, slow[-1][0], 165, 25)))
        self.assertIn("Only 83.3 new frames per second (expected about 165)", w)

    def test_the_frame_on_screen_at_the_start_isnt_a_clock_error(self):
        recs = [(10 * S - 2 * MS, 10 * S + MS, 1)] + frames_at([6] * 10)
        s = fr.summarise(recs, 10 * S, 10 * S + 100 * MS, 165, 25)
        self.assertEqual(s["outside"], 0)
        self.assertEqual(s["gap_ms"]["max"], 40.0)    # the quiet tail after the last frame

    def test_frames_after_the_end_are_trimmed(self):
        recs = frames_at([6] * 10)
        end = recs[6][0]
        self.assertEqual(len(fr.trim_after(recs, end)), 7)
        self.assertEqual(fr.trim_after([], end), [])

    def test_a_frame_before_it_was_presented_is_a_clock_error(self):
        s = fr.summarise([(10 * S + MS, 10 * S, 1)], 10 * S, 11 * S, 165, 25)
        self.assertEqual(s["clock_errors"], 1)
        self.assertTrue(any("don't fit" in w for w in fr.capture_warnings(s)))

    def test_no_frames(self):
        s = fr.summarise([], 0, S, 165, 25)
        self.assertEqual(fr.capture_warnings(s), ["No frames were recorded. Is the game on the main monitor?"])

    def test_pack_round_trip_and_still_choice(self):
        recs = frames_at([6] * 5)
        self.assertEqual(fr.unpack(fr.pack(recs)), recs)
        self.assertEqual(fr.still_indexes(100, 4), [12, 37, 62, 87])
        self.assertEqual(fr.still_indexes(2, 12), [0, 1])
        self.assertEqual(fr.still_indexes(0, 12), [])

    def test_png_is_valid_and_rgb(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.png"
            bgr = bytes([10, 20, 30]) * 4            # 2x2, blue=10 green=20 red=30
            fr.write_png(p, bgr, 2, 2)
            data = p.read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        w, h = struct.unpack(">II", data[16:24])
        self.assertEqual((w, h), (2, 2))
        start = data.index(b"IDAT") + 4
        length = struct.unpack(">I", data[start - 8:start - 4])[0]
        rows = zlib.decompress(data[start:start + length])
        self.assertEqual(rows[:7], b"\x00" + bytes([30, 20, 10]) * 2)


class ClockTests(unittest.TestCase):
    def test_perf_counter_ns_is_query_performance_counter(self):
        """The sync rests on this: controller times (perf_counter_ns) and frame times
        (QueryPerformanceCounter ticks -> ns) are one clock."""
        freq, ticks = ctypes.c_int64(), ctypes.c_int64()
        ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(freq))
        for _ in range(100):
            a = time.perf_counter_ns()
            ctypes.windll.kernel32.QueryPerformanceCounter(ctypes.byref(ticks))
            b = time.perf_counter_ns()
            q = ticks.value * 1_000_000_000 // freq.value
            self.assertLessEqual(a - 1000, q)        # within 1 µs of rounding
            self.assertLessEqual(q, b + 1000)


class FakeSource:
    def __init__(self, script, crop=8, warnings=None):
        self.script = list(script)
        self.size = fr.frame_bytes(crop)
        self.pending_warnings = list(warnings or [])
        self.warmups = 0

    def grab(self):
        if not self.script:
            return None
        item = self.script.pop(0)
        if item in (None, worker.POINTER_ONLY):
            return item
        present, acc = item
        return bytes(self.size), present, acc

    def take_warnings(self):
        out, self.pending_warnings = self.pending_warnings, []
        return out


class Flag:
    def __init__(self, after=None):
        self.after, self.calls = after, 0

    def is_set(self):
        self.calls += 1
        return self.after is not None and self.calls > self.after


class CaptureLoopTests(unittest.TestCase):
    def test_writes_new_images_only_and_counts_missed(self):
        src = FakeSource([(100, 1), None, worker.POINTER_ONLY, (200, 3), (300, 1)], warnings=[(150, "lost")])
        sent = []
        with tempfile.TemporaryDirectory() as d:
            out = worker.capture_loop(src, Flag(after=0), Flag(after=8), Path(d), 8, sent.append, sleep=lambda s: None)
            raw = (Path(d) / "frames.raw").read_bytes()
            idx = fr.unpack((Path(d) / "frames.idx").read_bytes())
        self.assertEqual(out["frames"], 3)
        self.assertEqual(out["pointer_only"], 1)
        self.assertEqual(len(raw), 3 * fr.frame_bytes(8))
        self.assertEqual([r[0] for r in idx], [100, 200, 300])
        self.assertEqual([r[2] for r in idx], [1, 3, 1])
        self.assertTrue(all(got >= 0 for _, got, _ in idx))
        self.assertEqual(out["warnings"], [{"t_ns": 150, "message": "lost"}])
        self.assertIn({"kind": "warning", "t_ns": 150, "message": "lost"}, sent)

    def test_stop_before_start_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            out = worker.capture_loop(FakeSource([]), Flag(), Flag(after=0), Path(d), 8, lambda m: None,
                                      sleep=lambda s: None)
            self.assertIsNone(out)
            self.assertFalse((Path(d) / "frames.raw").exists())

    def test_wrong_frame_size_fails_loudly(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                worker.capture_loop(FakeSource([(1, 1)], crop=4), Flag(after=0), Flag(after=5), Path(d), 8,
                                    lambda m: None, sleep=lambda s: None)


class CaptureProcessTests(unittest.TestCase):
    """CaptureProcess with real spawned processes and fake capture targets."""

    def run_case(self, target, steps):
        # In its own Python: spawn re-imports __main__, which under unittest is the test run.
        with tempfile.TemporaryDirectory() as d:
            script = Path(d) / "script.py"
            script.write_text(textwrap.dedent(f"""
                import json, time
                from aimcoach.capture.manager import CaptureProcess, CaptureError
                from tests import capture_fakes as F
                if __name__ == "__main__":
                    cap = CaptureProcess(r"{d}", 64, target=F.{target})
                    out = {{}}
                    try:
                        out["ready"] = cap.open(timeout=20) is not None
                        {steps}
                    except CaptureError as e:
                        out["open_error"] = str(e)
                    print(json.dumps(out))
                """), encoding="utf-8")
            p = subprocess.Popen([sys.executable, "-X", "utf8", str(script)], cwd=d,
                                 env=dict(os.environ, PYTHONPATH=str(ROOT)),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            so, se = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, se)
        return json.loads(so.strip().splitlines()[-1])

    def test_normal_run(self):
        out = self.run_case("target_ok", "cap.start(); time.sleep(0.2); s = cap.stop(); "
                                         "out.update(frames=s['frames'], error=cap.error, warnings=len(cap.warnings))")
        self.assertTrue(out["ready"])
        self.assertGreater(out["frames"], 5)
        self.assertIsNone(out["error"])
        self.assertEqual(out["warnings"], 1)

    def test_start_failure_is_reported(self):
        out = self.run_case("target_fail_start", "")
        self.assertIn("no screen", out["open_error"])

    def test_a_crash_mid_run_sets_error(self):
        out = self.run_case("target_dies", "cap.start(); time.sleep(1.0); out['error'] = cap.error; "
                                           "out['summary'] = cap.stop()")
        self.assertIn("unexpectedly", out["error"])
        self.assertIsNone(out["summary"])


def session_cfg(d: Path, extra: str = ""):
    (d / "config.toml").write_text("[session]\ncountdown_s = 0\nbeeps = false\n"
                                   "[capture]\ncrop_px = 64\nkeep_recordings = 1\nkeep_sample_frames = 3\n" + extra,
                                   encoding="utf-8")
    cfg = load_config(d / "config.toml", root=d)
    cfg.ensure_dirs()
    db.init_db(cfg.db_path).close()
    return cfg


class SessionHarness:
    def __init__(self, capture_kw=None, extra=""):
        self.capture_kw = capture_kw or {}
        self.extra = extra

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = session_cfg(Path(self.tmp.name), self.extra)
        c = db.connect(self.cfg.db_path)
        dev = db.upsert_device(c, "xinput", 0x045E, 0x02E0, "pad", "wireless")
        c.close()
        self.mgr = LiveManager(dev)
        self.app = server.App(self.cfg, self.mgr)
        self.app.capture_available = lambda: (True, "")
        self.caps = []

        def factory(folder, crop):
            cap = FakeCapture(folder, crop, **self.capture_kw)
            self.caps.append(cap)
            return cap
        self.app.capture_factory = factory
        return self

    def run(self, length_s, during=None):
        self.app.job = {"kind": "session", "phase": "starting"}
        box = {}

        def go():
            try:
                box["result"] = self.app._session_job({"map": "2653-4796-4758", "game_version": "v33",
                                                       "length_s": length_s})
            except BaseException as e:  # noqa: BLE001
                box["error"] = e
            finally:
                self.app.job["phase"] = "done"
                self.app.close_conn()
        t = threading.Thread(target=go)
        t.start()
        if during:
            during(self)
        t.join(30)
        return box

    def wait_phase(self, phase, timeout=5):
        end = time.time() + timeout
        while time.time() < end and self.app.job.get("phase") != phase:
            time.sleep(0.01)

    def folders(self):
        return sorted(p.name for p in self.cfg.sessions_dir.iterdir()) if self.cfg.sessions_dir.exists() else []

    def __exit__(self, *a):
        self.mgr.close()
        self.app.close_conn()
        self.tmp.cleanup()


class SessionJobTests(unittest.TestCase):
    def test_a_session_saves_both_timelines_on_one_clock(self):
        with SessionHarness() as h:
            box = h.run(1.0)
            self.assertNotIn("error", box, box.get("error"))
            r = box["result"]
            c = db.connect(h.cfg.db_path)
            s = db.get_session(c, r["id"], with_data=True)
            c.close()
            samples = sessions.unpack_samples(s["data"]["samples"])
            recs = fr.unpack(s["data"]["frames"])
            t0 = s["data"]["t_start_ns"]
            folder = h.cfg.sessions_dir / s["folder"]
            self.assertEqual(s["stopped_by"], "time")
            self.assertAlmostEqual(s["length_s"], 1.0, delta=0.2)
            self.assertEqual(s["map"], "2653-4796-4758")
            self.assertEqual(s["game_version"], "v33")
            self.assertGreater(s["frames"], 50)
            self.assertGreater(s["reports"], 50)
            # one clock: every report and every frame falls inside the recording
            t1 = t0 + int(s["length_s"] * S) + 10 * MS      # length_s is stored to 10 ms
            self.assertTrue(all(t0 <= x[0] <= t1 for x in samples))
            self.assertTrue(all(t0 - 50 * MS <= x[0] <= t1 for x in recs))
            self.assertEqual(s["details"]["capture"]["clock_errors"], 0)
            self.assertEqual(len(s["details"]["stills"]), 3)
            self.assertTrue((folder / "frames.raw").exists())
            self.assertFalse((folder / "frames.idx").exists())       # times live in the database now
            self.assertEqual(len(sessions.stills_of(folder)), 3)

    def test_stop_early_keeps_the_session(self):
        def during(h):
            h.wait_phase("recording")
            time.sleep(0.3)
            self.assertTrue(h.app.stop_session("hotkey")["ok"])
        with SessionHarness() as h:
            box = h.run(20, during)
            self.assertNotIn("error", box)
            c = db.connect(h.cfg.db_path)
            s = db.get_session(c, box["result"]["id"])
            c.close()
            self.assertEqual(s["stopped_by"], "hotkey")
            self.assertLess(s["length_s"], 2)
            self.assertEqual(s["planned_s"], 20)

    def test_cancel_throws_it_away(self):
        def during(h):
            h.wait_phase("recording")
            time.sleep(0.2)
            h.app.cancel_job()
        with SessionHarness() as h:
            box = h.run(20, during)
            self.assertEqual(str(box.get("error")), "cancelled")
            self.assertEqual(h.folders(), [])
            c = db.connect(h.cfg.db_path)
            self.assertEqual(db.list_sessions(c), [])
            c.close()

    def test_controller_unplugged_mid_run_saves_what_was_recorded(self):
        def during(h):
            h.wait_phase("recording")
            time.sleep(0.3)
            h.mgr.drop()
        with SessionHarness() as h:
            box = h.run(20, during)
            c = db.connect(h.cfg.db_path)
            s = db.get_session(c, box["result"]["id"])
            c.close()
            self.assertEqual((s["status"], s["stopped_by"]), ("incomplete", "controller"))
            self.assertTrue(any("disconnected" in w for w in s["details"]["warnings"]))

    def test_capture_failing_mid_run(self):
        with SessionHarness({"fail_after": 30}) as h:
            box = h.run(20)
            c = db.connect(h.cfg.db_path)
            s = db.get_session(c, box["result"]["id"])
            c.close()
            self.assertEqual((s["status"], s["stopped_by"]), ("incomplete", "capture"))
            self.assertIn("fake failure", s["details"]["warnings"][0])

    def test_capture_that_cant_start_leaves_nothing(self):
        with SessionHarness({"fail_open": "Screen capture couldn't start: no screen"}) as h:
            box = h.run(5)
            self.assertIn("no screen", str(box["error"]))
            self.assertEqual(h.folders(), [])

    def test_interruptions_become_a_warning_with_times(self):
        with SessionHarness() as h:
            h.capture_kw = {"warns": [{"t_ns": 0, "message": "lost"}]}
            box = h.run(0.5)
            c = db.connect(h.cfg.db_path)
            s = db.get_session(c, box["result"]["id"])
            c.close()
            self.assertEqual(s["status"], "warnings")
            self.assertTrue(any("interrupted screen reading 1 time" in w for w in s["details"]["warnings"]))

    def test_only_the_newest_recordings_are_kept(self):
        with SessionHarness() as h:          # keep_recordings = 1
            ids = [h.run(0.3)["result"]["id"] for _ in range(2)]
            c = db.connect(h.cfg.db_path)
            old, new = (db.get_session(c, i) for i in ids)
            c.close()
            self.assertEqual((old["recording"], new["recording"]), (0, 1))
            self.assertFalse((h.cfg.sessions_dir / old["folder"] / "frames.raw").exists())
            self.assertEqual(len(sessions.stills_of(h.cfg.sessions_dir / old["folder"])), 3)   # stills stay


class SessionServerTests(unittest.TestCase):
    def setUp(self):
        self.h = SessionHarness().__enter__()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.h.app))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.closing = True
        self.httpd.shutdown()
        self.httpd.server_close()
        deadline = time.time() + 5
        while self.h.app.in_session() and time.time() < deadline:
            self.h.app.cancel_job()
            time.sleep(0.05)
        self.h.__exit__()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Host": f"127.0.0.1:{self.port}", "X-Aim": "1", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def wait_phase(self, phase, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            j = self.h.app.job or {}
            if j.get("phase") == phase:
                return
            time.sleep(0.02)
        self.fail(f"never reached {phase}: {self.h.app.job}")

    def test_nothing_live_while_a_session_records(self):
        """F15: no stick values, rate or stats on the page during a session."""
        st, body = self.req("POST", "/api/job/session", {"map": "m", "length_s": 10})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["ok"], body)
        self.wait_phase("recording")
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        c.request("GET", "/api/live", headers={"Host": f"127.0.0.1:{self.port}"})
        r = c.getresponse()
        got = b""
        end = time.time() + 1.5
        while time.time() < end:
            got += r.fp.read1(4096)
        c.close()
        self.assertIn(b"event: status", got)
        self.assertNotIn(b"event: state", got)
        status = json.loads(got.split(b"event: status\ndata: ")[1].split(b"\n\n")[0])
        self.assertTrue(status["in_session"])
        self.assertIsNone(status["rate"])
        self.assertEqual(status["stats"], {})
        st, body = self.req("GET", "/api/status")
        s = json.loads(body)
        self.assertTrue(s["in_session"])
        self.assertIsNone(s["live_rate"])
        self.assertEqual(s["stats"], {})
        self.assertEqual(self.req("POST", "/api/session/1/delete")[0], 409)
        self.assertTrue(json.loads(self.req("POST", "/api/session/stop")[1])["ok"])
        self.wait_phase("done")

    def test_session_list_detail_stills_and_delete(self):
        self.req("POST", "/api/job/session", {"map": "2653-4796-4758", "game_version": "v33", "length_s": 10})
        self.wait_phase("recording")
        time.sleep(0.5)
        self.req("POST", "/api/session/stop")
        self.wait_phase("done")
        lst = json.loads(self.req("GET", "/api/sessions")[1])
        self.assertEqual(len(lst["sessions"]), 1)
        self.assertEqual(lst["inputs"]["map"], "2653-4796-4758")       # remembered for next time
        sid = lst["sessions"][0]["id"]
        d = json.loads(self.req("GET", f"/api/session?id={sid}")[1])["session"]
        self.assertEqual(len(d["stills"]), 3)
        self.assertTrue(d["timeline"]["t"])
        self.assertEqual(len(d["timeline"]["t"]), len(d["timeline"]["right"]))
        self.assertIsNotNone(d["stills"][0]["at_s"])
        st, png = self.req("GET", f"/api/session/{sid}/still/{d['stills'][0]['name']}")
        self.assertEqual(st, 200)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(self.req("GET", f"/api/session/{sid}/still/..%5Cx.png")[0], 404)
        self.assertEqual(self.req("GET", f"/api/session/{sid}/still/a.png")[0], 404)
        self.assertEqual(self.req("GET", "/api/session?id=x")[0], 400)
        self.assertEqual(self.req("GET", "/api/session?id=999")[0], 404)
        self.assertEqual(self.req("POST", f"/api/session/{sid}/delete-recording")[0], 200)
        folder = self.h.cfg.sessions_dir / d["folder"]
        self.assertFalse((folder / "frames.raw").exists())
        self.assertEqual(self.req("POST", f"/api/session/{sid}/delete")[0], 200)
        self.assertFalse(folder.exists())
        self.assertEqual(self.req("POST", f"/api/session/{sid}/delete")[0], 404)

    def test_start_is_refused_with_a_reason(self):
        self.assertEqual(self.req("POST", "/api/job/session", {"length_s": 5})[0], 400)
        self.assertEqual(self.req("POST", "/api/job/session", {"map": 3})[0], 400)
        self.h.app.capture_available = lambda: (False, "Screen capture needs the packages")
        r = json.loads(self.req("POST", "/api/job/session", {"length_s": 30})[1])
        self.assertFalse(r["ok"])
        self.assertIn("packages", r["message"])


class HotkeyTests(unittest.TestCase):
    def test_fires_once_per_press_and_survives_errors(self):
        down = set()
        calls = []

        def boom():
            calls.append("stop")
            raise RuntimeError("x")
        w = HotkeyWatcher({"F9": lambda: calls.append("start"), "F10": boom}, read=lambda vk: vk in down)
        w.poll()
        down.add(VK["F9"])
        w.poll()
        w.poll()                      # still held: no second call
        down.discard(VK["F9"])
        w.poll()
        down.add(VK["F9"])
        down.add(VK["F10"])
        with self.assertLogs("hotkeys", level="ERROR"):
            w.poll()                  # the failing callback is logged and doesn't stop the other key
        self.assertEqual(calls, ["start", "start", "stop"])
        self.assertEqual(VK["F9"], 0x78)
        with self.assertRaises(ValueError):
            HotkeyWatcher({"Q": lambda: None})

    def test_start_hotkey_refused_beeps_instead_of_failing(self):
        with SessionHarness() as h:
            h.app.capture_available = lambda: (False, "no packages")
            beeps = []
            orig = sessions.beep
            sessions.beep = lambda kind, enabled=True: beeps.append(kind)
            try:
                h.app.hotkey_start()
                h.app.hotkey_stop()           # nothing running: ignored
            finally:
                sessions.beep = orig
            self.assertEqual(beeps, ["error"])


class SessionConfigTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config.toml").write_text(text, encoding="utf-8")
            return load_config(Path(d) / "config.toml", root=Path(d))

    def test_hotkeys_are_checked(self):
        for bad in ('[hotkeys]\nstart = "F25"\n', '[hotkeys]\nstart = "q"\n', '[hotkeys]\nstart = "F10"\n'):
            with self.assertRaises(ConfigError):
                self.load(bad)
        self.assertEqual(self.load('[hotkeys]\nstart = "F8"\n').raw["hotkeys"]["start"], "F8")

    def test_capture_numbers_are_checked(self):
        with self.assertRaises(ConfigError):
            self.load("[capture]\nkeep_recordings = -1\n")
        with self.assertRaises(ConfigError):
            self.load("[capture]\ncrop_px = 4000\n")


class SessionFileTests(unittest.TestCase):
    def test_orphan_folders_from_a_crash_are_removed(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = session_cfg(Path(d))
            root = cfg.sessions_dir
            for name in ("20261212-150000", "20261212-150100", "keep-me"):
                (root / name).mkdir(parents=True)
            c = db.connect(cfg.db_path)
            db.save_session(c, {k: 0 for k in db.SESSION_COLS} | {"folder": "20261212-150000", "device_id": None,
                                                                   "status": "ok", "profile_version_id": None}, {}, 0, b"", b"")
            removed = sessions.cleanup_orphans(c, root)
            c.close()
            self.assertEqual(removed, ["20261212-150100"])
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["20261212-150000", "keep-me"])

    def test_samples_round_trip_and_timeline(self):
        samples = [(10 * S, 1, 0, 0, 0, 0, 0, 32767, 0), (10 * S + 500 * MS, 2, 0, 0, 0, 0, 0, 0, 0)]
        self.assertEqual(sessions.unpack_samples(sessions.pack_samples(samples)), samples)
        tl = sessions.timeline(samples, frames_at([100] * 9), 10 * S, 11 * S, buckets=10)
        self.assertEqual(len(tl["t"]), 10)
        self.assertEqual(tl["right"][:5], [100.0] * 5)        # held at the edge: carried forward
        self.assertEqual(tl["right"][6:], [0.0] * 4)
        self.assertEqual(tl["gap_ms"][1], 100.0)

    def test_not_enough_disk_space_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(sessions.check_space(Path(d), 1, 1, 64))
            self.assertIn("Not enough free disk space", sessions.check_space(Path(d), 3600, 500, 1440, spare_gb=10**6))


if __name__ == "__main__":
    unittest.main()
