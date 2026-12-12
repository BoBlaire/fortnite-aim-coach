"""Settings: built-in defaults, overridden by config.toml in the project root."""

from __future__ import annotations

import copy
import ipaddress
import tomllib
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "general": {"data_dir": "data"},
    "dashboard": {"host": "127.0.0.1", "port": 8788, "open_in": "edge-app", "live_hz": 60},
    "controller": {
        "backend": "xinput",
        "poll_hz": 1000,          # how often the logger asks XInput for the state
        "slot": "auto",           # "auto" or 0-3 (XInput player slot)
        "stall_warn_ms": 20,      # a gap this long between polls counts as a stall
        "live_buffer_s": 30,      # recent samples kept in memory for the live view and rate checks
        "idle_gap_ms": 40,        # report gaps longer than this mean "sticks not moving", not a slow pad
    },
    "deadzone": {
        "countdown_s": 3, "duration_s": 10,
        "start_pct": 5,           # never recommend below this
        "margin_pct": 1.0,        # added on top of the largest resting movement
        "moved_abort_pct": 25,    # resting movement above this means the stick was touched
    },
    "rate_test": {"duration_s": 5, "min_reports": 50},
    # Used from Milestone 2 / 5 on; listed now so the file is complete.
    "capture": {"crop_px": 480, "fps": 165, "delete_video_after_analysis": True, "keep_sample_frames": 12},
    "hotkeys": {"start": "F9", "stop": "F10"},
    "session": {"length_s": 120, "countdown_s": 3},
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
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)


def _validate(raw: dict) -> None:
    host = str(raw["dashboard"]["host"]).strip().lower()
    # Hard rule: the dashboard is only ever reachable from this PC.
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ConfigError(f"dashboard.host must be 127.0.0.1 (got {host!r}): the dashboard never leaves this PC")
    slot = raw["controller"]["slot"]
    if slot != "auto" and slot not in (0, 1, 2, 3):
        raise ConfigError(f"controller.slot must be \"auto\" or 0-3 (got {slot!r})")
    hz = raw["controller"]["poll_hz"]
    if not (60 <= hz <= 4000):
        raise ConfigError(f"controller.poll_hz must be between 60 and 4000 (got {hz})")


def load_config(path: Path | None = None, root: Path | None = None) -> Config:
    root = root or PROJECT_ROOT
    path = path or root / "config.toml"
    override = {}
    if path.exists():
        with open(path, "rb") as fh:
            override = tomllib.load(fh)
    raw = _merge(DEFAULTS, override)
    _validate(raw)
    return Config(raw=raw, root=root)
