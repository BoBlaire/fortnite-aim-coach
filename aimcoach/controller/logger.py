"""The controller logger: runs in its own process so screen capture and analysis in
the main process can never delay a controller read.

Every poll it asks XInput for the state. When dwPacketNumber changed (the pad
sent a new report) it records one sample:

    (t_ns, packet, buttons, lt, rt, lx, ly, rx, ry)

t_ns is time.perf_counter_ns(), i.e. Windows' QueryPerformanceCounter. That clock
is shared by every process on the PC, so screen frames (Milestone 2) are stamped
on the same clock. A sample's time is when we *saw* the change: at most one poll
period (1 ms at 1000 Hz) after the pad sent it.

Messages sent to the main process over the pipe:
    ("samples", [sample, ...])         about every 10 ms while reports arrive
    ("event", {"kind": "connected", **device info}) / ("event", {"kind": "disconnected", ...})
    ("event", {"kind": "error", "message": ..., "traceback": ..., "fatal": bool})
    ("stats", {...})                    once a second: achieved poll rate, stalls
"""

from __future__ import annotations

import multiprocessing as mp
import signal
import threading
import time
import traceback

FLUSH_NS = 10_000_000          # send collected samples every 10 ms
STATS_NS = 1_000_000_000       # loop statistics once a second
SCAN_NS = 1_000_000_000        # look for a controller once a second while none is connected


def _ignore_ctrl_c() -> None:
    """Ctrl+C in the terminal reaches every process on the console. The main process
    stops the logger itself, so the logger must not die first (that looked like a crash)."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def run(conn, stop_event, poll_hz: int, slot_cfg, stall_warn_ms: float, xinput_factory=None) -> None:
    """Entry point of the logger process. xinput_factory is for tests (a fake pad)."""
    if threading.current_thread() is threading.main_thread():
        _ignore_ctrl_c()
    parent = mp.parent_process()  # None when run in a thread (tests)

    def parent_gone() -> bool:
        return parent is not None and not parent.is_alive()

    def send(msg) -> bool:
        try:
            conn.send(msg)
            return True
        except (BrokenPipeError, EOFError, OSError):
            return False  # the main process is gone

    if xinput_factory is None:
        from .xinput import XInput as xinput_factory
    try:
        xi = xinput_factory()
    except OSError as e:
        send(("event", {"kind": "error", "message": f"XInput isn't available: {e}", "fatal": True}))
        return
    try:
        _loop(xi, send, stop_event, parent_gone, poll_hz, slot_cfg, stall_warn_ms)
    except Exception as e:  # noqa: BLE001 - reported to the main process, which logs it and restarts us
        send(("event", {"kind": "error", "message": f"The controller logger crashed: {type(e).__name__}: {e}",
                        "traceback": traceback.format_exc(), "fatal": False}))


def _loop(xi, send, stop_event, parent_gone, poll_hz: int, slot_cfg, stall_warn_ms: float) -> None:
    from .xinput import ERROR_SUCCESS, XINPUT_STATE

    period = int(1e9 / poll_hz)
    stall_ns = int(stall_warn_ms * 1e6)
    fixed_slot = None if slot_cfg == "auto" else int(slot_cfg)
    slot = None
    st = XINPUT_STATE()
    last_packet = None
    batch: list[tuple] = []
    now = time.perf_counter_ns
    t = now()
    next_tick = t
    last_flush = last_stats = last_loop = t
    last_scan = 0
    polls = stalls = 0
    worst_gap = 0
    announced_none = False

    while not stop_event.is_set():
        t = now()
        gap = t - last_loop
        last_loop = t
        if slot is None:
            # No controller: scan once a second (XInputGetState on empty slots is slow).
            if t - last_scan >= SCAN_NS:
                last_scan = t
                if parent_gone():
                    return  # main process was killed: never linger in the background
                slots = [fixed_slot] if fixed_slot is not None else range(4)
                found = next((s for s in slots if xi.get_state(s, st)[0] == ERROR_SUCCESS), None)
                if found is not None:
                    slot = found
                    last_packet = None
                    if not send(("event", {"kind": "connected", **xi.describe(slot)})):
                        return
                    announced_none = False
                    next_tick = now()
                    last_loop = last_stats = next_tick
                    polls = stalls = worst_gap = 0
                    continue
                if not announced_none:
                    announced_none = True
                    if not send(("event", {"kind": "none"})):
                        return
            stop_event.wait(0.05)
            continue

        polls += 1
        if gap > worst_gap:
            worst_gap = gap
        if gap > stall_ns:
            stalls += 1
        res, _ = xi.get_state(slot, st)
        t = now()
        if res != ERROR_SUCCESS:
            if batch:
                send(("samples", batch))
                batch = []
            if not send(("event", {"kind": "disconnected", "slot": slot, "t_ns": t})):
                return
            slot = None
            last_scan = t  # wait a second before scanning again
            continue
        if st.dwPacketNumber != last_packet:
            last_packet = st.dwPacketNumber
            g = st.Gamepad
            batch.append((t, last_packet, g.wButtons, g.bLeftTrigger, g.bRightTrigger,
                          g.sThumbLX, g.sThumbLY, g.sThumbRX, g.sThumbRY))
        if batch and t - last_flush >= FLUSH_NS:
            if not send(("samples", batch)):
                return
            batch = []
            last_flush = t
        if t - last_stats >= STATS_NS:
            if parent_gone():
                return
            secs = (t - last_stats) / 1e9
            if not send(("stats", {"poll_hz": polls / secs, "worst_gap_ms": worst_gap / 1e6,
                                   "stalls": stalls, "t_ns": t})):
                return
            polls = stalls = worst_gap = 0
            last_stats = t

        # Deadline pacing: sleep until the next tick. When a sleep runs long the next
        # one is shorter, so the average holds at poll_hz without burning a core.
        next_tick += period
        remaining = next_tick - now()
        if remaining > 0:
            time.sleep(remaining / 1e9)
        elif remaining < -5 * period:
            next_tick = now()  # fell far behind (PC busy): don't try to catch up in a burst

    if batch:
        send(("samples", batch))
