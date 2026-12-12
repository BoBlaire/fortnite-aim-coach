"""Screen capture (Milestone 2): a centre crop of the main monitor, read with DXGI Desktop
Duplication through dxcam in its own process. Read-only, like a screen recorder."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PACKAGES = ("dxcam", "numpy", "comtypes")
TESTED_DXCAM = "0.3.0"


def available() -> tuple[bool, str]:
    """Can this Python record the screen? (ok, message for the dashboard)"""
    missing = [p for p in PACKAGES if importlib.util.find_spec(p) is None]
    if not missing:
        return True, ""
    venv = Path(__file__).resolve().parents[2] / ".venv" / "Scripts" / "python.exe"
    if venv.exists() and Path(sys.executable).resolve() != venv.resolve():
        return False, ("Screen capture needs the project's .venv Python, but the app was started with "
                       f"{sys.executable}. Start it with .\\aim serve from the project folder.")
    return False, ("Screen capture needs the packages dxcam, numpy and comtypes in the project's .venv. "
                   "See \"Capture test\" in the README for the two install commands.")
