"""Milestone 5: settings profiles, with versions (standard library only).

A profile is the owner's Fortnite controller settings, typed in by hand: Fortnite keeps
controller settings online, and the app never reads the game's files. Editing a profile
saves a new version and leaves the old one as it was, so every session stays linked to
the exact settings it was played with.

FIELDS are the settings with their own field, named as on the owner's settings screen
(the 2026-12-12 screenshot; re-matched when the owner sends the current screens). Anything
else goes in "extra" as free name/value pairs. Values are stored as JSON, so changing the
field list needs no database change: an old version keeps the fields it had.
"""

from __future__ import annotations

import json
import time

# key, label, kind ("number" or "text"), unit, (min, max) for numbers
FIELDS: list[dict] = [
    {"key": "look_h", "label": "Look sensitivity (horizontal)", "kind": "number", "unit": "", "range": (0, 100)},
    {"key": "look_v", "label": "Look sensitivity (vertical)", "kind": "number", "unit": "", "range": (0, 100)},
    {"key": "ads_h", "label": "ADS sensitivity (horizontal)", "kind": "number", "unit": "", "range": (0, 100)},
    {"key": "ads_v", "label": "ADS sensitivity (vertical)", "kind": "number", "unit": "", "range": (0, 100)},
    {"key": "deadzone_left", "label": "Left stick dead zone", "kind": "number", "unit": "%", "range": (0, 100)},
    {"key": "deadzone_right", "label": "Right stick dead zone", "kind": "number", "unit": "%", "range": (0, 100)},
    {"key": "tweak_aiming", "label": "Tweak Zone Aiming", "kind": "text", "unit": "", "range": None},
    {"key": "tweak_building", "label": "Tweak Zone Building", "kind": "text", "unit": "", "range": None},
    {"key": "tweak_zone", "label": "Tweak Zone", "kind": "number", "unit": "%", "range": (0, 100)},
    {"key": "tweak_sensitivity", "label": "Tweak Sensitivity", "kind": "number", "unit": "", "range": (0, 100)},
    {"key": "trigger_left", "label": "Left trigger release", "kind": "number", "unit": "%", "range": (0, 100)},
    {"key": "trigger_right", "label": "Right trigger release", "kind": "number", "unit": "%", "range": (0, 100)},
]
FIELD_KEYS = {f["key"] for f in FIELDS}
MAX_EXTRA = 30
MAX_TEXT = 40


class ProfileError(ValueError):
    pass


def clean_settings(raw) -> dict:
    """Checked settings: known fields (empty ones left out) plus up to MAX_EXTRA extras."""
    if not isinstance(raw, dict):
        raise ProfileError("The settings must be an object.")
    out: dict = {}
    for f in FIELDS:
        v = raw.get(f["key"])
        if v is None or v == "":
            continue
        if f["kind"] == "number":
            if isinstance(v, str):
                try:
                    v = float(v.strip().rstrip("%"))
                except ValueError:
                    raise ProfileError(f"{f['label']} must be a number.") from None
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ProfileError(f"{f['label']} must be a number.")
            lo, hi = f["range"]
            if not lo <= v <= hi:
                raise ProfileError(f"{f['label']} must be between {lo} and {hi}.")
            out[f["key"]] = int(v) if float(v).is_integer() else round(float(v), 3)
        else:
            if not isinstance(v, str):
                raise ProfileError(f"{f['label']} must be text.")
            if v.strip():
                out[f["key"]] = v.strip()[:MAX_TEXT]
    extra = raw.get("extra") or []
    if not isinstance(extra, list):
        raise ProfileError("Extra settings must be a list of name/value pairs.")
    pairs = []
    for item in extra:
        if not isinstance(item, dict) or not isinstance(item.get("name", ""), str) or not isinstance(item.get("value", ""), (str, int, float)):
            raise ProfileError("Each extra setting needs a name and a value.")
        name, value = item.get("name", "").strip()[:60], str(item.get("value", "")).strip()[:MAX_TEXT]
        if name:
            pairs.append({"name": name, "value": value})
    if len(pairs) > MAX_EXTRA:
        raise ProfileError(f"At most {MAX_EXTRA} extra settings.")
    if len({p["name"].lower() for p in pairs}) != len(pairs):
        raise ProfileError("Two extra settings have the same name.")
    if pairs:
        out["extra"] = pairs
    return out


def clean_name(raw) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ProfileError("The profile needs a name.")
    return raw.strip()[:60]


# -- storage -------------------------------------------------------------------------
def _version_row(r) -> dict:
    item = dict(r)
    item["settings"] = json.loads(item.get("settings") or "{}")
    return item


def create(conn, name, settings, note: str = "") -> dict:
    name, settings = clean_name(name), clean_settings(settings)
    with conn:
        if conn.execute("SELECT 1 FROM profiles WHERE lower(name) = lower(?)", (name,)).fetchone():
            raise ProfileError(f"There's already a profile called {name}.")
        now = time.time()
        pid = conn.execute("INSERT INTO profiles (name, created_at) VALUES (?, ?)", (name, now)).lastrowid
        conn.execute("INSERT INTO profile_versions (profile_id, version, created_at, settings, note) VALUES (?, 1, ?, ?, ?)",
                     (pid, now, json.dumps(settings), str(note or "")[:200]))
        if get_current(conn) is None:
            _set_meta(conn, pid)
    return get(conn, pid)


def edit(conn, profile_id: int, name=None, settings=None, note: str = "") -> dict:
    """Rename and/or save new settings. New settings make a new version; the same settings
    again make none."""
    p = get(conn, profile_id)
    if p is None:
        raise ProfileError("No such profile.")
    with conn:
        if name is not None:
            name = clean_name(name)
            clash = conn.execute("SELECT 1 FROM profiles WHERE lower(name) = lower(?) AND id != ?", (name, profile_id)).fetchone()
            if clash:
                raise ProfileError(f"There's already a profile called {name}.")
            conn.execute("UPDATE profiles SET name = ? WHERE id = ?", (name, profile_id))
        if settings is not None:
            settings = clean_settings(settings)
            if settings != p["latest"]["settings"]:
                conn.execute("INSERT INTO profile_versions (profile_id, version, created_at, settings, note) "
                             "VALUES (?, ?, ?, ?, ?)", (profile_id, p["latest"]["version"] + 1, time.time(),
                                                        json.dumps(settings), str(note or "")[:200]))
    return get(conn, profile_id)


def get(conn, profile_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
    if r is None:
        return None
    p = dict(r)
    versions = [_version_row(v) for v in conn.execute(
        "SELECT v.*, (SELECT count(*) FROM sessions s WHERE s.profile_version_id = v.id) AS sessions "
        "FROM profile_versions v WHERE profile_id = ? ORDER BY version DESC", (profile_id,))]
    p["versions"] = versions
    p["latest"] = versions[0]
    p["sessions"] = sum(v["sessions"] for v in versions)
    return p


def list_all(conn) -> list[dict]:
    ids = [r[0] for r in conn.execute("SELECT id FROM profiles ORDER BY lower(name)")]
    cur = get_current(conn)
    out = []
    for i in ids:
        p = get(conn, i)
        p["current"] = i == cur
        out.append(p)
    return out


def version(conn, version_id: int) -> dict | None:
    r = conn.execute("SELECT v.*, p.name FROM profile_versions v JOIN profiles p ON p.id = v.profile_id "
                     "WHERE v.id = ?", (version_id,)).fetchone()
    return _version_row(r) if r else None


def get_current(conn) -> int | None:
    r = conn.execute("SELECT value FROM meta WHERE key = 'current_profile'").fetchone()
    if r is None:
        return None
    try:
        pid = int(r[0])
    except (TypeError, ValueError):
        return None
    return pid if conn.execute("SELECT 1 FROM profiles WHERE id = ?", (pid,)).fetchone() else None


def _set_meta(conn, profile_id: int) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('current_profile', ?)", (str(profile_id),))


def set_current(conn, profile_id: int) -> None:
    if get(conn, profile_id) is None:
        raise ProfileError("No such profile.")
    with conn:
        _set_meta(conn, profile_id)


def latest_version_id(conn, profile_id: int | None) -> int | None:
    if profile_id is None:
        return None
    r = conn.execute("SELECT id FROM profile_versions WHERE profile_id = ? ORDER BY version DESC LIMIT 1",
                     (profile_id,)).fetchone()
    return r[0] if r else None
