"""The controller logger: runs in its own process so screen capture and analysis in
the main process can never delay a controller read.

Every poll it asks XInput for the state. When dwPacketNumber changed (the pad
sent a new report) it records one sample:

    (t_ns, packet, buttons, lt, rt, lx, ly, rx, ry)

t_ns is time.perf_counter_ns(), i.e. Windows' QueryPerformanceCounter. That clock
is shared by every process on the PC, so screen frames (Milestone 2) are stamped
on the same clock. A sample's time is when this loop *saw* the change: after the
pad's own delay, the radio or USB link and the driver (several ms over Bluetooth),
plus up to one poll gap. Gaps are usually about 1 ms but grow when the PC is busy;
the stats report the 99th percentile and worst gap so that shows.

dwPacketNumber changes only when the state changes; Microsoft promises no step
size. A jump of more than 1 between two polls is counted as "skipped": reports the
loop may have missed (or a pad that counts in bigger steps - check what is normal
for yours before reading anything into it).

Messages sent to the main process over the pipe:
    ("samples", [sample, ...])         about every 10 ms while reports arrive
    ("event", {"kind": "connected", **device info}) / ("event", {"kind": "disconnected", ...})
    ("event", {"kind": "error", "message": ..., "traceback": ..., "fatal": bool})
    ("event", {"kind": "slots", "slots": [device info + maybe_virtual, ...]})  when the set of pads changes
    ("event", {"kind": "battery", "connection": ..., "battery": ...})        when it changes (checked once a minute)
    ("stats", {...})                    once a second: poll rate, worst and p99 gap, stalls, skipped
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
SLOTS_NS = 2_000_000_000       # while connected, check the other slots this often (about 0.1 ms on this PC)
BATTERY_NS = 60_000_000_000    # re-read the battery once a minute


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


def _pick(xi, answering: list[int]) -> tuple[int, dict]:
    """Auto mode: the first pad that isn't possibly virtual, else the first one."""
    from .xinput import maybe_virtual

    infos = {s: xi.describe(s) for s in answering}
    real = [s for s in answering if not maybe_virtual(infos[s]["vid"], infos[s]["pid"])]
    slot = (real or answering)[0]
    return slot, infos


def _slot_list(infos: dict) -> list[dict]:
    from .xinput import maybe_virtual

    return [{**i, "maybe_virtual": maybe_virtual(i["vid"], i["pid"])} for _, i in sorted(infos.items())]


def _loop(xi, send, stop_event, parent_gone, poll_hz: int, slot_cfg, stall_warn_ms: float) -> None:
    from .xinput import ERROR_SUCCESS, XINPUT_STATE

    period = int(1e9 / poll_hz)
    stall_ns = int(stall_warn_ms * 1e6)
    fixed_slot = None if slot_cfg == "auto" else int(slot_cfg)
    slot = None
    st = XINPUT_STATE()
    probe = XINPUT_STATE()
    last_packet = None
    batch: list[tuple] = []
    now = time.perf_counter_ns
    t = now()
    next_tick = t
    last_flush = last_stats = last_loop = last_slots = last_battery = t
    last_scan = 0
    polls = stalls = skipped = 0
    gaps: list[int] = []
    infos: dict = {}            # slot -> device info, for every pad seen in the last scan
    battery = None
    announced_none = False

    def send_slots(new: dict) -> bool:
        nonlocal infos
        if set(new) == set(infos):
            return True
        infos = new
        return send(("event", {"kind": "slots", "slots": _slot_list(infos)}))

    while not stop_event.is_set():
        t = now()
        gap = t - last_loop
        last_loop = t
        if slot is None:
            # No controller: scan once a second.
            if t - last_scan >= SCAN_NS:
                last_scan = t
                if parent_gone():
                    return  # main process was killed: never linger in the background
                slots = [fixed_slot] if fixed_slot is not None else range(4)
                answering = [s for s in slots if xi.get_state(s, probe)[0] == ERROR_SUCCESS]
                if answering:
                    slot, found = _pick(xi, answering)
                    if not send_slots(found):
                        return
                    last_packet = None
                    battery = (found[slot]["connection"], found[slot]["battery"])
                    if not send(("event", {"kind": "connected", **found[slot]})):
                        return
                    announced_none = False
                    next_tick = now()
                    last_loop = last_stats = last_slots = last_battery = next_tick
                    polls = stalls = skipped = 0
                    gaps = []
                    continue
                if not send_slots({}):
                    return
                if not announced_none:
                    announced_none = True
                    if not send(("event", {"kind": "none", "slot": fixed_slot})):
                        return
            stop_event.wait(0.05)
            continue

        polls += 1
        gaps.append(gap)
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
            if last_packet is not None:
                skipped += max(0, ((st.dwPacketNumber - last_packet) & 0xFFFFFFFF) - 1)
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
            gaps.sort()
            p99 = gaps[min(len(gaps) - 1, int(len(gaps) * 0.99))] if gaps else 0
            if not send(("stats", {"poll_hz": polls / secs, "worst_gap_ms": (gaps[-1] if gaps else 0) / 1e6,
                                   "p99_gap_ms": p99 / 1e6, "stalls": stalls, "skipped": skipped, "t_ns": t})):
                return
            polls = stalls = skipped = 0
            gaps = []
            last_stats = t
        if fixed_slot is None and t - last_slots >= SLOTS_NS:
            last_slots = t
            answering = [s for s in range(4) if s == slot or xi.get_state(s, probe)[0] == ERROR_SUCCESS]
            if set(answering) != set(infos):
                if not send_slots({s: infos.get(s) or xi.describe(s) for s in answering}):
                    return
        if t - last_battery >= BATTERY_NS:
            last_battery = t
            now_b = xi.battery(slot)
            if now_b != battery:
                battery = now_b
                if not send(("event", {"kind": "battery", "connection": now_b[0], "battery": now_b[1]})):
                    return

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
