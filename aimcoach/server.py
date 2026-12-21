"""Local dashboard server (127.0.0.1 only): static files, a JSON API, a live stream
of the controller state (Server-Sent Events) and the test jobs.

It reads the controller (through the logger) and, during a session, the screen (through
the capture process), and writes only its own database and data folder. It never talks
to Fortnite. While a session records, nothing live goes to the page (review F15)."""

from __future__ import annotations

import json
import logging
import re
import mimetypes
import os
import shutil
import socket
import subprocess
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__, analyse, db, profiles, sessions
from . import capture as capture_pkg
from .analysis import deadzone as dz
from .capture import frames as frames_mod
from .capture.manager import CaptureError, CaptureProcess
from .analysis.rates import estimate_report_rate, moving_flags
from .controller.manager import ControllerManager, Recorder
from .controller.xinput import buttons_list
from .hotkeys import HotkeyWatcher

log = logging.getLogger("dashboard")
WEB = Path(__file__).resolve().parent / "web"


MAX_BODY = 64 * 1024          # POST bodies are tiny JSON objects
WINDOW_GRACE_S = 10           # the dashboard window counts as closed after this long with no page open
SECURITY_HEADERS = {
    # Only this app's own files; nothing may frame the dashboard. Inline styles stay
    # allowed because the page builds its layout with style attributes.
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
SERVER_ERROR = "Something went wrong. The details are in data/logs/aimcoach.log."


class HTTPError(Exception):
    """A request the server refuses: status and a message for the page."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class JobError(Exception):
    pass


def cs_seconds(t_start: int, t_end: int) -> float:
    return max(1e-9, (t_end - t_start) / 1e9)


class App:
    def __init__(self, cfg, mgr: ControllerManager):
        self.cfg = cfg
        self.mgr = mgr
        self._local = threading.local()
        self._job_lock = threading.Lock()
        self.job: dict | None = None
        self._cancel = threading.Event()
        self._stop_session = threading.Event()   # ends a session early and keeps it
        self._stop_reason = "dashboard"
        self.capture_factory = CaptureProcess      # tests swap in a fake screen
        self.capture_available = capture_pkg.available
        self.analysis_available = analyse.available
        self.beeps = bool(cfg.raw["session"]["beeps"])
        # Open dashboard pages (each holds one /api/live stream), to tell when the window closed.
        self._clients_lock = threading.Lock()
        self._clients = 0
        self._seen_client = False
        self._gone_at: float | None = None

    def client_joined(self, now: float | None = None) -> None:
        with self._clients_lock:
            self._clients += 1
            self._seen_client = True
            self._gone_at = None

    def client_left(self, now: float | None = None) -> None:
        with self._clients_lock:
            self._clients = max(0, self._clients - 1)
            if self._clients == 0:
                self._gone_at = time.monotonic() if now is None else now

    def window_gone(self, now: float | None = None, grace: float = WINDOW_GRACE_S) -> bool:
        """True once a page has been open and none has been for `grace` seconds
        (a reload reconnects within a second or two)."""
        now = time.monotonic() if now is None else now
        with self._clients_lock:
            return self._seen_client and self._clients == 0 and self._gone_at is not None \
                and now - self._gone_at >= grace

    def conn(self):
        """This thread's own connection (sqlite3 connections mustn't be shared)."""
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = db.connect(self.cfg.db_path)
        return c

    def close_conn(self) -> None:
        """Close this thread's connection: request and job threads end afterwards."""
        c = getattr(self._local, "conn", None)
        if c is not None:
            self._local.conn = None
            c.close()

    # -- read endpoints ---------------------------------------------------------------
    def status(self, q) -> dict:
        s = self.mgr.snapshot()
        s.pop("latest", None)
        s["version"] = __version__
        s["in_session"] = self.in_session()
        s["live_rate"] = self.mgr.live_rate() if s["state"] == "connected" and not s["in_session"] else None
        if s["in_session"]:
            s["stats"] = {}   # review F15: nothing live while a session records
        s["latest_deadzone"] = None
        if s["device"]:
            s["latest_deadzone"] = db.latest_deadzone(self.conn(), s["device"]["device_id"])
        s["config"] = {k: self.cfg.raw[k] for k in ("deadzone", "rate_test")}
        return s

    def devices(self, q) -> dict:
        c = self.conn()
        devs = db.list_devices(c)
        for d in devs:
            d["rates"] = db.rate_history(c, d["id"], limit=20)
            d["drift"] = db.deadzone_history(c, d["id"], limit=20)      # Milestone 5: history per pad
        return {"devices": devs}

    def deadzone_history(self, q) -> dict:
        dev = q.get("device", [None])[0]
        return {"tests": db.deadzone_history(self.conn(), int(dev) if dev else None)}

    def job_state(self, q) -> dict:
        with self._job_lock:
            j = dict(self.job) if self.job else None
        if j and j.get("phase_ends"):
            j["remaining_s"] = max(0.0, j["phase_ends"] - time.time())
        return {"job": j}

    # -- jobs -------------------------------------------------------------------------
    def in_session(self) -> bool:
        with self._job_lock:
            return bool(self.job and self.job["kind"] == "session"     # analysing comes after the play
                        and self.job["phase"] not in ("done", "error", "cancelled", "analysing"))

    def busy_with(self, session_id: int) -> bool:
        """A session is recording, or this session's files are being read by an analysis."""
        if self.in_session():
            return True
        with self._job_lock:
            j = self.job
            if not j or j["phase"] in ("done", "error", "cancelled"):
                return False
            return j["kind"] == "session" or (j["kind"] == "analyse" and (j.get("params") or {}).get("id") == session_id)

    def start_job(self, kind: str, body: dict | None = None) -> dict:
        runner = {"deadzone": self._deadzone_job, "rate": self._rate_job, "session": self._session_job,
                  "analyse": self._analyse_job}.get(kind)
        if runner is None:
            return {"ok": False, "message": "Unknown test."}
        params = None
        if kind == "analyse":
            params = self._analyse_params(body or {})
            ok, msg = self.analysis_available()
            if not ok:
                return {"ok": False, "message": msg}
        if kind == "session":
            params = self._session_params(body or {})
            ok, msg = self.capture_available()
            if not ok:
                return {"ok": False, "message": msg}
            short = sessions.check_space(self.cfg.sessions_dir, params["length_s"],
                                         self.cfg.raw["capture"]["fps"], self.cfg.raw["capture"]["crop_px"])
            if short:
                return {"ok": False, "message": short}
        with self._job_lock:
            if self.job and self.job["phase"] not in ("done", "error", "cancelled"):
                busy = {"session": "A session is already running.", "analyse": "An analysis is already running."}
                return {"ok": False, "message": busy.get(self.job["kind"], "A test is already running.")}
            if kind != "analyse" and self.mgr.state != "connected":
                return {"ok": False, "message": self.mgr.message or "No controller connected."}
            self._cancel.clear()
            self._stop_session.clear()
            self.job = {"id": uuid.uuid4().hex[:8], "kind": kind, "phase": "starting", "phase_ends": None,
                        "result": None, "message": "", "started": time.time(), "params": params}
        args = (runner,) if params is None else (lambda: runner(params),)
        threading.Thread(target=self._run_job, args=args, name=f"job-{kind}", daemon=True).start()
        return {"ok": True, "job": self.job}

    def cancel_job(self) -> dict:
        self._cancel.set()
        return {"ok": True}

    def _phase(self, phase: str, seconds: float | None = None, message: str = "") -> None:
        with self._job_lock:
            self.job.update(phase=phase, message=message,
                            phase_ends=(time.time() + seconds) if seconds else None)

    def _wait(self, seconds: float) -> None:
        if self._cancel.wait(seconds):
            raise JobError("cancelled")

    def _run_job(self, runner) -> None:
        try:
            result = runner()
            with self._job_lock:
                self.job.update(phase="done", result=result, phase_ends=None)
        except JobError as e:
            with self._job_lock:
                cancelled = str(e) == "cancelled"
                what = {"session": "Session", "analyse": "Analysis"}.get(self.job["kind"], "Test")
                self.job.update(phase="cancelled" if cancelled else "error", phase_ends=None,
                                message=f"{what} cancelled. Nothing was saved." if cancelled else str(e))
        except Exception as e:  # noqa: BLE001 - shown on the page and logged
            log.exception("test failed")
            with self._job_lock:
                what = {"session": "session", "analyse": "analysis"}.get(self.job["kind"], "test")
                self.job.update(phase="error", phase_ends=None, message=f"The {what} failed: {e}")
        finally:
            self.close_conn()

    def _record(self, seconds: float, phase: str, message: str) -> tuple[list, Recorder, dict]:
        device = self.mgr.device
        if self.mgr.state != "connected" or not device:
            raise JobError("The controller isn't connected.")
        rec = Recorder(self.mgr)
        rec.start()
        self._phase(phase, seconds, message)
        try:
            self._wait(seconds)
        finally:
            samples = rec.stop()
        if rec.dropped or self.mgr.state != "connected":
            raise JobError("The controller disconnected during the test, so nothing was saved. Reconnect it and try again.")
        if not self.mgr.device or self.mgr.device["device_id"] != device["device_id"]:
            raise JobError("A different controller connected during the test. Nothing was saved.")
        return samples, rec, device

    def _deadzone_job(self) -> dict:
        c = self.cfg.raw["deadzone"]
        flick_samples = flick_end = None
        if c["flicks"]:
            flick_samples, flick_rec, flick_device = self._record(
                c["flick_s"], "flicking",
                f"Push each stick all the way to the edge and let it snap back, about {c['flicks']} times each.")
        self._phase("letgo", c["countdown_s"], "Now put the controller down on a flat surface and let go.")
        self._wait(c["countdown_s"])
        samples, rec, device = self._record(c["duration_s"], "recording", "Recording resting values. Don't touch it.")
        if c["flicks"]:
            if flick_device["device_id"] != device["device_id"]:
                raise JobError("A different controller connected during the test. Nothing was saved.")
            flick_end = flick_rec.t_end
        result = dz.analyze(samples, rec.t_end, c["start_pct"], c["margin_pct"], c["moved_abort_pct"],
                            release_samples=flick_samples, release_end_ns=flick_end,
                            min_releases=max(1, c["flicks"] // 2))
        result["device"] = device.get("display") or device["name"]
        result["timing"] = self.mgr.timing_between(flick_rec.t_start if c["flicks"] else rec.t_start, rec.t_end)
        result["saved"] = False
        if result["status"] == "ok":
            result["id"] = db.save_deadzone(self.conn(), device["device_id"], result)
            result["saved"] = True
        return result

    def _rate_job(self) -> dict:
        c = self.cfg.raw["rate_test"]
        self._phase("letgo", 2, "Get ready to move both sticks in circles.")
        self._wait(2)
        samples, rec, device = self._record(c["duration_s"], "moving", "Move both sticks in fast circles.")
        ctl = self.cfg.raw["controller"]
        r = estimate_report_rate([s[0] for s in samples], ctl["idle_gap_ms"], min_intervals=c["min_reports"],
                                 poll_hz=self.mgr.stats.get("poll_hz") or ctl["poll_hz"], moving=moving_flags(samples))
        if r is None:
            raise JobError("Too few controller reports to measure. Keep both sticks moving in circles the whole time.")
        r["poll_hz"] = round(self.mgr.stats.get("poll_hz", 0), 1)
        r["connection"] = device.get("connection")
        r["timing"] = self.mgr.timing_between(rec.t_start, rec.t_end)
        r["id"] = db.save_rate(self.conn(), device["device_id"], device.get("connection") or "unknown", r)
        return r

    # -- sessions (Milestone 2) ------------------------------------------------------------
    def _session_params(self, body: dict) -> dict:
        last = db.last_session_inputs(self.conn())
        def text(key, limit=80):
            v = body.get(key, last.get(key) or "")
            if not isinstance(v, str):
                raise HTTPError(400, f"{key} must be text.")
            return v.strip()[:limit]
        length = body.get("length_s", last.get("planned_s") or self.cfg.raw["session"]["length_s"])
        if isinstance(length, bool) or not isinstance(length, (int, float)) or not 10 <= length <= 3600:
            raise HTTPError(400, "The length must be between 10 and 3600 seconds.")
        # The profile: the one picked on the page, else the current one; null = none. The
        # session keeps that profile's latest version at the start.
        pid = body.get("profile_id", profiles.get_current(self.conn()))
        if pid is not None and (isinstance(pid, bool) or not isinstance(pid, int) or profiles.get(self.conn(), pid) is None):
            raise HTTPError(400, "No such profile.")
        return {"map": text("map"), "game_version": text("game_version", 40), "length_s": float(length),
                "profile_version_id": profiles.latest_version_id(self.conn(), pid)}

    def session_inputs(self) -> dict:
        last = db.last_session_inputs(self.conn())
        return {"map": last.get("map") or "", "game_version": last.get("game_version") or "",
                "length_s": last.get("planned_s") or self.cfg.raw["session"]["length_s"],
                "profile_id": profiles.get_current(self.conn())}

    # -- profiles (Milestone 5) --------------------------------------------------------
    def profiles_list(self, q) -> dict:
        return {"profiles": profiles.list_all(self.conn()), "fields": profiles.FIELDS,
                "current": profiles.get_current(self.conn())}

    def profile_write(self, profile_id: int | None, body: dict) -> dict:
        try:
            if profile_id is None:
                p = profiles.create(self.conn(), body.get("name"), body.get("settings") or {}, body.get("note") or "")
            else:
                if profiles.get(self.conn(), profile_id) is None:
                    raise HTTPError(404, "No such profile.")
                p = profiles.edit(self.conn(), profile_id, body.get("name"), body.get("settings"), body.get("note") or "")
        except profiles.ProfileError as e:
            raise HTTPError(400, str(e)) from None
        return {"ok": True, "profile": p}

    def profile_current(self, profile_id: int) -> dict:
        try:
            profiles.set_current(self.conn(), profile_id)
        except profiles.ProfileError as e:
            raise HTTPError(404, str(e)) from None
        return {"ok": True}

    def session_meta(self, session_id: int, body: dict) -> dict:
        """Change a session's map, game version or profile version afterwards (the scores that
        use the profile are made again)."""
        s = db.get_session(self.conn(), session_id)
        if s is None:
            raise HTTPError(404, "No such session.")
        def text(key, limit):
            v = body.get(key, s.get(key) or "")
            if not isinstance(v, str):
                raise HTTPError(400, f"{key} must be text.")
            return v.strip()[:limit]
        pv = body.get("profile_version_id", s.get("profile_version_id"))
        if pv is not None and (isinstance(pv, bool) or not isinstance(pv, int) or profiles.version(self.conn(), pv) is None):
            raise HTTPError(400, "No such profile version.")
        db.set_session_meta(self.conn(), session_id, text("map", 80), text("game_version", 40), pv)
        if self.analysis_available()[0]:
            analyse.score_outdated(self.conn())
        return {"ok": True}

    # -- home and maps (Milestone 5) -----------------------------------------------------
    def home(self, q) -> dict:
        if self.analysis_available()[0]:
            analyse.score_outdated(self.conn())
        rows = db.list_sessions(self.conn(), limit=1000)
        cur = profiles.get_current(self.conn())
        trend = [{k: r.get(k) for k in ("id", "created_at", "score", "on_in_view", "refind_ms", "map", "game_version",
                                         "profile", "profile_version", "device")}
                 for r in reversed(rows) if r.get("score") is not None]
        return {"recent": rows[:8], "trend": trend, "sessions": len(rows),
                "current_profile": profiles.get(self.conn(), cur) if cur else None,
                "latest": next((r for r in rows if r.get("score") is not None), None)}

    def maps(self, q) -> dict:
        """Calibration: how the target detection did, per map."""
        groups: dict[str, dict] = {}
        for r in db.list_sessions(self.conn(), limit=1000):
            g = groups.setdefault(r.get("map") or "", {"map": r.get("map") or "", "sessions": [], "found": [],
                                                       "checked": 0, "check_total": 0, "check_wrong": 0})
            g["sessions"].append({k: r.get(k) for k in ("id", "created_at", "seen_pct", "filled_pct", "checked_at",
                                                         "check_total", "check_wrong", "score", "recording")})
            if r.get("seen_pct") is not None:
                g["found"].append(r["seen_pct"] + (r.get("filled_pct") or 0))
            if r.get("checked_at") is not None:
                g["checked"] += 1
                g["check_total"] += r.get("check_total") or 0
                g["check_wrong"] += r.get("check_wrong") or 0
        out = []
        for g in groups.values():
            heights = []
            for sess in g["sessions"]:
                a = db.get_analysis(self.conn(), sess["id"])
                h = (a or {}).get("details", {}).get("target_height_px") if a else None
                if h:
                    heights.append(h["median"])
            g["found_avg"] = round(sum(g["found"]) / len(g["found"]), 1) if g["found"] else None
            g["target_px"] = round(sorted(heights)[len(heights) // 2]) if heights else None
            g.pop("found")
            out.append(g)
        out.sort(key=lambda g: -max(s["created_at"] for s in g["sessions"]))
        return {"maps": out}

    def stop_session(self, reason: str = "dashboard") -> dict:
        """End the running session early and keep it (cancel_job throws it away)."""
        if not self.in_session():
            return {"ok": False, "message": "No session is running."}
        with self._job_lock:
            phase = self.job["phase"]
        if phase in ("starting", "preparing", "countdown"):
            self._cancel.set()          # nothing recorded yet: stopping means not starting
        else:
            self._stop_reason = reason
            self._stop_session.set()
        return {"ok": True}

    def hotkey_start(self) -> None:
        if self.in_session():
            return
        r = self.start_job("session", {})
        if not r.get("ok"):
            log.warning("hotkey start refused: %s", r.get("message"))
            sessions.beep("error", self.beeps)

    def hotkey_stop(self) -> None:
        if self.in_session():
            self.stop_session("hotkey")

    def _session_job(self, p: dict) -> dict:
        cap_cfg, ses_cfg = self.cfg.raw["capture"], self.cfg.raw["session"]
        crop = int(cap_cfg["crop_px"])
        device = self.mgr.device
        if self.mgr.state != "connected" or not device:
            raise JobError("The controller isn't connected.")
        folder = sessions.new_folder(self.cfg.sessions_dir)
        cap = self.capture_factory(folder, crop)
        try:
            self._phase("preparing", None, "Getting the screen recorder ready.")
            try:
                screen = cap.open()
            except CaptureError as e:
                raise JobError(str(e)) from None
            self._wait(0)
            n = int(ses_cfg["countdown_s"])
            for i in range(n, 0, -1):
                self._phase("countdown", i, "Switch to the game.")
                sessions.beep("count", self.beeps)
                self._wait(1)
            rec = Recorder(self.mgr)
            rec.start()
            cap.start()
            created = time.time()
            sessions.beep("go", self.beeps)
            self._phase("recording", p["length_s"], "Recording.")
            stopped_by = "time"
            ends = time.monotonic() + p["length_s"]
            while time.monotonic() < ends:
                if self._cancel.wait(0.05):
                    rec.stop()
                    cap.stop()
                    raise JobError("cancelled")
                if self._stop_session.is_set():
                    stopped_by = self._stop_reason
                    break
                if rec.dropped or self.mgr.state != "connected":
                    stopped_by = "controller"
                    break
                if cap.error:
                    stopped_by = "capture"
                    break
            cap.signal_stop()
            samples = rec.stop()
            t_start, t_end = rec.t_start, rec.t_end
            summary = cap.stop()
            sessions.beep("end", self.beeps)
            self._phase("saving", None, "Saving the session.")
            result = self._save_session(p, device, folder, screen, cap, summary, samples, t_start, t_end,
                                        created, stopped_by, rec.dropped, crop)
        except BaseException:
            cap.kill()
            if folder.name not in db.session_folders(self.conn()):   # never saved: leave nothing behind
                sessions.delete_folder(self.cfg.sessions_dir, folder.name)
            raise
        # The session is saved. Analysis comes after; if it fails, the session stays and the
        # analysis can be run again from its page.
        if self.cfg.raw["analysis"]["auto"] and self.analysis_available()[0]:
            try:
                result["analysis"] = self._run_analysis(result["id"])
            except analyse.AnalysisError as e:
                result["analysis_error"] = ("Analysis stopped; run it again from the session's page."
                                            if str(e) == "cancelled" else str(e))
            except Exception as e:  # noqa: BLE001 - the session is kept either way
                log.exception("analysis failed")
                result["analysis_error"] = f"The analysis failed: {e}"
        return result

    def _analyse_params(self, body: dict) -> dict:
        sid = body.get("id")
        if isinstance(sid, bool) or not isinstance(sid, int):
            raise HTTPError(400, "Bad session id.")
        s = db.get_session(self.conn(), sid)
        if s is None:
            raise HTTPError(404, "No such session.")
        if not s["recording"]:
            raise HTTPError(409, "This session's raw frames are gone, so it can't be analysed again.")
        return {"id": sid}

    def _run_analysis(self, session_id: int) -> dict:
        shown = [-1]

        def progress(frac):
            pct = int(frac * 100)
            if pct != shown[0]:
                shown[0] = pct
                self._phase("analysing", None, f"Finding the target in every frame: {pct}%")

        progress(0)
        return analyse.run(self.conn(), self.cfg, session_id, progress, self._cancel.is_set)

    def _analyse_job(self, p: dict) -> dict:
        try:
            a = self._run_analysis(p["id"])
        except analyse.AnalysisError as e:
            raise JobError(str(e)) from None
        return {"id": p["id"], "analysis": a}

    def _save_session(self, p, device, folder, screen, cap, summary, samples, t_start, t_end, created,
                      stopped_by, dropped, crop) -> dict:
        cap_cfg = self.cfg.raw["capture"]
        idx_path = folder / "frames.idx"
        records = frames_mod.trim_after(frames_mod.unpack(idx_path.read_bytes()) if idx_path.exists() else [], t_end)
        cs = frames_mod.summarise(records, t_start, t_end, float(cap_cfg["fps"]), float(cap_cfg["big_gap_ms"]))
        ctl = self.cfg.raw["controller"]
        cc = sessions.controller_summary(samples, t_start, t_end, self.mgr.timing_between(t_start, t_end),
                                         ctl["idle_gap_ms"], self.mgr.stats.get("poll_hz") or ctl["poll_hz"])
        warnings = frames_mod.capture_warnings(cs)
        interruptions = list((summary or {}).get("warnings") or cap.warnings)
        if interruptions:
            times = ", ".join(frames_mod.mmss((w["t_ns"] - t_start) / 1e9) for w in interruptions[:5])
            warnings.append(f"Windows interrupted screen reading {len(interruptions)} time"
                            f"{'s' if len(interruptions) > 1 else ''} (at {times}); it reconnected by itself. "
                            "Alt-tabbing in or out of exclusive Fullscreen does this; Windowed Fullscreen avoids it.")
        if stopped_by == "capture":
            warnings.insert(0, f"{cap.error} The recording stopped there.")
        warnings += sessions.controller_warnings(cc, dropped)
        incomplete = stopped_by in ("controller", "capture") or not records
        status = "incomplete" if incomplete else ("warnings" if warnings else "ok")
        stills = sessions.make_stills(folder, len(records), crop, int(cap_cfg["keep_sample_frames"]))
        details = {"capture": {**cs, "pointer_only": (summary or {}).get("pointer_only"),
                               "cpu_pct": round(100 * summary["cpu_s"] / cs_seconds(t_start, t_end), 1)
                               if summary and summary.get("cpu_s") is not None else None,
                               "grab_ms": (summary or {}).get("grab_ms"),
                               "interruptions": interruptions,
                               "monitor": [screen.get("width"), screen.get("height")],
                               "refresh_hz": screen.get("refresh_hz"), "region": screen.get("region")},
                   "controller": cc, "warnings": warnings, "stills": stills,
                   "device": device.get("display") or device["name"], "clock": "QueryPerformanceCounter"}
        row = {"device_id": device["device_id"], "created_at": created, "folder": folder.name,
               "map": p["map"], "game_version": p["game_version"], "planned_s": p["length_s"],
               "length_s": round((t_end - t_start) / 1e9, 2), "status": status, "stopped_by": stopped_by,
               "crop_px": crop, "frames": cs["frames"], "capture_fps": cs["fps"], "missed_frames": cs["missed"],
               "big_gaps": cs["big_gap_count"], "max_gap_ms": cs["gap_ms"]["max"],
               "reports": cc["reports"], "report_hz": cc["report_hz"],
               "profile_version_id": p.get("profile_version_id")}
        sid = db.save_session(self.conn(), row, details, t_start, sessions.pack_samples(samples),
                              frames_mod.pack(records))
        if idx_path.exists():
            idx_path.unlink()       # the frame times are in the database now
        sessions.prune_recordings(self.conn(), self.cfg.sessions_dir, int(cap_cfg["keep_recordings"]))
        return {"id": sid, "status": status, "warnings": warnings, "frames": cs["frames"], "fps": cs["fps"]}

    def sessions_list(self, q) -> dict:
        if self.analysis_available()[0]:
            analyse.score_outdated(self.conn())     # fast (about 25 ms a session); no raw frames needed
        ok, msg = self.capture_available()
        return {"sessions": db.list_sessions(self.conn()), "inputs": self.session_inputs(),
                "capture": {"ok": ok, "message": msg}, "hotkeys": self.cfg.raw["hotkeys"],
                "keep_recordings": self.cfg.raw["capture"]["keep_recordings"],
                "countdown_s": self.cfg.raw["session"]["countdown_s"]}

    def session_detail(self, q) -> dict:
        raw = q.get("id", [""])[0]
        if not raw.isdigit():
            raise HTTPError(400, "Bad session id.")
        s = db.get_session(self.conn(), int(raw), with_data=True)
        if s is None:
            raise HTTPError(404, "No such session.")
        data = s.pop("data") or {}
        samples = sessions.unpack_samples(data.get("samples") or b"")
        records = frames_mod.unpack(data.get("frames") or b"")
        t0 = data.get("t_start_ns") or 0
        s["timeline"] = sessions.timeline(samples, records, t0, t0 + int(s["length_s"] * 1e9))
        s["stills"] = []
        for name in sessions.stills_of(self.cfg.sessions_dir / s["folder"]):
            i = int(name[:6])
            at = (records[i][0] - t0) / 1e9 if i < len(records) else None
            s["stills"].append({"name": name, "at_s": None if at is None else round(max(0.0, at), 2)})
        s["analysis"] = self._analysis_view(s, records, t0)
        if s["analysis"] and self.analysis_available()[0]:
            analyse.score_outdated(self.conn())
        sc = db.get_score(self.conn(), s["id"])
        s["score"] = sc["details"] if sc else None
        s["profile"] = profiles.version(self.conn(), s["profile_version_id"]) if s.get("profile_version_id") else None
        return {"session": s}

    def _analysis_view(self, s: dict, records, t0: int) -> dict | None:
        a = db.get_analysis(self.conn(), s["id"], with_targets=True)
        if a is None:
            return None
        blob = a.pop("targets")
        d = a["details"]
        on_disk = set(analyse.check_names(self.cfg.sessions_dir / s["folder"]))
        check = d.get("check", {})
        frames = []
        for name in check.get("frames", []):
            if name in on_disk:
                i = int(name[:6])
                at = (records[i][0] - t0) / 1e9 if i < len(records) else None
                frames.append({"name": name, "at_s": None if at is None else round(max(0.0, at), 2),
                               "wrong": name in check.get("wrong", [])})
        a["check_frames"] = frames
        a["offsets"] = analyse.offsets(blob, records, t0, t0 + int(s["length_s"] * 1e9), int(s["crop_px"]))
        return a

    def delete_session(self, session_id: int) -> dict:
        folder = db.delete_session(self.conn(), session_id)
        if folder is None:
            raise HTTPError(404, "No such session.")
        sessions.delete_folder(self.cfg.sessions_dir, folder)
        return {"ok": True}

    def delete_recording(self, session_id: int) -> dict:
        s = db.get_session(self.conn(), session_id)
        if s is None:
            raise HTTPError(404, "No such session.")
        sessions.delete_recording(self.cfg.sessions_dir, s["folder"])
        db.set_recording_gone(self.conn(), session_id)
        return {"ok": True}

    def still_path(self, session_id: int, name: str, kind: str = "stills") -> Path | None:
        if kind not in ("stills", "check") or not re.fullmatch(r"\d{6}\.png", name):
            return None
        s = db.get_session(self.conn(), session_id)
        if s is None:
            return None
        path = self.cfg.sessions_dir / s["folder"] / kind / name
        return path if path.is_file() else None

    def save_check(self, session_id: int, body: dict) -> dict:
        wrong = body.get("wrong")
        if not isinstance(wrong, list) or not all(isinstance(w, str) for w in wrong):
            raise HTTPError(400, "wrong must be a list of frame names.")
        try:
            return analyse.save_check(self.conn(), self.cfg, session_id, wrong,
                                      bool(self.cfg.raw["capture"]["delete_video_after_analysis"]))
        except analyse.AnalysisError as e:
            raise HTTPError(409, str(e)) from None

    # -- writes -----------------------------------------------------------------------
    def set_slot(self, body: dict) -> dict:
        with self._job_lock:
            if self.job and self.job["phase"] not in ("done", "error", "cancelled"):
                return {"ok": False, "message": "Wait for the test to finish before changing the slot."}
        return self.mgr.set_slot(body.get("slot"))

    def set_label(self, device_id: int, body: dict) -> dict:
        if not isinstance(body.get("label", ""), str):
            raise HTTPError(400, "The name must be text.")
        if not db.set_label(self.conn(), device_id, body.get("label", "")):
            raise HTTPError(404, "No such controller.")
        return {"ok": True}


def _live_frame(latest) -> dict | None:
    if latest is None:
        return None
    t, pkt, btn, lt, rt, lx, ly, rx, ry = latest
    return {"t": t, "lx": lx, "ly": ly, "rx": rx, "ry": ry, "lt": lt, "rt": rt, "b": buttons_list(btn)}


def make_handler(app: App):
    gets = {"status": app.status, "devices": app.devices, "deadzone": app.deadzone_history, "job": app.job_state,
            "sessions": app.sessions_list, "session": app.session_detail, "profiles": app.profiles_list,
            "home": app.home, "maps": app.maps}
    allowed = {"localhost", "127.0.0.1", "::1"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "aimcoach"

        def _host_ok(self) -> bool:
            # Refuse other host names (DNS rebinding): only this PC's own addresses.
            h = (self.headers.get("Host") or "").strip().lower()
            if h.startswith("["):
                h = h[1:h.find("]")] if "]" in h else h
            elif h.count(":") == 1:
                h = h.rsplit(":", 1)[0]
            return h in allowed

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def finish(self):
            try:
                super().finish()
            finally:
                app.close_conn()  # each connection is served by its own thread, which ends here

        def _security_headers(self):
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)

        def _send(self, status, body: bytes, ctype: str, cache: bool = False):
            self.send_response(status)
            self._security_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status=200):
            self._send(status, json.dumps(obj, default=str).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            if not self._host_ok():
                return self._json({"error": "unknown host name"}, 403)
            u = urlparse(self.path)
            parts = [p for p in u.path.split("/") if p]
            try:
                if parts[:1] == ["api"]:
                    if parts[1:] == ["live"]:
                        return self._live()
                    if len(parts) == 2 and parts[1] in gets:
                        return self._json(gets[parts[1]](parse_qs(u.query)))
                    if len(parts) == 5 and parts[1] == "session" and parts[3] in ("still", "check") \
                            and parts[2].isdigit():
                        path = app.still_path(int(parts[2]), parts[4], "stills" if parts[3] == "still" else "check")
                        if path is None:
                            return self._send(404, b"not found", "text/plain")
                        return self._send(200, path.read_bytes(), "image/png", cache=True)
                    return self._json({"error": "not found"}, 404)
                return self._static(u.path)
            except (BrokenPipeError, ConnectionResetError):
                return None
            except HTTPError as e:
                return self._json({"error": str(e)}, e.status)
            except Exception:  # noqa: BLE001 - logged; the page gets a plain message
                log.exception("request failed: %s", self.path)
                return self._json({"error": SERVER_ERROR}, 500)

        def _body(self) -> dict:
            raw = self.headers.get("Content-Length") or "0"
            try:
                n = int(raw)
            except ValueError:
                raise HTTPError(400, "Bad Content-Length.") from None
            if n < 0:
                raise HTTPError(400, "Bad Content-Length.")
            if n > MAX_BODY:
                raise HTTPError(413, "Request too large.")
            if n == 0:
                return {}
            try:
                body = json.loads(self.rfile.read(n))
            except (ValueError, UnicodeDecodeError):
                raise HTTPError(400, "The request isn't valid JSON.") from None
            if not isinstance(body, dict):
                raise HTTPError(400, "The request must be a JSON object.")
            return body

        def do_POST(self):
            if not self._host_ok():
                return self._json({"error": "unknown host name"}, 403)
            if self.headers.get("X-Aim") != "1":  # only the page itself sends this header
                return self._json({"error": "forbidden"}, 403)
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            try:
                body = self._body()
                if len(parts) == 3 and parts[:2] == ["api", "job"]:
                    if parts[2] == "cancel":
                        return self._json(app.cancel_job())
                    return self._json(app.start_job(parts[2], body))
                if parts == ["api", "session", "stop"]:
                    return self._json(app.stop_session("dashboard"))
                if parts == ["api", "profiles"]:
                    return self._json(app.profile_write(None, body))
                if len(parts) in (3, 4) and parts[:2] == ["api", "profile"]:
                    if not parts[2].isdigit():
                        raise HTTPError(400, "Bad profile id.")
                    if len(parts) == 3:
                        return self._json(app.profile_write(int(parts[2]), body))
                    if parts[3] == "current":
                        return self._json(app.profile_current(int(parts[2])))
                    raise HTTPError(404, "not found")
                if len(parts) == 4 and parts[:2] == ["api", "session"] and parts[3] == "meta":
                    if not parts[2].isdigit():
                        raise HTTPError(400, "Bad session id.")
                    return self._json(app.session_meta(int(parts[2]), body))
                if len(parts) == 4 and parts[:2] == ["api", "session"] and parts[3] in ("delete", "delete-recording", "check"):
                    if not parts[2].isdigit():
                        raise HTTPError(400, "Bad session id.")
                    sid = int(parts[2])
                    if app.busy_with(sid):
                        raise HTTPError(409, "Wait for the session or its analysis to finish.")
                    if parts[3] == "check":
                        return self._json(app.save_check(sid, body))
                    return self._json(app.delete_session(sid) if parts[3] == "delete" else app.delete_recording(sid))
                if parts == ["api", "slot"]:
                    return self._json(app.set_slot(body))
                if len(parts) == 4 and parts[:2] == ["api", "device"] and parts[3] == "label":
                    if not parts[2].isdigit():
                        raise HTTPError(400, "Bad controller id.")
                    return self._json(app.set_label(int(parts[2]), body))
                return self._json({"error": "not found"}, 404)
            except HTTPError as e:
                self.close_connection = True  # the body may not have been read
                return self._json({"error": str(e)}, e.status)
            except (BrokenPipeError, ConnectionResetError):
                return None
            except Exception:  # noqa: BLE001 - logged; the page gets a plain message
                log.exception("request failed: %s", self.path)
                return self._json({"error": SERVER_ERROR}, 500)

        def _static(self, path: str):
            if path in ("", "/"):
                path = "/index.html"
            # Refuse Windows path tricks before touching the file system: backslashes,
            # drive letters / alternate streams, and encoded characters (no file uses them).
            if any(ch in path for ch in "\\:%"):
                return self._send(404, b"not found", "text/plain")
            target = (WEB / path.lstrip("/")).resolve()
            if WEB not in target.parents or not target.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
            return self._send(200, target.read_bytes(), ctype, cache="vendor" in target.parts)

        def _live(self):
            """Stream the stick state at live_hz, and a status line once a second."""
            self.send_response(200)
            self._security_headers()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            period = 1.0 / max(1, int(app.cfg.get("dashboard", "live_hz")))
            last_t, last_status = None, 0.0
            app.client_joined()
            try:
                while not getattr(self.server, "closing", False):
                    latest = app.mgr.latest
                    in_session = app.in_session()
                    if in_session:
                        latest = None      # review F15: no stick values while a session records
                    if latest is not None and latest[0] != last_t:
                        last_t = latest[0]
                        self.wfile.write(b"event: state\ndata: " + json.dumps(_live_frame(latest)).encode() + b"\n\n")
                    now = time.time()
                    if now - last_status >= 1.0:
                        last_status = now
                        snap = app.mgr.snapshot()
                        st = {"state": snap["state"], "message": snap["message"], "stats": snap["stats"],
                              "device": snap["device"], "slots": snap["slots"], "slot_mode": snap["slot_mode"],
                              "pinned": snap["pinned"], "in_session": in_session,
                              "rate": app.mgr.live_rate() if snap["state"] == "connected" else None}
                        if in_session:
                            st.update(stats={}, rate=None)
                        self.wfile.write(b"event: status\ndata: " + json.dumps(st, default=str).encode() + b"\n\n")
                    self.wfile.flush()
                    time.sleep(period)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                app.client_left()

    return Handler


def _edge_path() -> str | None:
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(p):
            return p
    return shutil.which("msedge")


def _port_free(host: str, port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _is_aim_coach(host: str, port: int) -> bool:
    """Is the program on this port the aim coach (and not something else using 8788)?"""
    import http.client
    try:
        c = http.client.HTTPConnection(host, port, timeout=2)
        c.request("GET", "/api/status", headers={"Host": f"{host}:{port}"})
        r = c.getresponse()
        body = r.read(200_000)
        c.close()
        return (r.getheader("Server") or "").startswith("aimcoach") and "version" in json.loads(body)
    except (OSError, ValueError, http.client.HTTPException):
        return False


def open_window(cfg, url: str):
    mode = cfg.get("dashboard", "open_in")
    if mode == "none":
        return None
    edge = _edge_path() if mode == "edge-app" else None
    if edge:
        profile = cfg.data_dir / "edge-app-profile"
        return subprocess.Popen([edge, f"--app={url}", "--window-size=1560,980", f"--user-data-dir={profile}",
                                 "--no-first-run", "--no-default-browser-check"])
    webbrowser.open(url)
    return None


def serve(cfg, open_window_flag: bool = True, port: int | None = None) -> int:
    host = cfg.get("dashboard", "host")
    port = port or int(cfg.get("dashboard", "port"))
    url = f"http://{host}:{port}/"
    if not _port_free(host, port):
        if not _is_aim_coach(host, port):
            print(f"Port {port} is used by another program, so the dashboard can't start. Close that program, "
                  "or set dashboard.port in config.toml to a free port.")
            return 2
        print(f"The aim coach is already running at {url}; opening it.")
        if open_window_flag:
            open_window(cfg, url)
        return 0
    mgr = ControllerManager(cfg)
    mgr.start()
    app = App(cfg, mgr)
    sessions.cleanup_orphans(app.conn(), cfg.sessions_dir)
    keys = cfg.raw["hotkeys"]
    hotkeys = HotkeyWatcher({keys["start"]: app.hotkey_start, keys["stop"]: app.hotkey_stop})
    hotkeys.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    print(f"Aim coach dashboard at {url}  (Ctrl+C to stop; {keys['start']} starts a session, "
          f"{keys['stop']} stops it)", flush=True)
    proc = open_window(cfg, url) if open_window_flag else None
    if proc is not None:
        # Stop when the dashboard window has been closed for a few seconds. Watching Edge's
        # own process doesn't work: when an Edge window on this profile is already open,
        # the new launch hands over to it and exits at once.
        def watch():
            while not getattr(httpd, "closing", False):
                time.sleep(1)
                if app.window_gone():
                    print("Dashboard window closed; stopping.", flush=True)
                    httpd.closing = True
                    httpd.shutdown()
                    return
        threading.Thread(target=watch, daemon=True).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.closing = True
        hotkeys.stop()
        if app.in_session():
            app.cancel_job()
            for _ in range(50):
                if not app.in_session():
                    break
                time.sleep(0.1)
        httpd.server_close()
        mgr.stop()
    return 0
