# Fortnite Aim Coach

A passive coach for controller aim in Fortnite Creative aim maps. It reads your
controller (and, from Milestone 2, a small crop of your screen) while you play,
then scores your aim afterwards and suggests settings changes.

**Status: Milestone 1 of 6** (controller logger, live stick view, report-rate
test, deadzone test).

## What it never does

- It only **reads** the controller (XInput `Get` calls). It never sends inputs,
  emulates or remaps a controller, and has no virtual-device or macro code.
- It never touches Fortnite: no process access, no memory reads, no injection,
  no overlay, no files in Fortnite's folders.
- Feedback only appears in the dashboard after a test or session, never in game.
- The dashboard listens on `127.0.0.1` only (the app refuses to start with any
  other address in `config.toml`) and nothing is uploaded. It only accepts
  requests addressed to this PC's own names, its pages may not be shown inside
  another site, and they load nothing but the app's own files.
- It runs only when you start it. No auto-start, no background service.

## Setup

Python 3.11 or newer (3.13 and 3.11 tested). `aim.cmd` looks for 3.13 in its
usual install folder, then asks the `py` launcher for 3.13, 3.12 or 3.11, and
says so plainly if none is there; it never falls back to plain `python` (which
can be the Microsoft Store stub). Milestone 1 needs **no packages**: everything
is Python's standard library. The chart library (uPlot, MIT) is a vendored file
in `aimcoach/web/vendor/`.

## Run it (from VS Code's terminal in this folder)

```powershell
.\aim serve
```

Opens the dashboard in its own window at http://127.0.0.1:8788/. Closing the
window stops the app about 10 s after the last dashboard page closes (so a
reload doesn't count). Ctrl+C in the terminal stops the app at once, but leaves
the window open on a page that can't reach it; close that yourself. If
the aim coach is already running, `aim serve` opens its page instead. If another
program is using port 8788, it says so and stops; set `dashboard.port`.
A test keeps running if you switch pages or themes, and its result shows when
you come back to its page. If the dashboard loses contact with the app for about
5 s, it says so instead of waiting forever.

```powershell
.\aim probe 30
```

Terminal-only check for 30 seconds: detected controller, raw stick values,
report rate and logger rate.

```powershell
py -3.13 -X utf8 -m unittest discover -s tests -v
```

Runs the unit tests. On the owner's PC the same three commands are also VS Code
tasks (Terminal → Run Task → "Aim: …") and debug configurations; `.vscode/` is
kept out of git.

## How it works

### Controller logger

A separate process (`aimcoach/controller/logger.py`) reads XInput 1000 times a
second (`controller.poll_hz`). Separate so that screen capture and analysis in
the main process can never delay a read. Each time the pad's packet number
changes (a new report), it stores one sample: time, buttons, triggers and both
sticks as raw values (-32768..32767, no deadzone applied).

Timestamps come from `time.perf_counter_ns()` (Windows QueryPerformanceCounter),
which every process on the PC shares, so screen frames in Milestone 2 line up
with controller samples. A sample's time is when the logger saw the change. That
is after the pad's own delay, the Bluetooth or USB link and the driver (several
ms over Bluetooth), plus up to one gap between reads. Gaps are usually about
1 ms, but grow when the PC is busy (5–8 ms measured with every core loaded).

Once a second the logger reports how it is keeping up: reads per second, the gap
between reads that 99% stay under and the worst one, stalls (gaps longer than
`controller.stall_warn_ms`, 4 ms) and "possibly skipped" reports (the packet
number jumped by more than 1 between two reads). Microsoft only promises the
packet number changes when the state does, not by how much, so check what's
normal for your pad on a quiet PC before reading anything into skips. Each
deadzone and rate test keeps this summary for its own seconds. If the controller
disappears it reports a disconnect and looks for it again every second. The
battery level is re-read once a minute.

**Which controller:** slots are numbered 1–4, as on the pad's player light, in
`config.toml`, `aim probe` and the dashboard. In "auto" the logger reads the
first pad that isn't possibly virtual. Steam Input, ViGEm and DS4Windows present
their virtual pads as an Xbox 360 controller (045E:028E), and their values have
already been through their own deadzone, so a pad with those ids, or with no
ids, is flagged "may be virtual". Real Xbox 360 pads have the same ids. When
more than one pad is connected, or the one being read may be virtual, the Devices
page lists every slot and lets you pick one until the app restarts. To keep a
choice, set `controller.slot`.

**One entry per model:** a "controller" in the app is a model (vendor and
product id), not one physical pad. Two identical pads share one entry and one
drift history, and so do all pads that report no ids.

If the logger process itself stops unexpectedly, the app logs why (with the
error's traceback in `data/logs/aimcoach.log`) and starts it again after 1, 2,
5, 10 and 30 s; after five failed restarts the dashboard says so. The logger
also exits on its own if the main process is killed, so nothing is left running
in the background. Ctrl+C in the terminal stops the main process, which then
stops the logger.

### Report rate ("polling rate")

XInput only delivers a new packet when something changes, so a resting pad sends
nothing, and a stick resting slightly off centre sends only when its wobble
changes the value (which would read as half the rate). The rate is therefore
measured only between reports where a stick is pushed past 15%; gaps longer than
`idle_gap_ms` (40 ms) are ignored, and

```
rate = 1 / median(gap between reports)
```

"Fastest" uses the 10th-percentile gap (with 1 ms reads it mostly shows that
rounding). A pad faster than half the logger's rate is shown as "≥" (at least),
and that is saved with the test. Wireless Xbox pads usually come out around
125–130 Hz. USB is usually faster. The app calls a pad "wireless" when XInput
reports a battery; it can't tell Bluetooth from the Xbox Wireless Adapter.

### Deadzone test

1. Press Start and hold the controller. For 15 s, push each stick all the way
   to the edge and let it snap back, about 8 times each. Sticks often stop a
   little off centre after a flick, which a resting test alone never sees.
2. Then put the controller down. After a 3 s countdown, 10 s of resting values
   are recorded.
3. Each value counts for as long as it lasted (XInput reports changes only), so
   averages are time-weighted.
4. Per stick, in % of full tilt:
   - **resting peak**: the distance from centre, `sqrt(x² + y²)`, that the stick
     stays under 99.5% of the time. Blips shorter than that (50 ms of a 10 s
     test) are ignored.
   - **after flicks**: where it stopped 150 ms after each flick came back
     (past 50%, then under 25%), if it wasn't pushed again by then
   - **rests at**: time-weighted mean x and y
   - **wobble**: RMS distance from that mean
5. Deadzone to start from = `max(5, ceil(max(resting peak, worst release) + 1))` %.
   It starts at 5% and only goes higher when the stick drifts or stops off
   centre. Margin, floor, number of flicks (0 skips that phase) and phase
   lengths are in `config.toml` (`[deadzone]`).
6. **It's a starting point, not a proven setting.** These are raw XInput
   values. Epic doesn't publish the scale or shape of Fortnite's deadzone
   slider, so nobody has confirmed that 6% here means 6% there. Check it in
   game: set the slider to the number, let go of the stick, and the view
   shouldn't move.
7. The resting part is marked "moved" and not saved if a button or trigger is
   pressed, or a stick sits more than 12% from centre for 20 ms or longer.
   Releases that stop more than 12% off centre are left out with a warning.
   If the controller disconnects mid-test, nothing is saved.

Results are saved per controller model with the date, so the Drift history
chart shows if a stick gets worse over time. Two identical pads share one
history (see "One entry per model" above). Give each model a name on the
Devices page.

## Capture test (before Milestone 2)

`tools/capture_spike.py` checks whether the screen can be read fast enough for
Milestone 2. It reads a 480×480 crop from the centre of the main monitor with
DXGI Desktop Duplication (the `dxcam` package) and reports:
- new frames per second;
- frames Windows says were missed;
- how old each frame was when it arrived;
- how long the copy took;
- CPU use.

It keeps **no pictures**, only those numbers, in `data/spikes/`. Like a screen
recorder, it only reads the screen and never touches the game.

It runs in the project's own Python environment, `.venv` (not in git). These
commands create it once and install the three packages the owner approved:

```powershell
py -3.13 -m venv .venv
```

```powershell
.venv\Scripts\python -m pip install --only-binary :all: dxcam==0.3.0 numpy==2.5.5 comtypes==1.5.0
```

Then, one run per display mode, each in the same Creative aim map:

```powershell
.venv\Scripts\python -X utf8 tools\capture_spike.py --mode fullscreen
```

It beeps twice, waits 10 s so you can switch to the game and start playing,
measures for 60 s, then gives one long beep. Run it again with `--mode
borderless` after changing Fortnite's Window Mode. The app itself still needs
no packages.

## Settings and the database

`config.toml` is checked when the app starts. A typo in a section or setting
name, a value of the wrong type (`"1000"` instead of `1000`, `5.5` where a whole
% is needed) or a value out of range stops the app with a message naming the
setting, instead of being ignored. `dashboard.host` must be exactly `127.0.0.1`.

The database (`data/aimcoach.db`) is upgraded in numbered steps. Each step
applies completely or not at all, so a failed upgrade never leaves a half-made
database. A database from a newer version of the app, or a file that isn't a
database, stops the app with a message saying what to do.

## Folder layout

```
aim.cmd                 launcher (finds Python 3.11+, runs "-m aimcoach")
config.toml             all thresholds, rates, sizes and hotkeys
aimcoach/
  __main__.py           command line: serve, probe
  config.py             defaults + config.toml, with the 127.0.0.1 check
  db.py                 SQLite schema (numbered migrations) and queries
  server.py             dashboard server, live stream, test jobs
  controller/
    xinput.py           read-only XInput bindings (ctypes)
    logger.py           the logger process
    manager.py          main-process side: latest state, history, recorders
  analysis/
    deadzone.py         deadzone test maths
    rates.py            report-rate maths
  web/                  dashboard (HTML, CSS, JS, vendored uPlot)
tests/                  unit tests
tools/capture_spike.py  capture test before Milestone 2 (uses .venv; not app code)
THIRD_PARTY.md          code and ideas from elsewhere, with licences and sources
data/                   database and logs (created on first run, not in git;
                        the log rotates at about 1 MB, three old files kept)
```

## Milestones

1. ✅ Controller logger + deadzone test
2. Screen capture (DXGI) + timestamp sync
3. Target calibration + detection
4. Metrics + scoring (unit-tested with synthetic flicks)
5. Full dashboard: sessions, profiles, runs
6. Suggestions + A/B testing
