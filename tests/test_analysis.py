"""Milestone 3: target detection, the track clean-up, the turn rate, and the analysis run.

Needs numpy (the project's .venv); skipped without it, like the app turns analysis off.
Frames are drawn here with known answers: a blue backdrop like the owner's aim map, a grey
figure, and the things the real footage has around it (tracers, sparks, a floor, damage
numbers, the crosshair).
"""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

try:
    import numpy as np
except ImportError:          # the global Python: the app runs without analysis
    np = None

from aimcoach import db
from aimcoach.capture import frames as fr

BG = (230, 163, 85)          # BGR of the owner's backdrop
GREY = (190, 165, 135)       # BGR of the dummy's body
DARK = (80, 52, 35)          # its joints


def figure_frame(x=200, y=150, w=48, h=200, crop=480, tracer=False, sparks=False, floor=False,
                 number=False, ring=False, seed=0):
    rng = np.random.default_rng(seed)
    f = np.empty((crop, crop, 3), np.uint8)
    f[:] = BG
    f[...] = np.clip(f.astype(int) + rng.integers(-4, 5, f.shape), 0, 255)     # sensor-like noise
    if floor:
        f[crop - 60:, :] = (40, 25, 20)
    f[y:y + h, x:x + w] = GREY
    f[y + h // 3:y + h // 3 + 12, x:x + w] = DARK          # belt
    f[y + 2 * h // 3:y + 2 * h // 3 + 10, x + 4:x + 16] = DARK   # knees
    f[y:y + h // 8, x + w // 4:x + 3 * w // 4] = GREY      # head stays inside the box
    if tracer:      # pink streak across the body (warm: red above green)
        for i in range(-150, 150):
            yy, xx = y + h // 2 + i // 3, x + w // 2 + i
            if 0 <= yy < crop and 0 <= xx < crop:
                f[yy - 3:yy + 3, xx] = (230, 140, 245)
    if sparks:      # pale sparks beside the body
        for k in range(30):
            sx, sy = x + w + 4 + int(rng.integers(0, 40)), y + h // 3 + int(rng.integers(0, 60))
            f[sy:sy + 2, sx:sx + 6] = (205, 200, 200)
    if number:      # orange damage number with a dark outline, just above the head
        f[y - 40:y - 8, x - 4:x + w + 4] = (40, 30, 20)
        f[y - 36:y - 12, x:x + w] = (0, 150, 255)
    if ring:        # a small bright respawn effect
        f[300:350, 400:420] = (255, 250, 245)
        f[305:345, 404:416] = (200, 190, 180)
    f[238:242, 200:225] = 255                            # the crosshair
    return f


@unittest.skipIf(np is None, "numpy isn't installed (use the project's .venv)")
class DetectTests(unittest.TestCase):
    def setUp(self):
        from aimcoach.analysis import targets
        self.T = targets

    def assertBoxNear(self, box, x, y, w, h, tol=8):
        self.assertIsNotNone(box)
        x0, y0, x1, y1 = box
        for got, want in ((x0, x), (y0, y), (x1, x + w - 1), (y1, y + h - 1)):
            self.assertLessEqual(abs(got - want), tol, f"box {box} vs {(x, y, x + w - 1, y + h - 1)}")

    def test_plain_figure(self):
        self.assertBoxNear(self.T.find_target(figure_frame()), 200, 150, 48, 200)

    def test_empty_backdrop(self):
        f = figure_frame(w=0, h=0)
        self.assertIsNone(self.T.find_target(f))

    def test_tracer_across_the_body_does_not_widen_or_split_it(self):
        self.assertBoxNear(self.T.find_target(figure_frame(tracer=True)), 200, 150, 48, 200)

    def test_sparks_beside_the_body_are_trimmed(self):
        self.assertBoxNear(self.T.find_target(figure_frame(sparks=True)), 200, 150, 48, 200)

    def test_floor_band_is_not_a_target_and_not_joined(self):
        f = figure_frame(y=220, h=200, floor=True)      # feet reach the floor
        box = self.T.find_target(f)
        self.assertBoxNear(box, 200, 220, 48, 200, tol=12)

    def test_small_effect_alone_is_ignored(self):
        f = figure_frame(w=0, h=0, ring=True)
        self.assertIsNone(self.T.find_target(f))

    def test_figure_cut_by_the_crop_edge_is_skipped(self):
        self.assertIsNone(self.T.find_target(figure_frame(x=0)))

    def own_character(self, f, gun=True):
        """Hip-fire view: the owner's dark character from the left edge, skin (warm) between
        the body and a dark gun."""
        f[200:480, 0:70] = (45, 38, 32)                  # hair, clothes
        f[260:300, 70:100] = (70, 120, 200)              # skin: warm, filtered out
        if gun:
            f[230:330, 100:140] = (55, 50, 48)           # the gun, a separate dark piece
        return f

    def test_own_gun_is_not_a_target(self):
        f = self.own_character(figure_frame(w=0, h=0))
        self.assertIsNone(self.T.find_target(f))

    def test_dummy_next_to_own_character_is_kept(self):
        f = self.own_character(figure_frame(x=150, y=150), gun=False)
        self.assertBoxNear(self.T.find_target(f), 150, 150, 48, 200)

    def test_bright_muzzle_flash_at_the_edge_is_not_the_character(self):
        f = figure_frame(x=120, y=150)
        f[150:350, 0:60] = (205, 190, 200)               # pale flash, not warm, not white
        f[200:300, 70:110] = (60, 55, 50)                # a dark bit next to it is not a gun then
        box = self.T.find_target(f)
        self.assertBoxNear(box, 120, 150, 48, 200)

    def test_components_match_a_plain_flood_fill(self):
        rng = np.random.default_rng(3)
        for _ in range(20):
            m = rng.random((30, 40)) < 0.45
            got = sorted(sorted(zip(c["ys"].tolist(), c["xs"].tolist())) for c in self.T.components(m))
            self.assertEqual(got, flood(m))


def flood(m):
    seen = np.zeros_like(m)
    out = []
    for y, x in zip(*np.nonzero(m)):
        if seen[y, x]:
            continue
        stack, cells = [(y, x)], []
        seen[y, x] = True
        while stack:
            cy, cx = stack.pop()
            cells.append((int(cy), int(cx)))
            for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                if 0 <= ny < m.shape[0] and 0 <= nx < m.shape[1] and m[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        out.append(sorted(cells))
    return sorted(out)


@unittest.skipIf(np is None, "numpy isn't installed (use the project's .venv)")
class TrackTests(unittest.TestCase):
    def setUp(self):
        from aimcoach.analysis import targets
        self.T = targets
        self.t = [i * 7_000_000 for i in range(40)]          # ~143 fps

    def test_short_miss_between_matching_boxes_is_filled(self):
        boxes = [(100, 100, 140, 300)] * 10 + [None] * 4 + [(108, 100, 148, 300)] * 10
        b, flag = self.T.clean_track(boxes, self.t[:24], fill_ms=50)
        self.assertEqual(flag[10:14].tolist(), [self.T.FILLED] * 4)
        self.assertTrue(100 < b[12, 0] < 108)

    def test_long_miss_or_jump_is_not_filled(self):
        boxes = [(100, 100, 140, 300)] * 5 + [None] * 10 + [(100, 100, 140, 300)] * 5    # 77 ms
        _, flag = self.T.clean_track(boxes, self.t[:20], fill_ms=50)
        self.assertEqual(flag[5:15].tolist(), [0] * 10)
        boxes = [(100, 100, 140, 300)] * 5 + [None] * 2 + [(300, 100, 340, 300)] * 5     # respawn elsewhere
        _, flag = self.T.clean_track(boxes, self.t[:12], fill_ms=50)
        self.assertEqual(flag[5:7].tolist(), [0, 0])

    def test_much_smaller_box_is_dropped(self):
        boxes = [(100, 100, 140, 300)] * 20 + [(400, 300, 420, 360)]
        _, flag = self.T.clean_track(boxes, self.t[:21])
        self.assertEqual(int(flag[20]), 0)

    def test_one_to_three_frame_jumps_are_replaced(self):
        # the muzzle flash at the left gets a box for a frame or two, then it's back on the dummy
        good, flash = (200, 100, 240, 300), (10, 120, 50, 310)
        for k in (1, 2, 3):
            boxes = [good] * 10 + [flash] * k + [good] * 10
            b, flag = self.T.clean_track(boxes, [i * 7_000_000 for i in range(20 + k)])
            self.assertEqual(flag[10:10 + k].tolist(), [self.T.FILLED] * k, k)
            self.assertEqual(b[10].tolist(), list(good))
        # a real move to a new place (it stays there) is kept
        boxes = [good] * 10 + [flash] * 10
        _, flag = self.T.clean_track(boxes, [i * 7_000_000 for i in range(20)])
        self.assertEqual(flag[10:].tolist(), [self.T.SEEN] * 10)

    def test_size_check_per_aim_state(self):
        aimed_box, hip_box = (100, 100, 140, 300), (200, 200, 220, 290)      # hip-fire: zoomed out
        boxes = [aimed_box] * 20 + [hip_box] * 8
        aimed = [True] * 20 + [False] * 8
        _, flag = self.T.clean_track(boxes, [i * 7_000_000 for i in range(28)], aimed=aimed)
        self.assertEqual(flag[20:].tolist(), [self.T.SEEN] * 8)
        _, flag = self.T.clean_track(boxes, [i * 7_000_000 for i in range(28)])     # without: dropped
        self.assertEqual(flag[20:].tolist(), [0] * 8)

    def test_box_stretched_up_by_a_number_is_cut_back(self):
        boxes = [(100, 100, 140, 300)] * 10 + [(100, 50, 140, 300)] + [(100, 100, 140, 300)] * 10
        b, _ = self.T.clean_track(boxes, self.t[:21])
        self.assertEqual(int(b[10, 1]), 100)

    def test_pack_round_trip(self):
        b = np.array([[1, 2, 3, 4], [0, 0, 0, 0]], np.int32)
        f = np.array([1, 0], np.uint8)
        b2, f2 = self.T.unpack_track(self.T.pack_track(b, f))
        self.assertTrue((b2 == b).all() and (f2 == f).all())


def turn_world(delay_ms=40, deadzone=0.10, gain=900.0, target_speed=0.0, seconds=30, fps=150, seed=1):
    """A still camera target slid only by the camera (plus optional walking): returns boxes,
    flags, frame times and controller samples with the given delay and deadzone."""
    rng = np.random.default_rng(seed)
    dt_s = 1 / 500
    n_s = int(seconds / dt_s)
    ts = (np.arange(n_s) * dt_s * 1e9).astype(np.int64)
    x = np.zeros(n_s)
    k = 0
    while k < n_s:                    # hold a random tilt for a while, often rest
        L = int(rng.integers(100, 400))
        x[k:k + L] = 0 if rng.random() < 0.3 else rng.uniform(-1, 1)
        k += L
    samples = np.zeros((n_s, 9), np.int64)
    samples[:, 0] = ts
    samples[:, 7] = np.round(x * 32767)

    def rate(v):                      # camera speed in screen px/s for a stick value
        a = np.abs(v)
        return np.where(a <= deadzone, 0.0, np.sign(v) * gain * (a - deadzone) / (1 - deadzone))

    ft = (np.arange(int(seconds * fps)) / fps * 1e9).astype(np.int64)
    pos = 240.0
    cx = []
    for i, t in enumerate(ft):
        if i:
            j = np.searchsorted(ts, t - delay_ms * 1_000_000, side="right") - 1
            v = x[max(0, j)] if j >= 0 else 0.0
            pos += (-rate(v) + target_speed) / fps
            pos = 240 + ((pos - 240 + 150) % 300) - 150          # stays in the crop
        cx.append(pos)
    cx = np.array(cx) + rng.normal(0, 0.7, len(cx))
    boxes = np.stack([cx - 20, np.full_like(cx, 140), cx + 20, np.full_like(cx, 340)], 1).round().astype(np.int32)
    return boxes, np.ones(len(ft), np.uint8), ft, samples


@unittest.skipIf(np is None, "numpy isn't installed (use the project's .venv)")
class TurnTests(unittest.TestCase):
    def setUp(self):
        from aimcoach.analysis import turn
        self.turn = turn

    def test_measures_delay_deadzone_and_speed(self):
        b, f, t, s = turn_world(delay_ms=40, deadzone=0.10, gain=900)
        r = self.turn.measure(b, f, t, s)
        self.assertTrue(r["ok"], r["note"])
        self.assertLessEqual(abs(r["delay_ms"] - 40), 8)
        hip = r["hip"]
        self.assertLessEqual(abs(hip["starts_at_pct"] - 10), 5)
        self.assertLessEqual(abs(hip["full_speed"] - 0.93 * 900), 120)
        speeds = [c["speed"] for c in hip["curve"]]
        self.assertGreater(speeds[-1], speeds[len(speeds) // 2])

    def test_refuses_when_the_targets_walk(self):
        b, f, t, s = turn_world(target_speed=500)
        r = self.turn.measure(b, f, t, s)
        self.assertFalse(r["ok"])
        self.assertIn("move by themselves", r["note"])
        self.assertGreater(r["target_rest_speed"], 300)

    def test_refuses_without_enough_target(self):
        b, f, t, s = turn_world(seconds=1)
        self.assertFalse(self.turn.measure(b, f, t, s)["ok"])

    def test_smallest_tilt(self):
        b, f, t, s = turn_world()
        s[5, 7] = 328          # 1% of full tilt
        s[5, 8] = 0
        r = self.turn.measure(b, f, t, s)
        self.assertEqual(r["smallest_tilt_pct"], 1.0)


@unittest.skipIf(np is None, "numpy isn't installed (use the project's .venv)")
class AnalyseRunTests(unittest.TestCase):
    """analyse.run on a small recorded session written to a temp folder."""

    def setUp(self):
        from aimcoach import analyse, sessions
        from aimcoach.config import load_config
        self.analyse, self.sessions = analyse, sessions
        self.tmp = Path(tempfile.mkdtemp())
        toml = self.tmp / "c.toml"
        toml.write_text(f'[general]\ndata_dir = "{(self.tmp / "data").as_posix()}"\n', encoding="utf-8")
        self.cfg = load_config(toml, root=self.tmp)
        self.cfg.ensure_dirs()
        self.conn = db.init_db(self.cfg.db_path)
        self.crop = 480
        folder = self.cfg.sessions_dir / "20261221-120000"
        folder.mkdir(parents=True)
        recs = []
        with open(folder / "frames.raw", "wb") as raw:
            for i in range(60):
                frame = figure_frame(x=150 + i, seed=i) if i < 50 else figure_frame(w=0, h=0, seed=i)
                raw.write(frame.tobytes())
                recs.append((1_000_000_000 + i * 7_000_000, 1_001_000_000 + i * 7_000_000, 1))
        dev = db.upsert_device(self.conn, "xinput", 0x045E, 0x02FF, "pad", "wireless")
        row = {"device_id": dev, "created_at": time.time(), "folder": folder.name, "map": "m", "game_version": "v",
               "planned_s": 1.0, "length_s": 0.42, "status": "ok", "stopped_by": "time", "crop_px": self.crop,
               "frames": 60, "capture_fps": 143.0, "missed_frames": 0, "big_gaps": 0, "max_gap_ms": 7.0,
               "reports": 1, "report_hz": 500.0}
        samples = sessions.pack_samples([(1_000_000_000, 1, 0, 0, 0, 0, 0, 0, 0)])
        self.sid = db.save_session(self.conn, row, {}, 1_000_000_000, samples, fr.pack(recs))
        self.folder = folder

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_run_saves_targets_and_check_frames(self):
        seen = []
        out = self.analyse.run(self.conn, self.cfg, self.sid, progress=seen.append)
        self.assertEqual(out["frames"], 60)
        self.assertAlmostEqual(out["seen_pct"], 50 / 60 * 100, delta=2)
        self.assertEqual(seen[-1], 1.0)
        a = db.get_analysis(self.conn, self.sid, with_targets=True)
        from aimcoach.analysis import targets
        b, flag = targets.unpack_track(a["targets"])
        self.assertEqual(len(flag), 60)
        self.assertEqual(int(flag[55]), 0)
        self.assertLessEqual(abs(int(b[10, 0]) - 160), 8)
        names = self.analyse.check_names(self.folder)
        self.assertEqual(len(names), 16)
        self.assertEqual(names, a["details"]["check"]["frames"])
        self.assertFalse(a["details"]["turn"]["ok"])           # far too short to measure
        off = self.analyse.offsets(a["targets"], fr.unpack(db.get_session(self.conn, self.sid, True)["data"]["frames"]),
                                   1_000_000_000, 1_420_000_000, self.crop, buckets=10)
        self.assertLess(off["dx"][0], 0)                         # the figure is left of the crosshair

    def test_same_check_frames_every_run_and_rerun_replaces(self):
        self.analyse.run(self.conn, self.cfg, self.sid)
        first = self.analyse.check_names(self.folder)
        self.analyse.save_check(self.conn, self.cfg, self.sid, [first[0]], delete_video=True)
        self.analyse.run(self.conn, self.cfg, self.sid)
        self.assertEqual(self.analyse.check_names(self.folder), first)
        a = db.get_analysis(self.conn, self.sid)
        self.assertIsNone(a["checked_at"])                       # a re-run clears the old check

    def test_check_with_nothing_wrong_deletes_raw_frames(self):
        self.analyse.run(self.conn, self.cfg, self.sid)
        r = self.analyse.save_check(self.conn, self.cfg, self.sid, [], delete_video=True)
        self.assertTrue(r["deleted"])
        self.assertFalse((self.folder / "frames.raw").exists())
        self.assertEqual(db.get_session(self.conn, self.sid)["recording"], 0)
        self.assertTrue(self.analyse.check_names(self.folder))  # the check pictures stay
        with self.assertRaises(self.analyse.AnalysisError):
            self.analyse.run(self.conn, self.cfg, self.sid)

    def test_check_with_wrong_frames_keeps_raw_frames(self):
        self.analyse.run(self.conn, self.cfg, self.sid)
        names = self.analyse.check_names(self.folder)
        r = self.analyse.save_check(self.conn, self.cfg, self.sid, names[:2], delete_video=True)
        self.assertEqual((r["wrong"], r["total"], r["deleted"]), (2, 16, False))
        self.assertTrue((self.folder / "frames.raw").exists())
        a = db.get_analysis(self.conn, self.sid)
        self.assertEqual((a["check_total"], a["check_wrong"]), (16, 2))
        with self.assertRaises(self.analyse.AnalysisError):
            self.analyse.save_check(self.conn, self.cfg, self.sid, ["999999.png"], delete_video=True)

    def test_analysis_also_scores_and_rescoring_needs_no_raw_frames(self):
        out = self.analyse.run(self.conn, self.cfg, self.sid)
        sc = db.get_score(self.conn, self.sid)
        self.assertIsNotNone(sc)
        self.assertEqual(sc["score"], out["score"])
        self.assertIn("refinds", sc["details"])
        self.assertEqual(db.list_sessions(self.conn)[0]["score"], sc["score"])
        self.assertEqual(db.scores_to_make(self.conn, sc["version"]), [])
        # newer metric definitions: the score is out of date and is made again from the track
        self.analyse.save_check(self.conn, self.cfg, self.sid, [], delete_video=True)   # raw frames gone
        self.assertEqual(db.scores_to_make(self.conn, sc["version"] + 1), [self.sid])
        from aimcoach.analysis import metrics
        old = metrics.VERSION
        metrics.VERSION = old + 1
        try:
            self.assertEqual(self.analyse.score_outdated(self.conn), [self.sid])
            self.assertEqual(db.get_score(self.conn, self.sid)["version"], old + 1)
        finally:
            metrics.VERSION = old
        db.delete_session(self.conn, self.sid)
        self.assertIsNone(db.get_score(self.conn, self.sid))

    def test_cancel(self):
        with self.assertRaises(self.analyse.AnalysisError):
            self.analyse.run(self.conn, self.cfg, self.sid, cancelled=lambda: True)
        self.assertIsNone(db.get_analysis(self.conn, self.sid))

    def test_deleting_the_session_deletes_its_analysis(self):
        self.analyse.run(self.conn, self.cfg, self.sid)
        db.delete_session(self.conn, self.sid)
        self.assertIsNone(db.get_analysis(self.conn, self.sid))
        self.assertEqual(db.list_sessions(self.conn), [])


@unittest.skipIf(np is None, "numpy isn't installed (use the project's .venv)")
class AnalysisServerTests(unittest.TestCase):
    """Through the HTTP API: a session is analysed after saving; check, re-run, refusals."""

    def start(self, extra=""):
        import http.client
        import json
        import threading
        from http.server import ThreadingHTTPServer

        from aimcoach import server
        from tests.test_sessions import SessionHarness
        self.json, self.http = json, http.client
        self.h = SessionHarness(extra=extra).__enter__()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.h.app))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.h.__exit__()

    def req(self, method, path, body=None):
        c = self.http.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=self.json.dumps(body) if body is not None else None,
                  headers={"Host": f"127.0.0.1:{self.port}", "X-Aim": "1", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (self.json.loads(data) if data[:1] in (b"{", b"[") else data)

    def wait_done(self, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            j = self.h.app.job or {}
            if j.get("phase") in ("done", "error", "cancelled"):
                return j
            time.sleep(0.02)
        self.fail(f"job never finished: {self.h.app.job}")

    def record(self):
        self.req("POST", "/api/job/session", {"map": "2653-4796-4758", "game_version": "v33", "length_s": 10})
        end = time.time() + 5
        while (self.h.app.job or {}).get("phase") != "recording" and time.time() < end:
            time.sleep(0.02)
        time.sleep(0.4)
        self.req("POST", "/api/session/stop")
        return self.wait_done()

    def test_session_is_analysed_after_saving(self):
        self.start()
        j = self.record()
        self.assertEqual(j["phase"], "done", j)
        self.assertIn("analysis", j["result"])
        sid = j["result"]["id"]
        d = self.req("GET", f"/api/session?id={sid}")[1]["session"]
        a = d["analysis"]
        self.assertIsNotNone(a)
        self.assertEqual(len(a["check_frames"]), min(16, d["frames"]))
        self.assertEqual(len(a["offsets"]["t"]), len(a["offsets"]["dx"]))
        self.assertNotIn("targets", a)
        st, png = self.req("GET", f"/api/session/{sid}/check/{a['check_frames'][0]['name']}")
        self.assertEqual(st, 200)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(self.req("GET", f"/api/session/{sid}/check/..%5Cx.png")[0], 404)
        row = self.req("GET", "/api/sessions")[1]["sessions"][0]
        self.assertIsNotNone(row["seen_pct"])
        self.assertIsNone(row["checked_at"])
        self.assertIn("score", row)
        self.assertIsNotNone(d["score"])
        self.assertIn("refinds", d["score"])

    def test_check_rerun_and_refusals(self):
        self.start()
        sid = self.record()["result"]["id"]
        names = [f["name"] for f in self.req("GET", f"/api/session?id={sid}")[1]["session"]["analysis"]["check_frames"]]
        self.assertEqual(self.req("POST", f"/api/session/{sid}/check", {"wrong": ["000000.pngx"]})[0], 409)
        self.assertEqual(self.req("POST", f"/api/session/{sid}/check", {"wrong": "all"})[0], 400)
        st, r = self.req("POST", f"/api/session/{sid}/check", {"wrong": names[:1]})
        self.assertEqual((st, r["wrong"], r["deleted"]), (200, 1, False))
        self.assertEqual(self.req("POST", "/api/job/analyse", {"id": "x"})[0], 400)
        self.assertEqual(self.req("POST", "/api/job/analyse", {"id": 999})[0], 404)
        self.h.mgr.close()                         # analysing again needs no controller
        self.assertTrue(self.req("POST", "/api/job/analyse", {"id": sid})[1]["ok"])
        self.assertEqual(self.wait_done()["phase"], "done")
        a = self.req("GET", f"/api/session?id={sid}")[1]["session"]["analysis"]
        self.assertIsNone(a["checked_at"])
        st, r = self.req("POST", f"/api/session/{sid}/check", {"wrong": []})
        self.assertTrue(r["deleted"])
        self.assertEqual(self.req("POST", "/api/job/analyse", {"id": sid})[0], 409)   # raw frames gone

    def test_analysis_off(self):
        self.start("[analysis]\nauto = false\n")
        j = self.record()
        self.assertNotIn("analysis", j["result"])
        sid = j["result"]["id"]
        self.assertIsNone(self.req("GET", f"/api/session?id={sid}")[1]["session"]["analysis"])


class NoNumpyTests(unittest.TestCase):
    """Without numpy a session is still saved, and a re-run is refused with the reason."""

    def test_session_saved_without_analysis(self):
        from tests.test_sessions import SessionHarness
        with SessionHarness() as h:
            h.app.analysis_available = lambda: (False, "Analysis needs numpy from the project's .venv.")
            box = h.run(0.3)
            self.assertNotIn("error", box)
            self.assertNotIn("analysis", box["result"])
            sid = box["result"]["id"]
            h.app.job = None
            r = h.app.start_job("analyse", {"id": sid})
            self.assertFalse(r["ok"])
            self.assertIn("numpy", r["message"])


class MigrationTests(unittest.TestCase):
    """Schema 4 adds the analyses table and keeps the sessions (standard library only)."""

    def test_upgrade_from_3_keeps_sessions(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            import sqlite3
            path = tmp / "a.db"
            conn = sqlite3.connect(path)
            for i, sql in enumerate(db.MIGRATIONS[:3], start=1):
                conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {i};\nCOMMIT;")
            conn.execute("INSERT INTO sessions (created_at, folder, planned_s, length_s, status, crop_px, frames, reports) "
                         "VALUES (1, 'f', 120, 120, 'ok', 480, 10, 10)")
            conn.commit()
            conn.close()
            conn = db.init_db(path)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], len(db.MIGRATIONS))
            rows = db.list_sessions(conn)
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["seen_pct"])
            self.assertIsNone(rows[0]["score"])
            conn.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
