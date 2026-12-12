"""Controller logger and manager: threads, crashes, restarts (review Batch 1)."""

import sqlite3
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aimcoach import db
from aimcoach.config import load_config
from aimcoach.controller import logger as logger_proc
from aimcoach.controller.manager import ControllerManager, Recorder
from aimcoach.controller.xinput import ERROR_SUCCESS

ROOT = Path(__file__).resolve().parent.parent
ERROR_DEVICE_NOT_CONNECTED = 1167


def make_cfg(d: Path):
    (d / "config.toml").write_text("", encoding="utf-8")
    cfg = load_config(d / "config.toml", root=d)
    cfg.ensure_dirs()
    db.init_db(cfg.db_path).close()
    return cfg


def connected_event(name="Fake pad"):
    return {"kind": "connected", "slot": 0, "backend": "xinput", "dll": "fake", "vid": 0x045E, "pid": 0x02E0,
            "subtype": None, "connection": "wired", "battery": None, "name": name}


class FakePipe:
    """Stands in for the receiving end of the logger pipe."""

    def __init__(self, messages, stop_event=None):
        self.messages = list(messages)
        self.stop_event = stop_event

    def recv(self):
        if self.messages:
            return self.messages.pop(0)
        if self.stop_event is not None:
            self.stop_event.set()
        raise EOFError


class Collector:
    """Stands in for the sending end: keeps every message the logger sends."""

    def __init__(self):
        self.msgs = []
        self.lock = threading.Lock()

    def send(self, msg):
        with self.lock:
            self.msgs.append((time.perf_counter(), msg))

    def of(self, kind):
        with self.lock:
            return [(t, m[1]) for t, m in self.msgs if m[0] == kind]


class FakeXInput:
    """A pad whose connection follows connected(t) (t = seconds since start); it sends a
    new report on every poll while connected. crash_after makes get_state raise."""

    def __init__(self, connected=lambda t: True, crash_after=None):
        self.connected = connected
        self.crash_after = crash_after
        self.calls = 0
        self.t0 = time.perf_counter()
        self.packet = 0

    def get_state(self, slot, st):
        self.calls += 1
        if self.crash_after is not None and self.calls > self.crash_after:
            raise RuntimeError("fake XInput blew up")
        if not self.connected(time.perf_counter() - self.t0):
            return ERROR_DEVICE_NOT_CONNECTED, st
        self.packet += 1
        st.dwPacketNumber = self.packet
        st.Gamepad.sThumbRX = self.packet % 100
        return ERROR_SUCCESS, st

    def describe(self, slot):
        return {k: v for k, v in connected_event().items() if k != "kind"} | {"slot": slot}


def run_logger(fake, seconds):
    out, stop = Collector(), threading.Event()
    t = threading.Thread(target=logger_proc.run, args=(out, stop, 1000, "auto", 20),
                         kwargs={"xinput_factory": lambda: fake}, daemon=True)
    t.start()
    t.join(seconds)
    stop.set()
    t.join(2)
    return out


def pid_alive(pid: int) -> bool:
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True)
    return f'"{pid}"' in r.stdout


def run_script(d: Path, body: str, **kw) -> subprocess.Popen:
    """Run code that starts the real logger process in its own Python (spawn re-imports
    __main__, which under ``python -m unittest`` would re-run the whole test suite)."""
    script = d / "script.py"
    script.write_text(textwrap.dedent(f"""
        import sys, time
        from pathlib import Path
        from aimcoach.config import load_config
        from aimcoach.controller.manager import ControllerManager
        if __name__ == "__main__":
            d = Path(r"{d}")
            m = ControllerManager(load_config(d / "config.toml", root=d))
    """) + textwrap.indent(textwrap.dedent(body), "    "), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.Popen([sys.executable, "-X", "utf8", str(script)], cwd=d, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(Path(self.tmp.name))
        self.mgr = ControllerManager(self.cfg)

    def tearDown(self):
        self.mgr.stop()
        self.mgr._db.close()
        self.tmp.cleanup()

    def test_snapshot_is_safe_from_many_threads(self):
        """F1: the manager's one sqlite connection is used by the reader thread and
        every dashboard request thread at once."""
        self.mgr._on_event(connected_event())
        errors, wrong = [], []

        def reader():
            for _ in range(1500):
                try:
                    d = self.mgr.snapshot()["device"]
                    if d.get("display") != "Fake pad":
                        wrong.append(d.get("display"))
                except Exception as e:  # noqa: BLE001
                    errors.append(repr(e))

        def writer():
            for _ in range(200):
                try:
                    self.mgr._on_event(connected_event())
                except Exception as e:  # noqa: BLE001
                    errors.append(repr(e))

        ts = [threading.Thread(target=reader) for _ in range(4)] + [threading.Thread(target=writer)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errors[:3], [])
        self.assertEqual(len(wrong), 0, f"{len(wrong)} snapshots had the wrong device name, e.g. {wrong[:3]}")

    def test_reader_survives_a_database_error(self):
        """F2: an exception while handling one message must not kill the reader."""
        stop = self.mgr._stopping
        sample = (1, 1, 0, 0, 0, 0, 0, 0, 0)
        pipe = FakePipe([("event", connected_event()), ("samples", [sample])], stop_event=stop)
        with mock.patch("aimcoach.db.upsert_device", side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs("controller", "ERROR") as logs:
            t = threading.Thread(target=self.mgr._reader, args=(pipe,))
            t.start()
            t.join(3)
        self.assertIn("database is locked", "\n".join(logs.output))
        self.assertFalse(t.is_alive())
        self.assertEqual(self.mgr.latest, sample, "samples after the failed event were not processed")
        self.assertEqual(self.mgr.state, "error")
        self.assertIn("database", self.mgr.message)


class RecorderTests(unittest.TestCase):
    def test_late_pre_start_sample_becomes_the_starting_state(self):
        """F23: a sample made before start() but still in the pipe is newer than
        mgr.latest, so it should be the starting state."""
        with tempfile.TemporaryDirectory() as d:
            mgr = ControllerManager(make_cfg(Path(d)))
            try:
                mgr.latest = (100, 1, 0, 0, 0, 0, 0, 111, 0)
                rec = Recorder(mgr)
                rec.start()
                late = (rec.t_start - 1000, 2, 0, 0, 0, 0, 0, 222, 0)
                rec("samples", [late])
                after = (rec.t_start + 1, 3, 0, 0, 0, 0, 0, 333, 0)
                rec("samples", [after])
                samples = rec.stop()
            finally:
                mgr._db.close()
        self.assertEqual(samples[0][0], rec.t_start)
        self.assertEqual(samples[0][7], 222)
        self.assertEqual([s[7] for s in samples], [222, 333])


class LoggerLoopTests(unittest.TestCase):
    def test_crash_is_reported_with_a_traceback(self):
        """F10: an exception in the logger loop reaches the main process."""
        out = run_logger(FakeXInput(crash_after=200), 2)
        errors = [p for _, p in out.of("event") if p["kind"] == "error"]
        self.assertTrue(errors, "no error event was sent")
        self.assertIn("fake XInput blew up", errors[0]["message"])
        self.assertIn("Traceback", errors[0].get("traceback", ""))
        self.assertFalse(errors[0].get("fatal", False))

    def test_stats_reset_on_reconnect(self):
        """F24: the first stats after a reconnect must not count the disconnected time."""
        fake = FakeXInput(connected=lambda t: t < 1.3 or t > 2.5)
        out = run_logger(fake, 5.0)
        events = out.of("event")
        reconnect_t = [t for t, p in events if p["kind"] == "connected"][1]
        after = [p for t, p in out.of("stats") if t > reconnect_t]
        self.assertTrue(after, "no stats after the reconnect")
        self.assertGreater(after[0]["poll_hz"], 800)

    def test_ctrl_c_is_ignored_in_the_child(self):
        """F10: Ctrl+C goes to the whole console; the child must leave stopping to the parent."""
        code = textwrap.dedent("""
            import signal
            from aimcoach.controller import logger
            logger._ignore_ctrl_c()
            print(signal.getsignal(signal.SIGINT) is signal.SIG_IGN)
        """)
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "True", r.stderr)


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.d = Path(self.tmp.name)
        make_cfg(self.d)

    def tearDown(self):
        self.tmp.cleanup()

    def test_logger_exits_when_the_main_process_is_killed(self):
        """F7: no background process may outlive the app."""
        parent = run_script(self.d, """
            m.start()
            print(m._proc.pid, flush=True)
            time.sleep(60)
        """)
        try:
            child = int(parent.stdout.readline() or 0)
            self.assertTrue(child, parent.stderr.read() if parent.poll() is not None else "no pid")
            time.sleep(1.0)
            self.assertTrue(pid_alive(child))
            parent.kill()
            parent.wait(5)
            deadline = time.time() + 4
            while time.time() < deadline and pid_alive(child):
                time.sleep(0.2)
            alive = pid_alive(child)
            if alive:
                subprocess.run(["taskkill", "/PID", str(child), "/F"], capture_output=True)
            self.assertFalse(alive, "the logger child outlived the main process")
        finally:
            if parent.poll() is None:
                parent.kill()
            parent.communicate()

    def test_logger_is_restarted_when_it_dies(self):
        """F10: a logger child that dies unexpectedly is restarted (with backoff)."""
        p = run_script(self.d, """
            m.start()
            time.sleep(1.0)
            first = m._proc
            first.kill()
            deadline = time.time() + 8
            while time.time() < deadline and (m._proc is first or not m._proc.is_alive()):
                time.sleep(0.1)
            print(m._proc is not first, m._proc.is_alive(), m.state, flush=True)
            m.stop()
        """)
        out, err = p.communicate(timeout=30)
        self.assertEqual(out.split()[:2], ["True", "True"], out + err)
        self.assertNotEqual(out.split()[2:3], ["error"], out + err)


if __name__ == "__main__":
    unittest.main()
