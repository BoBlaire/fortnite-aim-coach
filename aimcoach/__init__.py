"""Fortnite Aim Coach: passive controller + screen analyzer."""

import sys

__version__ = "0.1.0"
MIN_PYTHON = (3, 11)   # tomllib (config.toml) arrived in 3.11


def check_python(version=None) -> None:
    """Stop with a plain message on a Python too old to run the app."""
    v = tuple(version or sys.version_info[:3])
    if v[:2] < MIN_PYTHON:
        raise SystemExit(f"Fortnite Aim Coach needs Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer; this is "
                         f"{'.'.join(map(str, v[:3]))}. Install Python 3.13 from python.org and run it again.")


check_python()
