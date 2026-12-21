"""SQLite storage. One file (data/aimcoach.db); the schema grows with each milestone
through numbered migrations, so an older database is upgraded in place."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

MIGRATIONS: list[str] = [
    # 1: Milestone 1 - devices, deadzone tests, report-rate tests
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE devices (
        id INTEGER PRIMARY KEY,
        backend TEXT NOT NULL,            -- 'xinput' (later 'sdl')
        vid INTEGER, pid INTEGER,         -- USB vendor / product id when the backend reports it
        name TEXT NOT NULL,               -- best guess from the ids
        label TEXT,                       -- the owner's own name for it
        connection TEXT,                  -- 'wired' / 'wireless' / 'unknown' (last seen)
        first_seen REAL NOT NULL, last_seen REAL NOT NULL,
        UNIQUE (backend, vid, pid)
    );
    CREATE TABLE deadzone_tests (
        id INTEGER PRIMARY KEY,
        device_id INTEGER NOT NULL REFERENCES devices(id),
        created_at REAL NOT NULL,
        duration_s REAL NOT NULL,
        reports INTEGER NOT NULL,          -- state changes seen during the test
        status TEXT NOT NULL,              -- 'ok' or 'moved'
        left_peak REAL, left_off_x REAL, left_off_y REAL, left_noise REAL, left_rec INTEGER,
        right_peak REAL, right_off_x REAL, right_off_y REAL, right_noise REAL, right_rec INTEGER,
        details TEXT                       -- JSON: per-axis numbers, warnings, rest points for the plot
    );
    CREATE INDEX deadzone_tests_dev ON deadzone_tests (device_id, created_at);
    CREATE TABLE rate_tests (
        id INTEGER PRIMARY KEY,
        device_id INTEGER NOT NULL REFERENCES devices(id),
        created_at REAL NOT NULL,
        connection TEXT,
        median_hz REAL, fast_hz REAL, reports INTEGER, poll_hz REAL
    );
    """,
    # 2: review Batch 4 - one row per model even without ids (merge old duplicates first),
    #    and rate tests keep whether the rate was only a lower bound, plus logger timing
    """
    UPDATE deadzone_tests SET device_id = (
        SELECT MIN(d2.id) FROM devices d1 JOIN devices d2
          ON d2.backend = d1.backend AND d2.vid IS d1.vid AND d2.pid IS d1.pid
        WHERE d1.id = deadzone_tests.device_id);
    UPDATE rate_tests SET device_id = (
        SELECT MIN(d2.id) FROM devices d1 JOIN devices d2
          ON d2.backend = d1.backend AND d2.vid IS d1.vid AND d2.pid IS d1.pid
        WHERE d1.id = rate_tests.device_id);
    DELETE FROM devices WHERE id NOT IN (
        SELECT MIN(id) FROM devices GROUP BY backend, IFNULL(vid, -1), IFNULL(pid, -1));
    CREATE UNIQUE INDEX devices_model ON devices (backend, IFNULL(vid, -1), IFNULL(pid, -1));
    ALTER TABLE rate_tests ADD COLUMN at_least INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE rate_tests ADD COLUMN details TEXT;
    """,
    # 3: Milestone 2 - recorded sessions (controller + screen crop on one clock)
    """
    CREATE TABLE sessions (
        id INTEGER PRIMARY KEY,
        device_id INTEGER REFERENCES devices(id),
        created_at REAL NOT NULL,          -- wall-clock time the recording started
        folder TEXT NOT NULL UNIQUE,       -- data/sessions/<folder>: raw frames + stills
        map TEXT, game_version TEXT,       -- typed in by the owner (review F16)
        planned_s REAL NOT NULL, length_s REAL NOT NULL,
        status TEXT NOT NULL,              -- 'ok', 'warnings' or 'incomplete'
        stopped_by TEXT,                   -- 'time', 'hotkey', 'dashboard', 'controller', 'capture'
        crop_px INTEGER NOT NULL,
        frames INTEGER NOT NULL, capture_fps REAL, missed_frames INTEGER, big_gaps INTEGER, max_gap_ms REAL,
        reports INTEGER NOT NULL, report_hz REAL,
        recording INTEGER NOT NULL DEFAULT 1,   -- 1 while frames.raw is still on disk
        details TEXT                       -- JSON: full capture / controller / sync numbers, warnings
    );
    CREATE INDEX sessions_time ON sessions (created_at);
    CREATE TABLE session_data (
        session_id INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
        t_start_ns INTEGER NOT NULL,       -- perf_counter_ns (QueryPerformanceCounter) at the start
        samples BLOB NOT NULL,             -- controller reports, packed (see aimcoach/sessions.py)
        frames BLOB NOT NULL               -- frame times, packed (see aimcoach/capture/frames.py)
    );
    """,
    # 4: Milestone 3 - where the target is in every frame, and the owner's check of it
    """
    CREATE TABLE analyses (
        session_id INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
        version INTEGER NOT NULL,          -- detector version (aimcoach/analysis/targets.py VERSION)
        created_at REAL NOT NULL,
        frames INTEGER NOT NULL,
        seen_pct REAL, filled_pct REAL,    -- share of frames with the target found / filled in
        check_total INTEGER, check_wrong INTEGER, checked_at REAL,   -- the owner's check (NULL until done)
        details TEXT,                      -- JSON: check frames and marks, turn rate, timings
        targets BLOB NOT NULL              -- per frame: box + flag, packed (see analysis/targets.py TRACK)
    );
    """,
    # 5: Milestone 4 - the session's aim metrics and score (re-made when the definitions change)
    """
    CREATE TABLE scores (
        session_id INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
        version INTEGER NOT NULL,          -- metrics version (aimcoach/analysis/metrics.py VERSION)
        detector_version INTEGER NOT NULL, -- the analysis it was made from
        created_at REAL NOT NULL,
        score REAL,                        -- time on target, % of the whole session
        in_view REAL, on_in_view REAL,     -- % of the session with a target in view; on target while in view
        refind_ms REAL,                    -- median time to first touch a target that came into view
        details TEXT                       -- JSON: every metric (analysis/metrics.py)
    );
    """,
    # 6: Milestone 5 - settings profiles with versions; each session keeps the version it used
    """
    CREATE TABLE profiles (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        created_at REAL NOT NULL
    );
    CREATE UNIQUE INDEX profiles_name ON profiles (lower(name));
    CREATE TABLE profile_versions (
        id INTEGER PRIMARY KEY,
        profile_id INTEGER NOT NULL REFERENCES profiles(id),
        version INTEGER NOT NULL,          -- 1, 2, ... per profile; an edit adds one, never changes one
        created_at REAL NOT NULL,
        settings TEXT NOT NULL,            -- JSON: the fields of aimcoach/profiles.py FIELDS + "extra"
        note TEXT,
        UNIQUE (profile_id, version)
    );
    ALTER TABLE sessions ADD COLUMN profile_version_id INTEGER REFERENCES profile_versions(id);
    ALTER TABLE scores ADD COLUMN profile_version_id INTEGER;   -- the settings the score was made with
    """,
]


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


class StorageError(Exception):
    """The database can't be used as it is; the message says what to do."""


def init_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = connect(path)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as e:
        raise StorageError(f"{path} isn't a readable database ({e}). Move it somewhere else (the app then "
                           "starts a new, empty one) or restore a backup.") from None
    if version > len(MIGRATIONS):
        conn.close()
        raise StorageError(f"{path} was made by a newer version of the aim coach (schema {version}; this "
                           f"version knows up to {len(MIGRATIONS)}). Update the app, or move the file away.")
    for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        # executescript() commits first and then runs in autocommit, so the transaction
        # has to be part of the script: either the whole migration applies or none of it.
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {i};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            conn.close()
            raise
    return conn


# -- devices -----------------------------------------------------------------------
def upsert_device(conn, backend: str, vid: int | None, pid: int | None, name: str, connection: str) -> int:
    """One row per model (backend + vendor id + product id; pads without ids share one).
    A single statement, so two threads can't both insert the same model."""
    now = time.time()
    with conn:
        return conn.execute(
            "INSERT INTO devices (backend, vid, pid, name, connection, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (backend, IFNULL(vid, -1), IFNULL(pid, -1)) DO UPDATE SET "
            "last_seen = excluded.last_seen, connection = excluded.connection, name = excluded.name "
            "RETURNING id", (backend, vid, pid, name, connection, now, now)).fetchone()[0]


def device_display_name(row) -> str:
    return row["label"] or row["name"]


def list_devices(conn) -> list[dict]:
    out = []
    for d in conn.execute("SELECT * FROM devices ORDER BY last_seen DESC"):
        item = dict(d)
        item["display"] = device_display_name(d)
        item["tests"] = conn.execute("SELECT COUNT(*) FROM deadzone_tests WHERE device_id = ?", (d["id"],)).fetchone()[0]
        last = conn.execute("SELECT * FROM rate_tests WHERE device_id = ? ORDER BY created_at DESC LIMIT 1",
                            (d["id"],)).fetchone()
        item["last_rate"] = dict(last) if last else None
        out.append(item)
    return out


def set_label(conn, device_id: int, label: str) -> bool:
    """False when there is no such device."""
    label = label.strip()[:60] or None
    with conn:
        return conn.execute("UPDATE devices SET label = ? WHERE id = ?", (label, device_id)).rowcount > 0


# -- deadzone tests ------------------------------------------------------------------
def save_deadzone(conn, device_id: int, result: dict) -> int:
    L, R = result["left"], result["right"]
    details = {"left": L, "right": R, "warnings": result.get("warnings", []), "points": result.get("points", {}),
               "note": result.get("note"), "flick_phase": result.get("flick_phase", False),
               "timing": result.get("timing")}
    with conn:
        cur = conn.execute(
            "INSERT INTO deadzone_tests (device_id, created_at, duration_s, reports, status, "
            "left_peak, left_off_x, left_off_y, left_noise, left_rec, "
            "right_peak, right_off_x, right_off_y, right_noise, right_rec, details) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (device_id, time.time(), result["duration_s"], result["reports"], result["status"],
             L["peak_pct"], L["offset_x_pct"], L["offset_y_pct"], L["noise_pct"], L["recommended_pct"],
             R["peak_pct"], R["offset_x_pct"], R["offset_y_pct"], R["noise_pct"], R["recommended_pct"],
             json.dumps(details)))
        return cur.lastrowid


def deadzone_history(conn, device_id: int | None = None, limit: int = 200) -> list[dict]:
    q = ("SELECT t.*, COALESCE(d.label, d.name) AS device FROM deadzone_tests t JOIN devices d ON d.id = t.device_id "
         + ("WHERE t.device_id = ? " if device_id else "") + "ORDER BY t.created_at DESC LIMIT ?")
    args = (device_id, limit) if device_id else (limit,)
    out = []
    for r in conn.execute(q, args):
        item = dict(r)
        item["details"] = json.loads(item["details"] or "{}")
        out.append(item)
    return out


def latest_deadzone(conn, device_id: int) -> dict | None:
    rows = deadzone_history(conn, device_id, limit=1)
    return rows[0] if rows else None


# -- report-rate tests ----------------------------------------------------------------
def save_rate(conn, device_id: int, connection: str, r: dict) -> int:
    with conn:
        details = {k: r[k] for k in ("intervals", "active_s", "median_gap_ms", "timing") if k in r}
        cur = conn.execute("INSERT INTO rate_tests (device_id, created_at, connection, median_hz, fast_hz, reports, "
                           "poll_hz, at_least, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (device_id, time.time(), connection, r["median_hz"], r["fast_hz"], r["reports"],
                            r.get("poll_hz"), int(bool(r.get("at_least"))), json.dumps(details)))
        return cur.lastrowid


def rate_history(conn, device_id: int, limit: int = 50) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM rate_tests WHERE device_id = ? ORDER BY created_at DESC LIMIT ?",
                          (device_id, limit)):
        item = dict(r)
        item["details"] = json.loads(item["details"] or "{}")
        out.append(item)
    return out


# -- sessions (Milestone 2) -----------------------------------------------------------
SESSION_COLS = ("device_id", "created_at", "folder", "map", "game_version", "planned_s", "length_s", "status",
                "stopped_by", "crop_px", "frames", "capture_fps", "missed_frames", "big_gaps", "max_gap_ms",
                "reports", "report_hz", "profile_version_id")


def save_session(conn, row: dict, details: dict, t_start_ns: int, samples: bytes, frames: bytes) -> int:
    """One transaction: the session row and its packed samples and frame times."""
    with conn:
        cur = conn.execute(f"INSERT INTO sessions ({', '.join(SESSION_COLS)}, details) "
                           f"VALUES ({', '.join('?' * (len(SESSION_COLS) + 1))})",
                           tuple(row.get(k) for k in SESSION_COLS) + (json.dumps(details),))   # no profile = NULL
        sid = cur.lastrowid
        conn.execute("INSERT INTO session_data (session_id, t_start_ns, samples, frames) VALUES (?, ?, ?, ?)",
                     (sid, t_start_ns, samples, frames))
        return sid


def _session_row(r) -> dict:
    item = dict(r)
    item["details"] = json.loads(item.get("details") or "{}")
    return item


def list_sessions(conn, limit: int = 200) -> list[dict]:
    rows = conn.execute("SELECT s.*, COALESCE(d.label, d.name) AS device, a.seen_pct, a.filled_pct, "
                        "a.check_total, a.check_wrong, a.checked_at, a.version AS analysis_version, "
                        "sc.score, sc.on_in_view, sc.refind_ms, pr.id AS profile_id, pr.name AS profile, "
                        "pv.version AS profile_version FROM sessions s "
                        "LEFT JOIN devices d ON d.id = s.device_id LEFT JOIN analyses a ON a.session_id = s.id "
                        "LEFT JOIN scores sc ON sc.session_id = s.id "
                        "LEFT JOIN profile_versions pv ON pv.id = s.profile_version_id "
                        "LEFT JOIN profiles pr ON pr.id = pv.profile_id "
                        "ORDER BY s.created_at DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        item = _session_row(r)
        item["warning_count"] = len(item["details"].get("warnings", []))
        item.pop("details")
        out.append(item)
    return out


def get_session(conn, session_id: int, with_data: bool = False) -> dict | None:
    r = conn.execute("SELECT s.*, COALESCE(d.label, d.name) AS device FROM sessions s "
                     "LEFT JOIN devices d ON d.id = s.device_id WHERE s.id = ?", (session_id,)).fetchone()
    if r is None:
        return None
    item = _session_row(r)
    if with_data:
        d = conn.execute("SELECT t_start_ns, samples, frames FROM session_data WHERE session_id = ?",
                         (session_id,)).fetchone()
        item["data"] = dict(d) if d else None
    return item


def last_session_inputs(conn) -> dict:
    r = conn.execute("SELECT map, game_version, planned_s FROM sessions ORDER BY created_at DESC LIMIT 1").fetchone()
    return dict(r) if r else {}


def set_recording_gone(conn, session_id: int) -> None:
    with conn:
        conn.execute("UPDATE sessions SET recording = 0 WHERE id = ?", (session_id,))


def sessions_with_recording(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, folder FROM sessions WHERE recording = 1 ORDER BY created_at DESC")]


def delete_session(conn, session_id: int) -> str | None:
    """Delete the rows; returns the folder name (the caller removes the files), or None."""
    with conn:
        r = conn.execute("SELECT folder FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if r is None:
            return None
        conn.execute("DELETE FROM scores WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM analyses WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM session_data WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return r["folder"]


def session_folders(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT folder FROM sessions")}


# -- analyses (Milestone 3) ------------------------------------------------------------
def save_analysis(conn, session_id: int, row: dict, details: dict, targets: bytes) -> None:
    """Replaces any earlier analysis of the session (a re-run clears the owner's check)."""
    with conn:
        conn.execute("INSERT OR REPLACE INTO analyses (session_id, version, created_at, frames, seen_pct, "
                     "filled_pct, check_total, check_wrong, checked_at, details, targets) "
                     "VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?, ?)",
                     (session_id, row["version"], row["created_at"], row["frames"], row["seen_pct"],
                      row["filled_pct"], json.dumps(details), targets))


def get_analysis(conn, session_id: int, with_targets: bool = False) -> dict | None:
    cols = "*" if with_targets else ("session_id, version, created_at, frames, seen_pct, filled_pct, "
                                     "check_total, check_wrong, checked_at, details")
    r = conn.execute(f"SELECT {cols} FROM analyses WHERE session_id = ?", (session_id,)).fetchone()
    if r is None:
        return None
    item = dict(r)
    item["details"] = json.loads(item.get("details") or "{}")
    return item


def set_check(conn, session_id: int, total: int, wrong: list[str], at: float) -> bool:
    """The owner's check: which of the shown frames were wrong. False when there's no analysis."""
    with conn:
        r = conn.execute("SELECT details FROM analyses WHERE session_id = ?", (session_id,)).fetchone()
        if r is None:
            return False
        details = json.loads(r["details"] or "{}")
        details.setdefault("check", {})["wrong"] = sorted(wrong)
        conn.execute("UPDATE analyses SET check_total = ?, check_wrong = ?, checked_at = ?, details = ? "
                     "WHERE session_id = ?", (total, len(wrong), at, json.dumps(details), session_id))
        return True


# -- scores (Milestone 4) ----------------------------------------------------------------
def save_score(conn, session_id: int, version: int, detector_version: int, m: dict,
               profile_version_id: int | None = None) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO scores (session_id, version, detector_version, created_at, score, "
                     "in_view, on_in_view, refind_ms, details, profile_version_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (session_id, version, detector_version, time.time(), m.get("score"), m.get("in_view"),
                      m.get("on_in_view"), (m.get("refinds") or {}).get("first_on_ms"), json.dumps(m),
                      profile_version_id))


def get_score(conn, session_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM scores WHERE session_id = ?", (session_id,)).fetchone()
    if r is None:
        return None
    item = dict(r)
    item["details"] = json.loads(item.get("details") or "{}")
    return item


def scores_to_make(conn, version: int) -> list[int]:
    """Analysed sessions with no score, or one from an older metrics version, analysis, or
    other settings (some metrics use the profile, like the Tweak Zone)."""
    return [r[0] for r in conn.execute(
        "SELECT a.session_id FROM analyses a JOIN sessions s ON s.id = a.session_id "
        "LEFT JOIN scores sc ON sc.session_id = a.session_id "
        "WHERE sc.session_id IS NULL OR sc.version != ? OR sc.detector_version != a.version "
        "OR sc.profile_version_id IS NOT s.profile_version_id", (version,))]


def set_session_meta(conn, session_id: int, map_name: str, game_version: str, profile_version_id: int | None) -> bool:
    with conn:
        cur = conn.execute("UPDATE sessions SET map = ?, game_version = ?, profile_version_id = ? WHERE id = ?",
                           (map_name, game_version, profile_version_id, session_id))
        return cur.rowcount == 1

