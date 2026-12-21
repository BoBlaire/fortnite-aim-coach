# Fortnite Aim Coach

A passive coach for controller aim in Fortnite Creative aim maps. It reads your
controller and a small crop of your screen while you play, then scores your aim
afterwards and suggests settings changes.

**Status: Milestone 5 of 6.** Built: the controller logger, live stick view,
report-rate and deadzone tests (Milestone 1); recorded sessions, with the
controller and the screen crop on one clock (Milestone 2); finding the target in
every frame, with a check you do by eye (Milestone 3); aim metrics and a
session score (Milestone 4); the dashboard: Home with the score trend, settings
profiles with versions, Calibration, and per-pad history (Milestone 5). Not
yet built: suggestions and A/B testing.

## What it never does

- It only **reads** the controller (XInput `Get` calls). It never sends inputs,
  emulates or remaps a controller, and has no virtual-device or macro code.
- It only **reads** the screen during a session, like a screen recorder (DXGI
  Desktop Duplication), and only a square from the middle of the main monitor.
- The Start/Stop keys are read the way any program can ask whether a key is
  down. Nothing registers, blocks or sends keys, so the game still gets them.
- It never touches Fortnite: no process access, no memory reads, no injection,
  no overlay, no files in Fortnite's folders.
- Feedback only appears in the dashboard after a test or session, never in game.
  While a session records, the dashboard shows only the time left: no stick
  values, no rates. The only signal during play is the start and end beeps.
- The dashboard listens on `127.0.0.1` only (the app refuses to start with any
  other address in `config.toml`) and nothing is uploaded. It only accepts
  requests addressed to this PC's own names, its pages may not be shown inside
  another site, and they load nothing but the app's own files.
- It runs only when you start it. No auto-start, no background service.

## Setup

Python 3.11 or newer (3.13 and 3.11 tested). `aim.cmd` looks for 3.13 in its
usual install folder, then asks the `py` launcher for 3.13, 3.12 or 3.11, and
says so plainly if none is there; it never falls back to plain `python` (which
can be the Microsoft Store stub). The chart library (uPlot, MIT) is a vendored
file in `aimcoach/web/vendor/`.

Recording sessions needs three packages, approved by the owner, in the
project's own environment `.venv` (not in git). `aim.cmd` uses `.venv` first
when it exists. Create it once:

```powershell
py -3.13 -m venv .venv
```

```powershell
.venv\Scripts\python -m pip install --only-binary :all: dxcam==0.3.0 numpy==2.5.5 comtypes==1.5.0
```

Without them, everything except sessions still works, and the Sessions page
says what's missing.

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
.venv\Scripts\python -X utf8 -m unittest discover -s tests -v
```

Runs the unit tests. Use the `.venv` Python: the detection and analysis tests
need numpy and are skipped without it. On the owner's PC the same three commands are also VS Code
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

### Sessions (Milestone 2)

1. Put Fortnite in **Windowed Fullscreen** on the main monitor, with its frame
   rate limit at your refresh rate. Exclusive Fullscreen also records, but
   alt-tabbing in or out makes Windows interrupt screen reading for a moment.
2. On the **Sessions** page, type the map's island code and the game version
   (or the date). Both are remembered for next time: results from different
   patches shouldn't be compared. Press **Start session**, or press **F9** in
   the game.
3. Three short beeps, then a higher beep: it's recording. One long beep at the
   end (2 minutes by default). **F10**, or **Stop and keep it** on the page,
   ends it early and keeps it. **Discard** throws it away.
4. The session's page shows how the recording went.

**What gets recorded:**
- **Controller:** every report from the logger (the same 1000 Hz reads as the
  tests).
- **Screen:** every new frame of a 480×480 square from the middle of the main
  monitor, losslessly (about 0.7 MB a frame, roughly 13 GB for 2 minutes at
  165 fps).

**One clock:** each frame carries the time Windows showed it, read from
QueryPerformanceCounter. That's the same clock that timestamps the controller
reports (`time.perf_counter_ns`, checked by a test), so "stick moved" and
"screen changed" line up to the microsecond. The page also shows how long
frames took to reach the recorder (about 1–2 ms).

**What the page checks:**
- **Frame rate:** new frames per second against the expected rate
  (`capture.fps`). Below 80% of it gets a warning: Fortnite caps its frame rate
  in menus and when it's in the background.
- **Missed frames:** frames Windows merged before the recorder saw them.
- **Long gaps:** gaps longer than 25 ms between frames, with when they happened.
- **Interruptions:** times Windows interrupted screen reading.
- **The controller:** logger stalls, possibly skipped reports, and
  disconnects. If the controller or the screen recorder drops out, the session
  stops there and is saved as "incomplete".

**What's kept:**
- **For every session:** 12 stills, the controller reports, the frame times
  and all the numbers, in the database and the session folder
  `data/sessions/<date-time>/`.
- **Raw frames:** only for the newest 3 sessions (`capture.keep_recordings`).
  They're deleted earlier when you save a session's check with nothing
  marked wrong (see Targets below).
- **Deleting by hand:** each session's page can delete just its raw frames, or
  the whole session.

**How the recorder works:** it runs in its own process. dxcam's colour
conversion is pinned to one thread there: by default it starts threads on
every core for a crop this size, and those took 12 cores and stalled the
controller logger in the first live test.

### Targets (Milestone 3)

Right after a session is saved, the app looks for the target in every frame:
about 40 seconds for 2 minutes of footage (`analysis.auto`). An older session
whose raw frames are still on disk has a **Find the targets** button. Built
for the owner's aim map (`2653-4796-4758`): grey training dummies in front of a
plain blue backdrop.

**In one frame:**
1. Mark the pixels that differ from the backdrop colour (the frame's most
   common colour, so it adapts to the light). Leave out warm colours (pink
   tracers, yellow casings, orange damage numbers) and near-white ones (tracer
   cores, the crosshair).
2. Work on a grid of 4×4 px cells. Rows that are mostly marked (the floor, the
   top edge of the wall) are dropped.
3. Find the connected shapes. Join pieces stacked above each other (a tracer
   across the body cuts it in two). Trim each to its tall core of columns
   (hit sparks beside the body add only a few cells per column).
4. The target is the biggest standing shape: taller than wide, at least 56 px,
   not cut by the crop's edge, and not your own gun. In hip-fire your
   character shows at the crop's left edge; a dark box next to it is the gun.

**Over the whole session:**
- **Too small:** a box much smaller than the usual target for the same aim
  state (aiming in zooms the camera) is an effect, like the respawn ring, and is
  dropped.
- **Stretched:** a box stretched upward by a damage number is cut back to the
  usual height (the feet are right).
- **Short misses:** a miss of up to 50 ms (`analysis.fill_gaps_ms`) between
  two matching boxes is filled in.

**Your check:** the session's page shows 16 random frames with their boxes
(green: found; yellow: filled in; none: no target). Click every frame that's
wrong and save. With nothing marked wrong, the raw frames are deleted; the
target positions, stills and timings stay. With anything marked, they stay so
the detector can be improved and the session analysed again.

**What's saved:** the target's box in every frame, how much of the session
had it, and a chart of where it was relative to the crosshair. Milestone 4's
metrics are built on these.

**Known limits:**
- A spray of bullet-impact sparks at the crosshair, right after a dummy dies,
  can get a box for a few frames.
- Far dummies under 56 px (hip-fire) and dummies cut by the crop's edge aren't
  boxed.
- A dummy in the darkened pause-menu view next to your character can be
  dropped.

**Turn rate:** this measures how fast the camera turns for each stick tilt,
the delay, and where turning starts. It compares the right stick with how the
target slides across the screen, so it only works when the targets stand
still. It checks that first: after the stick comes to rest, the slide must stop.
On the owner's aim map it doesn't, because the dummies walk (about 230–720 px/s
on screen while the stick rests). So there it says so, and doesn't draw a
wrong curve.

### Your aim (Milestone 4)

Every analysed session gets a score and the metrics behind it, on its page
("Your aim") and in the sessions list. They're made from the saved target
positions and the controller reports, not the raw frames. So when these
definitions improve, every session is scored again, even after its raw frames
are gone.

The owner's aim map is a **tracking drill**: the dummies walk and can't be
killed, and you aim in and fire almost all the time. So the score is about
staying on a moving target. The flick metrics from REVIEW.md's borrow list
(B1–B4) are used for re-finding a target after losing it.

"On target" means the crosshair (the middle of the recorded square) is inside
the target's box. The box is the detector's, which follows the body's tall core.
That makes it a fair yardstick between sessions on the same map and settings,
not an exact hitbox.

**Time weighting:** times are weighted by how long each frame was on screen,
up to 50 ms per frame, so a stall or a pause doesn't count for more than it
showed.

**The score and the tracking metrics:**

| Metric | What it is |
|---|---|
| **Score** | Time on target, as a share of the whole session. Losing the target (it leaves the 480 px square) counts against it too. |
| While in view | Time on target while a target is in view. Split into aimed-in and hip-fire (left trigger past 25%), and into the session's first and second half. |
| Typical miss | How far the target's centre is from the crosshair horizontally, in the target's own widths (median while in view). The lean is the signed median: whether the crosshair sits left or right of the target. |
| Where on the body | 0 = top of the box, 1 = its feet, while the crosshair is horizontally on the target. |
| Passing through | Going from more than half a width on one side to more than half a width on the other within 250 ms, per minute in view (at most once per 100 ms). |

**Re-finds** (a target comes into view with the crosshair off it):

| Metric | What it is |
|---|---|
| First touch | Time until the crosshair is first on it, within 1.5 s. |
| Settled | On it and staying on for 150 ms. This is the settle rule of Fradet, Lee & Dounskaia 2008 (B1) without its "under 5% of peak speed" part, which doesn't fit targets that keep moving. |
| Overshoot | After the first touch, it went more than half a width to the other side before settling (B4). |
| Corrections | Turns in the error's direction of travel before settling, above a noise floor (B2, Meyer et al. 1988). |
| Path | The error's travelled path divided by the straight distance; 1× means straight (B4, path efficiency). |
| Throughput | B3: We = 4.133 × the SD of where re-finds settled, IDe = log2(D/We + 1), TP = IDe/MT (ISO 9241-9; Ramcharitar & Teather 2017). Only with 10 or more settled re-finds, and labelled approximate: aim-map re-finds don't come in fixed distances and sizes. Thumbstick studies report about 1.5–2.4 bits/s. |

**Right stick:** the median tilt while a target is in view, the share of that
time at full tilt (95% or more; a lot of it hints the look speed is too low),
and left/right reversals per second (beyond 15% tilt).

**Added in Milestone 5 (metrics v2):**
- **Average and worst miss:** the worst is the 95th percentile; the single
  worst frame is noise.
- **Jitter:** how much the horizontal error wobbles around its own 100 ms
  average near the target, as % of a target width. Smooth tracking of a walking
  target barely raises it; fast small back-and-forth does.
- **Undershoot on re-finds:** the approach's closing speed fell under 20% of
  its peak for 50 ms or more while still more than half a width away, then it
  moved on.
- **With the session's profile:** the share of right-stick movement at or under
  the Tweak Zone, and at or under the game's right dead zone (input the game
  ignores). Approximate: raw tilt is compared with the slider values, and
  Fortnite doesn't publish the exact shape of either.

**Not measured:**
- **Reaction time** (target appears → stick starts moving): your right stick is
  almost never at rest when a target comes into view, so there's no start to
  time.
- **Drift at rest:** the deadzone test measures that.

**Clean-up first:** before anything is measured, a box that jumps away for 1–3
frames and comes back (the muzzle flash at the left edge) is replaced (detector
v3). Otherwise every such frame would look like a flick.

### Profiles (Milestone 5)

A profile is your Fortnite controller settings, typed in on the **Profiles**
page. Fortnite keeps controller settings online, and the app never reads the
game's files.

- **Fields:** the settings with their own field are named as on the settings
  screen (`aimcoach/profiles.py`, `FIELDS`). Anything else goes under "Other
  settings" as a name and a value.
- **Versions:** saving changed settings makes a new version and leaves the old
  one as it was. Saving the same settings again makes none. Each version shows
  what changed from the one before, plus your optional note.
- **Linked to sessions:** the start form picks the profile (the current one by
  default), and the session keeps that profile's latest version. A session's
  map, game version and profile version can be changed afterwards under "About
  this session". Changing the profile re-scores the session, because the Tweak
  Zone and dead-zone numbers use it.

### The other pages (Milestone 5)

- **Home** (the start page):
  - the latest and best score, the current profile, and the latest re-find time;
  - the score over time, with the profile, map and game version of each point;
  - a note wherever the game version changed (review F16: scores across a patch
    may not compare);
  - recent sessions.
- **Session page:**
  - "About this session" (map, version, profile);
  - one chart of right-stick tilt against crosshair-to-target distance, in
    target widths;
  - the re-find list (the spec's flick list), with first touch, settle time,
    overshoot, undershoot, corrections and path for each.
- **Calibration:** one row per map: how much of each session had the target
  placed, how many sessions you've checked and how many check frames were right,
  the usual target size, and links to the sessions still to check. Detection
  learns each frame's backdrop by itself, so your check on each session's page
  is the calibration step. The spec's click-a-target colour picker isn't needed
  for this map.
- **Devices:** each controller's own report-rate and deadzone history, so a new
  pad's numbers don't mix with an old one's.
- **A/B compare** comes with Milestone 6, together with the statistics it needs.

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
borderless` after changing Fortnite's Window Mode. The results (156 new frames
per second in both modes on the owner's PC) are in REVIEW.md, Batch 7.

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
  server.py             dashboard server, live stream, test and session jobs
  sessions.py           session parts: packing, summaries, stills, clean-up, beeps
  hotkeys.py            read-only F9/F10 watcher (GetAsyncKeyState)
  capture/
    worker.py           the screen-capture process (dxcam, centre crop)
    manager.py          main-process side: start, stop, messages
    frames.py           recording format, timing summary, PNG stills
  controller/
    xinput.py           read-only XInput bindings (ctypes)
    logger.py           the logger process
    manager.py          main-process side: latest state, history, recorders
  analyse.py            Milestone 3 run: every frame, the check pictures, the owner's check
  profiles.py           Milestone 5: settings profiles and their versions
  analysis/
    deadzone.py         deadzone test maths
    rates.py            report-rate maths
    targets.py          target detection in one frame, and the clean-up over a session
    turn.py             turn-rate calibration (needs still targets)
    metrics.py          Milestone 4: the aim metrics and the session score
  web/                  dashboard (HTML, CSS, JS, vendored uPlot)
tests/                  unit tests
tools/capture_spike.py  capture test before Milestone 2 (uses .venv; not app code)
tools/detect_spike.py   Gate 2 detection prototype before Milestone 3 (not app code)
THIRD_PARTY.md          code and ideas from elsewhere, with licences and sources
data/                   database, logs and sessions/ (created on first run, not
                        in git; the log rotates at about 1 MB, three old files kept)
```

## Milestones

1. ✅ Controller logger + deadzone test
2. ✅ Screen capture (DXGI) + timestamp sync
3. ✅ Target calibration + detection
4. ✅ Metrics + scoring (unit-tested with synthetic flicks)
5. ✅ Full dashboard: sessions, profiles, runs
6. Suggestions + A/B testing
