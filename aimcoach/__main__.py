"""Command line: ``aim <command>`` (or ``py -m aimcoach <command>``).

  serve            start the controller logger and open the dashboard (Ctrl+C stops)
  probe [SECONDS]  print the detected controller, live stick values and report rate
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import time

from . import __version__, db
from .config import ConfigError, load_config


def setup_logging(cfg) -> None:
    cfg.ensure_dirs()
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    # About 1 MB per file, three old files kept (aimcoach.log.1 ... .3).
    fh = logging.handlers.RotatingFileHandler(cfg.log_dir / "aimcoach.log", maxBytes=1_000_000, backupCount=3,
                                              encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.setLevel(logging.WARNING)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(fh)
    root.addHandler(sh)


def cmd_serve(cfg, args) -> int:
    from .server import serve
    db.init_db(cfg.db_path).close()
    return serve(cfg, open_window_flag=not args.no_open, port=args.port)


def cmd_probe(cfg, args) -> int:
    """Terminal check without the dashboard: is a pad there, and do the values move?"""
    from .controller.manager import ControllerManager
    db.init_db(cfg.db_path).close()
    mgr = ControllerManager(cfg)
    mgr.start()
    try:
        for _ in range(30):
            if mgr.state not in ("starting",):
                break
            time.sleep(0.1)
        s = mgr.snapshot()
        if s["state"] != "connected":
            print(s["message"] or f"Controller state: {s['state']}")
            return 1
        d = s["device"]
        ids = f"VID {d['vid']:04X} PID {d['pid']:04X}" if d["vid"] is not None else "ids unknown"
        print(f"Controller: {d['name']} ({ids}), slot {d['slot'] + 1}, {d['connection']}"
              + (f", battery {d['battery']}" if d["battery"] else ""))
        for p in s["slots"]:
            if p["slot"] != d["slot"]:
                pids = f"VID {p['vid']:04X} PID {p['pid']:04X}" if p["vid"] is not None else "ids unknown"
                print(f"  Also in slot {p['slot'] + 1}: {p['name']} ({pids})"
                      + (" - may be virtual (Steam Input, DS4Windows...)" if p["maybe_virtual"] else ""))
        if d["vid"] is None or (d["vid"], d["pid"]) == (0x045E, 0x028E):
            print("  This one may be virtual (Steam Input, DS4Windows...): its values are after their deadzone.")
        print("Move the sticks. Values are raw (-32768..32767), no deadzone applied.\n")
        end = time.time() + args.seconds
        while time.time() < end:
            time.sleep(0.1)
            s = mgr.snapshot()
            if s["state"] != "connected":
                print("\n" + s["message"])
                return 1
            lt = s["latest"]
            rate = mgr.live_rate()
            poll = s["stats"].get("poll_hz", 0)
            if lt:
                _, _, b, ltg, rtg, lx, ly, rx, ry = lt
                r = f"{rate['median_hz']:.0f} Hz" if rate else "move the sticks"
                print(f"\rL {lx:+6d} {ly:+6d}   R {rx:+6d} {ry:+6d}   LT {ltg:3d} RT {rtg:3d}   "
                      f"reports: {r:<16} logger: {poll:5.0f} polls/s", end="", flush=True)
        print()
        return 0
    finally:
        mgr.stop()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="aim", description=f"Fortnite Aim Coach {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve", help="controller logger + dashboard")
    p.add_argument("--no-open", action="store_true", help="don't open a window")
    p.add_argument("--port", type=int, default=None)
    p = sub.add_parser("probe", help="controller check in the terminal")
    p.add_argument("seconds", nargs="?", type=float, default=15)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        cfg = load_config()
    except ConfigError as e:
        print(f"config.toml: {e}")
        return 2
    setup_logging(cfg)
    try:
        return globals()[f"cmd_{args.cmd}"](cfg, args) or 0
    except db.StorageError as e:
        print(f"Database: {e}")
        logging.getLogger("aimcoach").error("database: %s", e)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
