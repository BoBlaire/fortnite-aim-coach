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
