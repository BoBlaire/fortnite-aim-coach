"""Settings: built-in defaults, overridden by config.toml in the project root."""

from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "general": {"data_dir": "data"},
    "dashboard": {"host": "127.0.0.1", "port": 8788, "open_in": "edge-app", "live_hz": 60},
    "controller": {
        "poll_hz": 1000,          # how often the logger asks XInput for the state
        "slot": "auto",           # "auto" or 1-4 (the player light on the pad)
        "stall_warn_ms": 4,       # a gap this long between polls counts as a stall
        "live_buffer_s": 30,      # recent samples kept in memory for the live view and rate checks
        "idle_gap_ms": 40,        # report gaps longer than this mean "sticks not moving", not a slow pad
    },
    "deadzone": {
        "countdown_s": 3, "duration_s": 10,
        "start_pct": 5,           # never recommend below this
        "margin_pct": 1.0,        # added on top of the resting peak or the worst flick stop, whichever is larger
        "moved_abort_pct": 12,    # a stick held this far from centre for 20 ms+ means it was touched
        "flicks": 8,              # flick-and-release phase: how many flicks per stick to ask for (0 = skip it)
        "flick_s": 15,            # how long the flick phase lasts
    },
    "rate_test": {"duration_s": 5, "min_reports": 50},
    "capture": {
        "crop_px": 480,           # square around the crosshair, read from the middle of the main monitor
        "fps": 165,               # the frame rate to expect (your refresh rate / Fortnite's limit)
        "big_gap_ms": 25.0,       # a gap between frames longer than this is reported
        "keep_recordings": 3,     # raw frames of only the newest N sessions stay on disk (about 13 GB each)
        "delete_video_after_analysis": True,   # delete raw frames once their analysis is checked with nothing wrong
        "keep_sample_frames": 12, # stills kept per session after the raw frames are gone
    },
    "hotkeys": {"start": "F9", "stop": "F10"},   # F1-F24; read only, the game still gets the key
    "session": {"length_s": 120, "countdown_s": 3, "beeps": True},
    "analysis": {
        "auto": True,             # analyse each session right after it's saved (Milestone 3)
        "check_frames": 16,       # random frames shown with their boxes for the owner to check
        "fill_gaps_ms": 50.0,     # a target missing for up to this long between two matching boxes is filled in
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    raw: dict
    root: Path

    def get(self, section: str, key: str):
        return self.raw[section][key]

    @property
    def data_dir(self) -> Path:
        p = Path(self.raw["general"]["data_dir"])
        return p if p.is_absolute() else self.root / p

    @property
    def db_path(self) -> Path:
        return self.data_dir / "aimcoach.db"

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)


# Allowed range (inclusive) of every number. A key's type is its default's type:
# an int default takes whole numbers only, a float default takes any number.
RANGES: dict = {
    "dashboard": {"port": (1024, 65535), "live_hz": (1, 240)},
    "controller": {"poll_hz": (60, 4000), "stall_warn_ms": (1, 1000), "live_buffer_s": (1, 600),
                   "idle_gap_ms": (5, 1000)},
    "deadzone": {"countdown_s": (0, 30), "duration_s": (2, 120), "start_pct": (0, 50),
                 "margin_pct": (0, 20), "moved_abort_pct": (1, 100),
                 "flicks": (0, 30), "flick_s": (5, 60)},
    "rate_test": {"duration_s": (1, 60), "min_reports": (5, 10000)},
    "capture": {"crop_px": (64, 1440), "fps": (1, 500), "big_gap_ms": (5, 1000), "keep_recordings": (0, 50),
                "keep_sample_frames": (0, 200)},
    "session": {"length_s": (10, 3600), "countdown_s": (0, 30)},
    "analysis": {"check_frames": (4, 64), "fill_gaps_ms": (0, 500)},
}
HOTKEY_NAMES = tuple(f"F{i}" for i in range(1, 25))
CHOICES: dict = {("dashboard", "open_in"): ("edge-app", "browser", "none")}


def _check_override(override: dict) -> None:
    """Unknown sections/keys (usually typos) and wrong types, before merging."""
    for section, values in override.items():
        if section not in DEFAULTS:
            raise ConfigError(f"unknown section [{section}] (known: {', '.join(DEFAULTS)})")
        if not isinstance(values, dict):
            raise ConfigError(f"{section} must be a [{section}] section, not a single value")
        for key, value in values.items():
            name = f"{section}.{key}"
            if key not in DEFAULTS[section]:
                raise ConfigError(f"unknown setting {name} (known: {', '.join(DEFAULTS[section])})")
            default = DEFAULTS[section][key]
            if (section, key) == ("controller", "slot"):
                if value != "auto" and (type(value) is not int or value not in (1, 2, 3, 4)):
                    raise ConfigError(f"{name} must be \"auto\" or 1-4, as on the pad's player light (got {value!r})")
            elif isinstance(default, bool):
                if not isinstance(value, bool):
                    raise ConfigError(f"{name} must be true or false (got {value!r})")
            elif isinstance(default, int):
                if type(value) is not int:
                    raise ConfigError(f"{name} must be a whole number (got {value!r})")
            elif isinstance(default, float):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ConfigError(f"{name} must be a number (got {value!r})")
            elif isinstance(default, str):
                if not isinstance(value, str) or not value.strip():
                    raise ConfigError(f"{name} must be text (got {value!r})")


def _validate(raw: dict) -> None:
    # Hard rule: the dashboard is only ever reachable from this PC. Exactly 127.0.0.1:
    # the server is IPv4-only and its Host check knows only this address.
    host = raw["dashboard"]["host"]
    if host != "127.0.0.1":
        raise ConfigError(f"dashboard.host must be 127.0.0.1 (got {host!r}): the dashboard never leaves this PC")
    for section, keys in RANGES.items():
        for key, (lo, hi) in keys.items():
            v = raw[section][key]
            if not (lo <= v <= hi):
                raise ConfigError(f"{section}.{key} must be between {lo} and {hi} (got {v})")
    for (section, key), allowed in CHOICES.items():
        if raw[section][key] not in allowed:
            raise ConfigError(f"{section}.{key} must be one of {', '.join(map(repr, allowed))} "
                              f"(got {raw[section][key]!r})")
    keys = raw["hotkeys"]
    for name in ("start", "stop"):
        if keys[name] not in HOTKEY_NAMES:
            raise ConfigError(f"hotkeys.{name} must be a function key F1-F24 (got {keys[name]!r})")
    if keys["start"] == keys["stop"]:
        raise ConfigError("hotkeys.start and hotkeys.stop must be different keys")
    dz = raw["deadzone"]
    if dz["moved_abort_pct"] <= dz["start_pct"] + dz["margin_pct"]:
        raise ConfigError("deadzone.moved_abort_pct must be above start_pct + margin_pct "
                          f"(got {dz['moved_abort_pct']} vs {dz['start_pct']} + {dz['margin_pct']})")


def load_config(path: Path | None = None, root: Path | None = None) -> Config:
    root = root or PROJECT_ROOT
    path = path or root / "config.toml"
    override = {}
    if path.exists():
        try:
            with open(path, "rb") as fh:
                override = tomllib.load(fh)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"isn't valid TOML: {e}") from None
    _check_override(override)
    raw = _merge(DEFAULTS, override)
    _validate(raw)
    return Config(raw=raw, root=root)
