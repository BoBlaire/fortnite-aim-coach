"""Milestone 5: settings profiles with versions, linked to sessions (standard library only)."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from aimcoach import db, profiles
from aimcoach.profiles import ProfileError

SETTINGS = {"look_h": 45, "look_v": 45, "deadzone_left": 12, "deadzone_right": 10, "tweak_aiming": "Always On",
            "tweak_zone": 21, "tweak_sensitivity": 1.8, "trigger_left": 25, "trigger_right": 25}


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = db.init_db(self.tmp / "a.db")

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create_makes_version_1_and_the_first_is_current(self):
        p = profiles.create(self.conn, "Main", SETTINGS)
        self.assertEqual(p["latest"]["version"], 1)
        self.assertEqual(p["latest"]["settings"]["tweak_zone"], 21)
        self.assertEqual(profiles.get_current(self.conn), p["id"])
        q = profiles.create(self.conn, "Test", {})
        self.assertEqual(profiles.get_current(self.conn), p["id"])       # a second one doesn't take over
        profiles.set_current(self.conn, q["id"])
        self.assertEqual([x["current"] for x in profiles.list_all(self.conn)], [False, True])

    def test_edit_adds_a_version_and_keeps_the_old_one(self):
        p = profiles.create(self.conn, "Main", SETTINGS)
        p2 = profiles.edit(self.conn, p["id"], settings={**SETTINGS, "deadzone_right": 8}, note="lower deadzone")
        self.assertEqual([v["version"] for v in p2["versions"]], [2, 1])
        self.assertEqual(p2["versions"][1]["settings"]["deadzone_right"], 10)    # v1 unchanged
        self.assertEqual(p2["latest"]["note"], "lower deadzone")
        p3 = profiles.edit(self.conn, p["id"], settings={**SETTINGS, "deadzone_right": 8})   # same again
        self.assertEqual(len(p3["versions"]), 2)
        p4 = profiles.edit(self.conn, p["id"], name="Main pad")
        self.assertEqual((p4["name"], len(p4["versions"])), ("Main pad", 2))

    def test_validation(self):
        for bad in ({"tweak_zone": 150}, {"look_h": "fast"}, {"look_h": True}, {"tweak_aiming": 3},
                    {"extra": [{"name": "A", "value": 1}, {"name": "a", "value": 2}]}, {"extra": "x"}):
            with self.assertRaises(ProfileError, msg=bad):
                profiles.clean_settings(bad)
        ok = profiles.clean_settings({"tweak_zone": "21%", "look_h": "", "extra": [{"name": " Look Input Curve ", "value": "Linear"}, {"name": "", "value": "x"}]})
        self.assertEqual(ok, {"tweak_zone": 21, "extra": [{"name": "Look Input Curve", "value": "Linear"}]})
        profiles.create(self.conn, "Main", {})
        with self.assertRaises(ProfileError):
            profiles.create(self.conn, "main", {})                        # names are unique, any case
        with self.assertRaises(ProfileError):
            profiles.create(self.conn, "  ", {})

    def test_sessions_keep_their_version(self):
        p = profiles.create(self.conn, "Main", SETTINGS)
        v1 = profiles.latest_version_id(self.conn, p["id"])
        dev = db.upsert_device(self.conn, "xinput", 1, 2, "pad", "wireless")
        row = {"device_id": dev, "created_at": time.time(), "folder": "20261221-120000", "map": "m", "game_version": "v",
               "planned_s": 120, "length_s": 120, "status": "ok", "stopped_by": "time", "crop_px": 480, "frames": 1,
               "capture_fps": 1, "missed_frames": 0, "big_gaps": 0, "max_gap_ms": 1, "reports": 1, "report_hz": 1,
               "profile_version_id": v1}
        sid = db.save_session(self.conn, row, {}, 0, b"", b"")
        profiles.edit(self.conn, p["id"], settings={**SETTINGS, "deadzone_right": 8})
        r = db.list_sessions(self.conn)[0]
        self.assertEqual((r["profile"], r["profile_version"]), ("Main", 1))      # still the version it used
        self.assertEqual(profiles.get(self.conn, p["id"])["versions"][1]["sessions"], 1)
        self.assertTrue(db.set_session_meta(self.conn, sid, "2653-4796-4758", "v33.10", None))
        r = db.list_sessions(self.conn)[0]
        self.assertEqual((r["map"], r["profile"]), ("2653-4796-4758", None))



class ProfileApiTests(unittest.TestCase):
    """Through HTTP: profiles, the session's profile, editing a session, Home and Calibration."""

    def setUp(self):
        import http.client
        import json
        import threading
        from http.server import ThreadingHTTPServer

        from aimcoach import server
        from tests.test_sessions import SessionHarness
        self.json, self.http = json, http.client
        self.h = SessionHarness().__enter__()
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
        return r.status, self.json.loads(data)

    def wait_done(self):
        end = time.time() + 20
        while time.time() < end:
            j = self.h.app.job or {}
            if j.get("phase") in ("done", "error", "cancelled"):
                return j
            time.sleep(0.02)
        self.fail("job never finished")

    def record(self, body):
        st, r = self.req("POST", "/api/job/session", {"length_s": 10, **body})
        self.assertTrue(r.get("ok"), r)
        end = time.time() + 5
        while (self.h.app.job or {}).get("phase") != "recording" and time.time() < end:
            time.sleep(0.02)
        time.sleep(0.3)
        self.req("POST", "/api/session/stop")
        return self.wait_done()

    def test_profiles_and_sessions(self):
        st, r = self.req("POST", "/api/profiles", {"name": "Main", "settings": SETTINGS})
        self.assertEqual(st, 200)
        pid = r["profile"]["id"]
        self.assertEqual(self.req("POST", "/api/profiles", {"name": "main", "settings": {}})[0], 400)
        self.assertEqual(self.req("POST", "/api/profiles", {"name": "X", "settings": {"tweak_zone": 400}})[0], 400)
        lst = self.req("GET", "/api/profiles")[1]
        self.assertEqual(lst["current"], pid)
        self.assertTrue(any(f["key"] == "tweak_zone" for f in lst["fields"]))
        # a session started now keeps v1, even after the profile is edited
        sid = self.record({"map": "2653-4796-4758"})["result"]["id"]
        self.req("POST", f"/api/profile/{pid}", {"settings": {**SETTINGS, "tweak_zone": 15}})
        d = self.req("GET", f"/api/session?id={sid}")[1]["session"]
        self.assertEqual((d["profile"]["name"], d["profile"]["version"]), ("Main", 1))
        self.assertEqual(d["profile"]["settings"]["tweak_zone"], 21)
        # a session started without a profile
        sid2 = self.record({"profile_id": None})["result"]["id"]
        self.assertIsNone(self.req("GET", f"/api/session?id={sid2}")[1]["session"]["profile"])
        self.assertEqual(self.req("POST", "/api/job/session", {"profile_id": 999})[0], 400)
        # set it afterwards, with map and version
        c = db.connect(self.h.cfg.db_path)
        v2 = profiles.latest_version_id(c, pid)
        c.close()
        st, r = self.req("POST", f"/api/session/{sid2}/meta", {"map": "m2", "game_version": "v33.20", "profile_version_id": v2})
        self.assertEqual(st, 200)
        d = self.req("GET", f"/api/session?id={sid2}")[1]["session"]
        self.assertEqual((d["map"], d["game_version"], d["profile"]["version"]), ("m2", "v33.20", 2))
        self.assertEqual(self.req("POST", f"/api/session/{sid2}/meta", {"profile_version_id": 999})[0], 400)
        self.assertEqual(self.req("POST", "/api/session/999/meta", {})[0], 404)
        self.assertEqual(self.req("POST", "/api/profile/999/current")[0], 404)
        # Home and Calibration
        home = self.req("GET", "/api/home")[1]
        self.assertEqual(home["sessions"], 2)
        self.assertEqual(home["current_profile"]["id"], pid)
        self.assertEqual(len(home["recent"]), 2)
        maps = self.req("GET", "/api/maps")[1]["maps"]
        self.assertEqual(sorted(m["map"] for m in maps), ["2653-4796-4758", "m2"])


if __name__ == "__main__":
    unittest.main()
