# Fortnite Aim Coach: full audit and research review

Date: 2026-12-12. Reviewed version: 0.1.0 (Milestone 1 of 6). No code was changed for this review.

**What was reviewed.** Only Milestone 1 exists: the controller logger, live stick view, report-rate test, deadzone test, SQLite storage and the dashboard. Screen capture, target detection, aim metrics, suggestions, profiles, sessions and A/B testing are **not built yet**. So areas 1–3 and 8–9 below are audited against real code. Areas 4–7 are a design review: what the research says those parts must get right, and the risks to settle before building them.

**How it was checked.**
- I read every file. All 23 unit tests pass (`py -3.13 -X utf8 -m unittest discover -s tests`).
- I ran the logger under a fake 125 Hz pad, alone and with 24 CPU-burner processes.
- I probed the HTTP server and reproduced each bug with a small script (kept in the session scratchpad, not in the project).
- A second, independent code audit was run by a separate agent that didn't see my notes. Its findings were merged, and its two strongest reproductions I re-ran myself.
- Six research agents covered existing tools, controller testers, open-source building blocks, aiming science, small-sample statistics and Epic's rules. An auditor agent then re-read every cited page before anything went in here. Claim IDs (C-xx) refer to the Sources section. Mouse-only studies are marked as such: carrying them over to a controller is an extrapolation.

---

## Progress

- **Batch 1 (reliability core): done 2026-12-12.** F1, F2, F7, F10, F23, F24 fixed, each with a test that failed first (`tests/test_controller.py`, 8 tests). Found on the way: a logger child killed while waiting on the shared stop event left that event's lock held, so the next `stop()` hung; each child now gets its own event. Full suite 31/31. Live check without a pad: 2 min of 6 threads polling `/api/status` (12,695 requests, all 200, no server errors); after the server was stopped no logger process was left. The 2-minute run with the controller is still to do (pad was off).
- **Batch 2 (database + config): done 2026-12-12.** F8 (migrations atomic, newer or corrupt database refused with a message), F18 (every setting type- and range-checked, unknown sections and keys rejected, host exactly 127.0.0.1, bad TOML caught), F26 (log rotates at about 1 MB with three old files; each request or test thread closes its database connection), F28 (dead `controller.backend` key removed; `connected_slots()` kept for Batch 4's slot list). 11 new tests, each failed first. Full suite 42/42. Live check without a pad: 2 min of 6 threads on `/api/status`, `/api/devices`, `/api/deadzone` (12,382 requests, all 200, no server errors); no process left after stopping. The run with the controller is still to do.
- **Batch 3 (deadzone test v2): done 2026-12-12.** F3: the resting peak is now the time-weighted 99.5th percentile (a 1 ms spike no longer counts); the test is "moved" on any button press, a trigger past 30 (XInput's own threshold), or a stick held more than 12% from centre for 20 ms+ (was 25%, any duration); a flick-and-release phase comes first (8 flicks per stick, 15 s) and the number to start from uses the worse of the resting peak and the release positions. F4: the result is labelled a starting point with the reason and how to check it in game, on the page and in the README. F21: warns per stick when one reads exactly 0. F27 (column only): "Left resting" → "Left peak"; the rest of F27 is Batch 5. 11 new tests, each failed first. Full suite 53/53. Page checked on a throwaway server with a temporary database and a synthetic test (result card, note, flicks, history table, no console errors). The flick phase hasn't run with a real controller yet.
- **Batch 4 (logger timing + device choice): done 2026-12-12.** F11: per-second p99 and worst gap, stalls at 4 ms (was 20), "possibly skipped" reports from packet-number jumps (labelled as needing a check against the real pad), a timing summary kept with each deadzone and rate test, README latency text corrected. F12: the device upsert is one statement on a unique (backend, vid, pid) index with NULL ids folded together (repro before: 6 threads made 240 rows instead of 40); migration 2 merges old duplicates; the UI and README say "one entry per model". F13: the logger lists every slot every 2 s (an empty-slot read takes about 16 µs here, 130 µs worst), flags 045E:028E or no ids as "may be virtual", auto prefers a pad that isn't, and the Devices page can pin a slot until restart (a generation number stops the old logger's reader from starting a second one). F17: live and test rates use only gaps where a stick is pushed past 15%; "wireless" instead of "Bluetooth"; `at_least` stored and shown as "≥". F25: slots are 1-4 everywhere. F29: battery re-read once a minute. 13 new tests, 12 failed first (the 13th guards the moving-stick rate). Full suite 66/66. Live without a pad: Devices page on a throwaway server with fake slots (slot list, flag, pin and back to auto, timing and "≥", no console errors); the real manager switched slots 3 → auto → 2 with exactly one logger process each time and none after stopping. Not yet seen with a real pad: the skipped-report count, battery refresh, slot choice with Steam running.
- **Batch 5 (dashboard + server): done 2026-12-12.** F9: the server stops 10 s after the last dashboard page (its live stream) closes, instead of when Edge's launcher exits; checked with a launcher that exits at once (the hand-over case): still up after 3 s and while a page was open, stopped 10.4 s after it closed, no process left. F14: the running test lives in one shared watcher (`S.job`); views pick it up on mount, results show once, and a replaced view can't destroy the new view's chart; checked in the browser with a fake 9 s test (theme switch mid-test, leaving and coming back, cancel). F19: negative or huge `Content-Length`, non-object or broken JSON, bad and unknown ids give 400/404/413 with a plain message (500s no longer show Python error text); backslash, colon and `%` in static paths are refused before touching the disk; CSP (`script-src 'self'`, `frame-ancestors 'none'`), `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`; the inline theme script moved to `theme.js`. F20: a busy port is checked with `/api/status` first; another program there gets a clear message and exit code 2. F22: the rate tile uses the live value from each status update. F27: the job watcher stops after about 5 s without an answer and says so; cancel, label save and slot changes show failures. 8 new tests; 6 failed first (the "already running" path already worked, and the backslash path already ended in 404, though only after the disk was touched). Full suite 74/74; no console errors or policy blocks on the pages.
- **Batch 6 (docs truth pass): done 2026-12-12.** F31: the README now says Ctrl+C leaves the Edge window open, history is per controller model, the VS Code tasks are local (`.vscode/` isn't in git), and the test command asks for `py -3.13`. "Refuses any other address" is now true (Batch 2). Python 3.11+ is now enforced: `aimcoach` stops with a plain message on an older Python, and `aim.cmd` tries the 3.13 folder, then `py -3.13/-3.12/-3.11`, then says none was found (never plain `python`, which can be the Store stub, or `py -3`). Checked: all three launcher paths, and the full suite on Python 3.11 as well as 3.13. Stale text fixed in the `server.py` and `xinput.py` docstrings, the margin comments and the live view's ring label. New `THIRD_PARTY.md`: uPlot (the only copied code), the owner's CCU tracker styles, and every idea or number taken from elsewhere with its source and licence. 4 new tests (the Python check and launcher failed first; `config.toml` already listed every setting at its default, and its numbers were inside the validator's ranges). Full suite 78/78.
- **Batch 7 (capture spike): tool ready 2026-12-12; the in-game runs are the owner's.** You approved `dxcam` 0.3.0 (MIT, ra1nty), `numpy` 2.5.5 and `comtypes` 1.5.0, and I checked each on PyPI first. They're installed in a project-only `.venv`, not globally, from wheels only. `tools/capture_spike.py` reads a 480×480 centre crop, keeps no pictures, and saves only numbers to `data/spikes/`. dxcam counts a pointer-only update as a new frame, and the first grab carries every frame since capture began, so the tool reads Windows' own `DXGI_OUTDUPL_FRAME_INFO` and warms up first. **Desktop run here (no game), 20 s:** 187 new images/s, 1 missed, frame age median 0.94 ms (p99 2.2), copy median 0.37 ms (p99 1.7), 18% of one core. That's more than the monitor's 165 Hz. The timestamps are all unique, about 4 ms apart, probably because Windows also composes for the PC's 239 Hz "Meta Virtual Monitor" (unconfirmed). So the pipeline itself is fast and cheap enough. 5 new tests for the report maths.
  **In-game runs by the owner, 2026-12-12, 60 s each in a Creative aim map, 3440×1440 at 165 Hz:**

  | | Exclusive Fullscreen | Borderless (Windowed Fullscreen) |
  |---|---|---|
  | New frames/s | 156.3 | 156.5 |
  | Missed (AccumulatedFrames > 1) | 3 | 0 |
  | Gap between frames, median / p99 / max | 6.30 / 8.98 / 34.4 ms | 6.34 / 8.69 / 20.5 ms |
  | Frame age when read, median / p99 | 2.23 / 4.05 ms | 2.21 / 3.78 ms |
  | Copying the crop, median / p99 | 1.76 / 3.64 ms | 1.74 / 3.34 ms |
  | CPU | 37% of one core | 38% of one core |
  | dxcam warnings | 2 × access lost (0x887A0026), recovered by itself | none |

  **Gate 1 passed in both modes.** The F5 worry that exclusive-fullscreen frames might not reach Desktop Duplication didn't happen on this PC. Borderless is the better choice for Milestone 2: the same frame rate, no missed frames, and no access-lost recoveries. Those recoveries most likely came from the display-mode switch when alt-tabbing into exclusive Fullscreen; the tool doesn't log when a warning happens, so that isn't confirmed. Owner's settings during the runs: Frame Rate Limit 165, V-Sync off. Neither Fortnite nor Easy Anti-Cheat showed any message. 156/s is 95% of the limit. The game's own frame rate wasn't measured, so we can't tell how much of the remaining 5% is frames the game never drew (it may not hold 165 in that map) and how much is frames the capture missed. Windows reported only 0–3 missed frames.

## 1. Summary: the top 5

1. **The passive rules hold.** Nothing in the code sends input, emulates or passes through a controller, touches Fortnite's process, memory or files, draws an overlay or runs macros. The only Windows calls are XInput *Get* calls, including the read-only ordinal 108 for vendor and product ids. Both audits searched for `XInputSetState`, `SendInput`, ViGEm, HID writes, `OpenProcess`, memory access, hooks and Fortnite paths, and found none. There is no Critical finding. One related item: the logger process can outlive the app after a hard kill (finding F7), which goes against "no background process", so it is fixed in Batch 1.
2. **The data layer isn't thread-safe and can freeze without telling you** (F1, F2). One SQLite connection is shared by the reader thread and every dashboard request. With 4 reader threads, reproduced here, it returned *no row* for a row that exists 63,266 times in 3 seconds, plus `InterfaceError`s and a garbled text value. If the reader thread hits any database error it dies quietly: the dashboard keeps showing "connected" with frozen values. Two open dashboard tabs are enough to trigger the first. This needs fixing before anything is built on top.
3. **The deadzone number, the app's main output today, is easy to fool** (F3, F4). A 0.2 s touch to 15% is saved as "drift" with a recommendation of 16%. A thumb resting on the stick, or a button held, passes as "ok". The test also never checks the stick after a flick and release, which is where drift usually shows. Separately, nobody has confirmed that a raw XInput radial % equals Fortnite's deadzone slider %. Epic's pages couldn't be read, and the slider's shape and scale are unknown.
4. **The plan for Milestones 2–6 has two untested foundations** (F5, F6).
   - Capturing an *exclusive Fullscreen* game at 3440×1440 and 165 Hz is unproven on this PC. DXcam claims it works; forum reports say Windows 11 24H2 can break it.
   - The planned A/B default (3 runs each, ABAB) can never show a significant result. The smallest possible two-sided p is 0.10. The order also favours whichever profile goes second, because players keep improving within a session (C-29, C-31). Both need a redesign or a spike before the big milestones.
5. **It's still worth building, but narrowly and gated.** No existing tool was found that logs your real controller during Fortnite play, analyses the screen and suggests controller settings. The trainers (Aimlabs, KovaaK's, 3D Aim Trainer, Aiming.Pro) work inside their own engines, mostly for the mouse. Controller testers don't analyse aim. Fortnite AI coaches review uploaded clips only. That gap is real but not proof that nothing exists. The risky parts are capture, target detection in 3rd person and turning metrics into setting advice. No study shows how deadzone or curve changes move thumbstick performance, so suggestions must come from your own A/B results, not formulas. Plan: fix Milestone 1, then do a capture spike *before* Milestone 2. If capture plus simple target detection don't work on your map, fall back to a controller-only lab (see §5).

---

## 2. Findings

Severity: **Critical** = breaks a hard rule; **High** = wrong results or silent failure in normal use; **Medium** = wrong in some situations or a design risk; **Low** = polish, hardening or misleading text. "Repro" means the problem was shown by running code, not just by reading it.

Phase 1, how it actually works: a spawned child process reads XInput at 1000 Hz with deadline pacing. Measured: 1000/s idle with a worst gap of 1.5 ms, 2.5–2.8% of one core, and 0% with no pad (it scans once a second). It keeps a sample only when `dwPacketNumber` changes. Samples are stamped with `perf_counter_ns` (QPC) and sent to the main process in 10 ms batches over a Pipe. There, `ControllerManager` keeps the latest state, a 30 s ring buffer, `Recorder`s for tests, and a device row in SQLite. A stdlib `ThreadingHTTPServer` on 127.0.0.1:8788 serves the dashboard and streams live state over SSE at 60 Hz. Tests run as server-side jobs.

### Critical

None.

### High

| ID | Where | Finding and evidence | Fix |
|---|---|---|---|
| F1 | `controller/manager.py:38,109,142` | **One SQLite connection shared across threads with no lock.** It is used by the reader thread (`upsert_device`), every SSE thread once a second (`server.py:281`) and every `/api/status` call. Repro (`share.py`, 1 writer + 4 readers, 3 s): 3,416 "no row" results for an existing row, `InterfaceError: bad parameter or other API misuse`, `no more rows available`, and `SystemError: NULL string…`. **Readers alone** gave 63,266 wrong results and one garbled `name` value. `sqlite3.threadsafety` is 3 here, but that doesn't make one connection's cursors safe to share. The exceptions then land in `do_GET`'s handler, which writes a 500 into an SSE stream that has already started (`server.py:229-231`). | A connection per thread (as `App.conn()` already does), or a lock around `_db`. Better: keep the device id and label in memory and do no DB reads on hot paths. |
| F2 | `controller/manager.py:81-103,109` | **The reader thread dies silently on any non-EOF exception.** It only catches `EOFError`/`OSError`, while `_on_event` can raise `database is locked` and other DB errors. Repro (`reader.py`, DB locked, then a connected event): `reader alive: False, state: starting, latest: None`. After that the pipe is never drained, and the logger child blocks once the buffer fills. Likely triggers: running `probe` and `serve` together, or F1. | try/except per message with logging. No DB writes on the reader thread (queue them). If the thread dies anyway, set state to `error`. |
| F3 | `analysis/deadzone.py:50,88-95,102-113` | **The deadzone result is easy to fool.** The peak is a plain `max()` over all samples. Repros, all saved as `status ok`: <br>• a 0.2 s nudge to 15% → `rec 16`, called "drift" <br>• one 1 ms spike to 8% → `rec 9` <br>• a thumb resting at 18% for the whole test → `rec 20 drift True` <br>• a button held for the whole test → `ok`, with only a warning <br>`moved_abort_pct` 25 is far above real drift. And it only measures the stick resting after being put down, never after a flick and release. | Use a time-weighted high percentile (for example p99.5) or ignore spikes shorter than about 20 ms. Mark the test "moved" on any button or trigger press, or on a step change well above the noise. Lower the abort threshold to about 12%. Add a "flick and release ×8" phase and recommend from the spread of the release positions. |
| F4 | `analysis/deadzone.py:14-17`, README "Deadzone test" | **The recommendation assumes raw XInput radial % = Fortnite's slider %.** Fortnite's deadzone shape (radial or per-axis), scale and range weren't found on any readable Epic page (C-10 gap; the guides returned 403, 404 or 410). XInput gives raw values with no deadzone, and Microsoft says the game must apply its own (C-06), so the number the game acts on is after its own processing. | Call the number "measured resting noise: a starting point for Fortnite's slider". Confirm it in game once capture exists: set the slider to N, rest the stick, check the crosshair doesn't move. You type in the exact setting names and ranges from the menu (Batch 0). |
| F5 | design (M2) | **Exclusive Fullscreen capture at 3440×1440 and 165 Hz is unproven.** DXcam's README claims stable exclusive-fullscreen capture (C-34, the maker's own claim). Forum reports (T4) say exclusive frames may not reach Desktop Duplication on Windows 11 24H2+. Even when it works, Desktop Duplication can't deliver more new frames than the monitor shows. Every milestone after M2 depends on this. | A capture spike before Milestone 2 (Batch 7). Measure frames delivered per second, `AccumulatedFrames` > 1 (missed frames, C-08), CPU use and crop cost, exclusive vs borderless. Pick the mode from the data. |
| F6 | design (M6) | **The planned A/B default can't produce a valid answer.** <br>• Order bias: in ABABAB, A sits at positions 1, 3, 5 and B at 2, 4, 6, so B gets one extra run of practice on average. Players keep improving within a session (C-31) and warm up quickly each day (C-29); both studies are mouse-based. <br>• Too few runs: a 3 vs 3 permutation test has 20 possible orders, so the smallest possible two-sided p is 0.10. Randomizing only within pairs gives 8 orders (smallest p 0.25). A randomization test is only valid if the order really was randomized (C-33). <br>• ABBA balances practice only if the trend is linear (C-32), and the warm-up curve isn't. | Discard 1–2 warm-up runs. Use ABBA-BAAB blocks within one sitting, with the order randomized and stored. Report the effect size with an interval and say "no detectable difference" when it can't tell. Fix N before starting (no "run until significant"). Pool across sittings as blocks. |

### Medium

| ID | Where | Finding and evidence | Fix |
|---|---|---|---|
| F7 | `controller/logger.py:67-87` | **The logger child survives a hard kill of the main process.** With no pad it never calls `send`, so it never notices the parent is gone. Repro (`orphan.py`, `Stop-Process -Force` on the parent): the child was still running 10 s later. This goes against "no background service". | Check `multiprocessing.parent_process().is_alive()` in the scan loop and on every stats tick, and exit when the parent is gone. |
| F8 | `db.py:59-63`, `14-37` | **Migrations aren't atomic.** `executescript()` commits first and runs in autocommit, so `with conn:` doesn't wrap it. Repro (`migr_repro.py`): a failing migration leaves its tables behind with `user_version 0`, and the next run fails for good with "table … already exists". A database *newer* than the code opens without complaint (version 9 tested), and a corrupt file gives a raw `DatabaseError` traceback. | Put `BEGIN; …; PRAGMA user_version=N; COMMIT;` inside each script. Refuse to open if `user_version > len(MIGRATIONS)`. Show a clear message for a corrupt file. |
| F9 | `server.py:314-318,339-345` | **The Edge window can stop the server right after it starts** (reasoned from how Chromium works; not run). `watch()` treats Edge's launcher process exiting as "window closed". If an Edge window on that profile is already open (e.g. after Ctrl+C left it open), the new launch hands off to it and exits at once, so the server prints "Dashboard window closed; stopping." | Shut down when the last dashboard SSE client has been gone for N seconds, instead of watching the launcher's process id. |
| F10 | `logger.py:30`, `manager.py:81-93`, `data/logs/aimcoach.log` | **Child errors aren't logged and Ctrl+C reaches the child.** The spawned child has no logging, so its tracebacks go only to the console. Ctrl+C kills the child before the parent sets `_stop`, so a false error gets logged. It is already in the log: `01:23:38 connected` then `01:23:42 ERROR … The controller logger stopped`. | In the child: ignore SIGINT, wrap `run()` and send `("event", {"kind": "error", "message": traceback})`. In the parent: log it and restart the child with backoff. |
| F11 | `logger.py:93-95`, `config.py:20`, README "Controller logger" | **Timing under load is hidden.** With 24 CPU burners the poll gap reached 5–8 ms, but `stalls` stayed 0 because the threshold is 20 ms. Lost reports aren't counted. The README's "at most one poll (1 ms) after the pad sent it" is wrong twice: gaps can be 8 ms, and the time is when Windows delivered the report, after driver and Bluetooth delay (Gamepadla measures about 12–13 ms on Bluetooth for an Xbox Series pad, C-23). | Report the p99 and worst gap per test. Lower the stall threshold to about 4 ms. Count `dwPacketNumber` jumps of more than 1 as possible lost reports: Microsoft promises "incremented only if the status … has changed" but no step size (C-09), so first check with your real pad what a normal step is. Fix the README. |
| F12 | `db.py:23,68-79`, README | **A "device" is a model (backend, vid, pid), not one physical pad.** Two identical pads share one drift history. Every pad that reports no ids (xinput1_3, many 045E:028E clones, possibly the GameSir in XInput mode) falls into one row. The NULL-id check-then-insert isn't atomic. | Say "per model" in the UI, or ask which pad it is on connect. Make the upsert a single statement. |
| F13 | `logger.py:70-72` (auto slot) | **Auto mode takes the first XInput slot that answers.** Virtual pads report as Xbox pads: Steam Input presents "regular Xbox controller input" (C-26), and ViGEm/DS4Windows emulate an Xbox 360 pad (C-24, C-25). This PC has "Oculus Virtual Gamepad Emulation Bus" installed and Steam running. A virtual pad in slot 0 would be logged instead of the real one, and the virtual pad's values are *after* Steam's own deadzone. | List every connected slot with its id on the Devices page. Flag 045E:028E as "may be virtual". Let you pin a slot from the dashboard. Warn when both sticks read exactly 0 (already partly done, see F21). |
| F14 | `web/app.js:377-391,417-419,496` | **Test progress is tied to one view instance.** Re-rendering during a test (theme toggle, a device change at `app.js:346`) shows "Start deadzone test" while a test is running. The result goes to a page no longer on screen, and the old view's `loadHistory()` destroys the new view's chart. | Keep the job state globally (`S.job`). Views render from it when they mount, and stale instances return early. |
| F15 | design (M5) | **Hard rule: no help while playing.** The Devices page shows live sticks, which is fine for setup tests. During a recorded session the dashboard must show nothing live: no values, no rate, no score. | In session mode the server sends only "recording / time left". Live views lock until the session ends. Add a test that the session-mode stream contains no stick values. |
| F16 | design (M3–M6) | **Record the game version or date with every run.** Aim assist changed in the 23 Nov 2026 mini update ("PC controller aim assist gets a small bump up", quoted from @FortniteStatus, C-11). Runs from before and after a patch aren't comparable. | Store the date, plus a version you type in, per session. The A/B compare refuses to mix patch versions unless you ask. |

### Low and Low-Medium

| ID | Where | Finding | Fix |
|---|---|---|---|
| F17 | `analysis/rates.py:31`, `manager.py:153-156`, `app.js:269-270` | (Low-Med) The live rate halves for a resting stick that wobbles (repro: a 125 Hz pad shows `median_hz 62.5`), and the page then says "Bluetooth sends about 62 reports". "Bluetooth" is guessed from the battery type, so the Xbox Wireless Adapter gets it too. `at_least` isn't stored. "Fastest" mostly reflects 1 ms rounding. | Show the live rate only while the sticks are moving. Say "wireless". Store `at_least`. |
| F18 | `config.py:78-92,101` | (Low-Med) Config validation gaps. Raw tracebacks for `poll_hz = "1000"`, a non-table section and bad TOML. Accepted but broken: `host = "::1"` (the server is IPv4 only), `127.0.0.2` (rejected by the Host check, so everything gets a 403), negative `live_buffer_s`, a float `start_pct` truncated below the floor. Typo'd sections and the `backend` key are silently ignored. | Check type and range for every key. Reject unknown sections and keys. Host must be exactly `127.0.0.1`, as the README says. |
| F19 | `server.py:240-247,172-174,256` | Request handling: a negative `Content-Length` blocks a thread, a list body or `/api/device/abc/label` gives a 500 with the Python error text, an unknown id returns `ok`, and a raw backslash path is resolved before the containment check (a UNC path is touched; browsers can't send it). No `X-Frame-Options`, `frame-ancestors` or `nosniff`, so another page could frame the dashboard. | Clamp the length, check the body type, return 400/404, reject `\` and `:` before resolving, add the headers (CSP `default-src 'self'; frame-ancestors 'none'`, `nosniff`). |
| F20 | `server.py:325-331` | If 8788 is in use by *anything*, it prints "already running" and opens that program's page. | GET `/api/status` and check it is the aim coach first. |
| F21 | `analysis/deadzone.py:104` | Warns only when *both* sticks read exactly 0 (repro: left stick all zero, right stick noisy, no warning). | Warn per stick. |
| F22 | `app.js:257,344` | The Devices hero keeps showing the rate from page load after the sticks stop. | Update `live_rate` too. |
| F23 | `manager.py:174,178-184` | The recorder's starting state can be up to 10 ms stale (a sample from before the start, still in the pipe, is dropped). | Use such a sample as the starting value. |
| F24 | `logger.py:74-81,115-121` | The first stats after a reconnect include the disconnected time. | Reset the counters on connect. |
| F25 | `app.js:262` vs `__main__.py:56`, `config.toml` | Slot numbers are 1-based on the dashboard and 0-based in `probe` and the config. | One numbering everywhere. |
| F26 | `__main__.py:21`, `server.py:46-49` | The log file never rotates. Per-thread connections are never closed. | `RotatingFileHandler`; close connections when a request ends. |
| F27 | `app.js:207-214,285,303,385` | `runJob` polls forever on errors. Cancel and label save have no error handling. The history column "Left resting" is the *peak*, while the result card's "Rests at" is the offset. | Stop on error, show failures, rename the column "Left peak". |
| F28 | `config.py:17`, `xinput.py:113` | Dead code: the `controller.backend` key is never read, and `connected_slots()` is unused. | Remove them, or wire them up with F13. |
| F29 | `xinput.py:128-134` | Battery is read only when the pad connects. | Refresh it once a minute. |
| F30 | design | XInput only, so a GameSir in DirectInput or Switch mode is invisible. | Use the GameSir's XInput mode first. A second backend (SDL3 or hidapi) only if needed, with your approval of the package. |
| F31 | README | Other claims that don't match the code: "refuses any other address" (it accepts localhost, all of 127/8 and ::1); "per controller" (F12); "Ctrl+C stops everything" (the Edge window stays open); "Python 3.11+" (`aim.cmd` can fall back to the Store stub or 3.10, which lacks `tomllib`). | Truth pass in Batch 6. |
| F32 | project | No git repository, so there's no history to undo a fix batch with. | `git init` with a first commit before Phase 5 (your call). |

**Missing tests** (both audits): the logger loop with a fake XInput (reconnect, slot change, stats); manager reader and Recorder error paths; server handlers (Host check, `X-Aim`, traversal, bad bodies); migration failure and newer DB versions; config types and unknown keys; deadzone spike, touch, button held and release; the rate wobble case; nothing covers `app.js`.

**Checked and fine:**
- The ctypes struct layouts match the SDK: `XINPUT_STATE` 16 bytes, `XINPUT_CAPABILITIES` 20; `XINPUT_CAPABILITIES_EX` 32 with VendorId at offset 20, as SDL lays it out (independent audit).
- Deadline pacing, message order, batching and the disconnect/rescan path work.
- The Host check blocks DNS rebinding, and `X-Aim` plus no CORS blocks cross-site POSTs.
- `..`, `%2e` and `C:/` traversal are blocked, and server text goes through `esc()` (no XSS found).
- The maths of time weighting, RMS, radial peak, rounding and percentiles is correct as written.
- A disconnect, device swap or cancel saves nothing.
- The app runs unelevated.

---

## 3. Comparison with the closest tools

| Tool | What it is | Your real Fortnite play? | Logs controller input? | Analyses the screen? | Suggests controller settings? | A/B of settings? | Price / licence |
|---|---|---|---|---|---|---|---|
| **This app (planned)** | Passive coach | **Yes** | **Yes**, raw at 1000 Hz | Planned (crosshair crop) | Planned, from your own data | Planned | Free, yours |
| Aimlabs | Aim trainer, own engine | No | Supports "Mouse & Controller" (C-12) | Own engine only | Sensitivity Finder (Pro), not deadzones or curves | No | Core free; over/underflick "Raw Aim Analysis" is **Pro, paid** (C-12, C-13) |
| KovaaK's | Aim trainer, own engine | No | Not shown on the pages read | Own engine only | cm/360 converter for 33 games, mouse (C-14) | No | Paid |
| 3D Aim Trainer | Aim trainer, own engine | No | Not stated | Accuracy, reaction time, under/overshoot (C-15) | No | No | Free |
| Aiming.Pro | Browser trainer | No | Not stated | Published metric definitions (C-16) | No | No | Free + paid tier |
| Sticks Aim Trainer | Controller-only trainer | No | Yes, in its own game | Own engine | 130+ controller settings to practise with (C-17) | No | $9.99 |
| ControllerMeta | Controller diagnostics + curve editor | No | Yes | No | Curve editing, no aim analysis (C-18) | No | $1.50 |
| Gamepadla / Polling | Report rate and latency tester | No | Yes | No | No; a big latency database (C-21–C-23) | No | Free, MIT |
| ProPulse (and other Fortnite AI coaches) | Uploaded-clip review | Clips, after the fact | No | Video "vision AI" (C-19) | General drills and maps | No | Commercial |
| NVIDIA FPSci | Research FPS testbed | No | Its own game | Frame-wise logging in its game (C-20) | No | Experiment designs | CC BY-NC-SA 4.0 (non-commercial) |
| aim_trainer_analysis (GitHub) | Video analysis of KovaaK's clips | No (KovaaK's only) | No (mouse, pixels) | YOLOv8 + OCR; time on target, flick speed (C-40) | No | No | AGPL-3.0 |
| Fortnite Creative aim maps (e.g. Reflex Range 6166-4634-5316) | In-game drills | Yes | No | In-map score only (unverified) | No | No | Free |

What only this app would do: tie your **raw stick input** to **what happened on screen** during **real Fortnite drills**, and test **setting changes** on you. The trainers measure aim in their own engines, mostly mouse-first. The testers measure the pad, not the aim.

---

## 4. Borrow list

The licence matters only when copying code. Ideas, metrics and formulas from papers or closed products are borrowed as ideas, with credit. Nothing GPL/AGPL or unlicensed is to be copied.

| # | What | Source | Licence | Value | Effort |
|---|---|---|---|---|---|
| B1 | **Settle rule:** "on target" = inside the target and under 5% of peak speed for at least 150 ms; movement start and end by the same 5%/150 ms rule | Fradet, Lee & Dounskaia 2008 (C-05) | Paper (idea) | A citable, ready-made "time to settle" metric for flicks | S |
| B2 | **Submovement parsing:** primary movement = the first bell-shaped speed peak; type 1 (speed reversal) = overshoot correction, type 2 (re-acceleration) ≈ undershoot | Meyer et al. 1988 via Fradet 2008 (C-04) | Paper (idea) | Exact definitions for "corrections per flick". Run on the crosshair's angular speed from the screen, not on stick position | M |
| B3 | **Effective throughput** (We = 4.133 × SDx, IDe, TP = IDe/MT) as an *approximate* overall flick score, compared with controller norms (thumbstick about 1.5–2.4 bps vs mouse 3.8–4.7) | ISO 9241-9, Ramcharitar & Teather 2017 (C-02, C-03), Natapov et al. 2009 (C-01) | Paper (idea) | One number that combines speed and accuracy; label it "approximate", because aim-map flicks don't come in fixed distance/size blocks | S |
| B4 | **Path efficiency, reaction time, over/undershoot on misses** definitions | Aiming.Pro metrics help (C-16) | Closed site: ideas only | Clear, user-facing metric names and definitions | S |
| B5 | **Warm-up discard + ABBA-BAAB randomized blocks + randomization test + "can't tell" answer** | Listman 2021 (C-29, C-30), Rogers 2024 (C-31), Weaver & Lloyd (C-33), McGraw-Hill textbook summary (C-32) | Papers (method) | Makes the A/B feature honest | M |
| B6 | **"A guide, not an exact measurement" wording** + compare with Gamepadla's published Xbox numbers (USB 6.5/8.3 ms, dongle 7.21/8.88, Bluetooth 12.23/12.98 button/stick) | Gamepadla / Polling (C-21–C-23) | MIT (no code needed) | Puts your report rate in context | S |
| B7 | **DXcam** as the capture library (DXGI Desktop Duplication, region capture, cp313 wheels) | ra1nty/DXcam 0.3.0 (C-34, C-35) | MIT, a dependency, not copied | The likeliest way to get 165 Hz crops from Python. Needs your OK to install `dxcam` and its dependencies (`numpy`, `comtypes`) | M |
| B8 | **windows-capture** as the fallback (Windows Graphics Capture, with an optional DXGI pipeline) | NiiightmareXD/windows-capture 2.0.1 (C-36) | MIT, a dependency | Plan B if Desktop Duplication fails in exclusive Fullscreen | M |
| B9 | **Long-term trend chart + per-drill progress sorted by play count** | Aimlabs trends/heatmaps (C-12, idea); nahuef/statsViewer (MIT) | Idea / MIT | Home-page "am I improving?" view; uPlot already does the charts | S |
| B10 | **Scaled radial deadzone formula**, to show "what the game would see at deadzone N%" on the Deadzone page | Josh Sutphin 2013 (C-07); Microsoft's XInput sample (C-06) | Article (idea) | Lets you see what a deadzone setting removes; label it as a model, since Fortnite's real shape is unknown (F4) | S |
| B11 | **Time on target, flick time, fixed-centre crosshair** assumption | aim_trainer_analysis (C-40) | **AGPL-3.0: ideas only, no code** | Confirms the crop-around-centre approach | — |

**Not to use:**
- chrizonix/XInputTest (GPL-3.0, C-39), DS4Windows (GPLv3, C-24) and input-overlay (GPL-2.0, C-28): copying their code would change your project's licence.
- Gamepad Viewer and AimExplorer have no licence.
- FPSci is non-commercial (C-20).
- XInput-Python (zlib, last release 2019): we already read XInput directly. Its page lists the default deadzone values; whether it applies them by default is unverified (C-38).
- D3DShot (archived 2022, C-37) and BetterCam (stalled since 2024).

---

## 5. Is it still worth building?

**Yes, as a personal tool, with two gates.**

- **For:** nothing found does this combination (§3). Milestone 1's base is mostly sound: correct XInput reading, accurate 1000 Hz pacing at 2–3% CPU, correct maths, and the passive rules respected. The fixes in §6 are small and well understood.
- **Against:**
  - The parts that would make it a *coach* are the hardest and least proven: 165 Hz capture of an exclusive-fullscreen game, target detection with a 3rd-person camera on varied maps, and turning metrics into setting advice.
  - The research (Fitts, submovements, the Aim Lab and KovaaK's studies) is mostly mouse or 2D pointing. None of it says how deadzone or curve changes move thumbstick aim. So "suggest a setting" can only mean "run an A/B on you", and an honest A/B needs about 8+ runs per comparison (F6).
  - Aim assist changes between patches (C-11), which caps how long any result holds.
- **Gate 1, after the capture spike (Batch 7):** if you can't get at least about 120 new frames per second of a 480 px crop with timestamps in your chosen display mode, change plan: lower the fps, switch to borderless, or drop screen analysis.
- **Gate 2, after a target-detection prototype on your map (start of M3):** if targets can't be found reliably, stop at a **controller lab**. That means the deadzone and report-rate tests, stick-behaviour metrics from input alone (speed, reversals, smoothness, time near centre), and A/B tests that use the **map's own score**, typed in by you, as the outcome. That's still more than any tool in §3 offers for a controller, at a fraction of the work.

---

## 6. Fix plan, in small batches

Rules for each batch (from your Phase 5 brief):
- Write a failing test first for every bug.
- Re-run the full suite and a real 2-minute session after each batch. With Milestone 1, a "real session" means `aim serve` with your Xbox pad on: 2 minutes of the live view, one deadzone test and one rate test. I need you to turn the pad on for that part.
- Update README, `THIRD_PARTY.md` and `config.toml` as I go.
- No new package without your yes.

| Batch | Contents | How it's tested |
|---|---|---|
| **0, you (no code)** | Open Epic's Terms of Service and the Fortnite EULA in a browser and read the definition of "Cheats" and the cheat-detection clause (Epic's pages blocked automated reading). Screenshot your controller settings (Advanced Options) so the exact names and ranges are known. Pick the aim map and send its screenshot and code. Say yes or no to `git init`. | Nothing to run. |
| **1, reliability core** | F1, F2, F7, F10, F23, F24 | Tests: shared-connection stress (writer + 4 readers, 0 errors); reader survives a DB error and reports `error`; kill the parent, the child exits within 2 s; fake-XInput logger loop (reconnect, slot change, stats reset); child exception reaches the log. |
| **2, database + config** | F8, F18, F26, F28 | Tests: failing migration rolls back and a re-run works; newer DB refused with a message; corrupt file gives a message; bad types and unknown keys give a `ConfigError`; host other than 127.0.0.1 refused. |
| **3, deadzone test v2** | F3, F4 (wording), F21, F27 (column name) | Tests: spike, touch, thumb rest, button held, one stick all zero, flick-and-release spread. Real check: run it 3 times with the pad untouched; the results should agree within 1%. |
| **4, logger timing + device choice** | F11, F12 (wording + atomic upsert), F13, F17, F25, F29 | Tests: p99 gap and packet-jump counting on fake data; slot list with a fake virtual pad (045E:028E); live rate hidden at rest. Real check: your pad's packet step at rest and in motion. |
| **5, dashboard + server** | F9, F14, F19, F20, F22, F27 (rest) | Handler tests over `http.client` against a test server (Host, `X-Aim`, bad bodies, traversal, headers); port-owned-by-someone-else test. In the browser: start a test, toggle the theme, the result still shows. |
| **6, docs truth pass** | F31, README timing text, `THIRD_PARTY.md` (uPlot today), F32 if you said yes | Read-through against the code; `config.toml` comments match the validator. |
| **7, capture spike (before M2)** | Needs your OK to install **`dxcam`** (PyPI, MIT, by ra1nty; pulls in `numpy` and `comtypes`). A throwaway script, not app code: capture a 480×480 centre crop for 60 s in a Creative map, exclusive Fullscreen vs borderless. | Report: new frames/s, `AccumulatedFrames` > 1 count, the gap between frame timestamps and `perf_counter_ns`, CPU %, any game or anti-cheat complaint. That decides Gate 1. |

**Design changes written into the plan for M3–M6 (no code now):** B1–B5 metric definitions; F6 A/B design; F15 nothing live during sessions; F16 game version per session; throughput marked approximate and compared with controller norms only; suggestions come only from your own A/B results, at most 3, one at a time, never a maxed slider, aim assist left at 100%.

---

## 7. Sources

Confidence: **High** = one Tier 1 source, or two independent Tier 2 · **Medium** = one Tier 2, or agreeing Tier 3 · **Low** = anything else. "Checked" = the auditor re-read the page and confirmed the quote.

| ID | Claim (short) | Conf. | Quote | Source | Checked |
|---|---|---|---|---|---|
| C-01 | Analog stick ≈ 39% of the mouse's throughput (ISO 9241-9, cursor pointing) | High | "We measured throughput at 3.78 bps for the mouse, 2.59 bps for the Wiimote, and 1.48 bps for the Classic Controller." | [Natapov, Castellucci & MacKenzie, GI 2009](https://www.yorku.ca/mack/gi2009.html) | Confirmed |
| C-02 | Thumbstick 2.39 bps vs mouse 4.73 | Medium | "The mouse had the best throughput at 4.73 bps, followed by the touchpad at 2.98 bps, then the gyrosensor at 2.85 bps, and finally the thumbstick at 2.39 bps." | [Ramcharitar & Teather, CHI 2017 EA (PDF)](https://www.csit.carleton.ca/~rteather/pdfs/CHI2017_fitts_game_controllers.pdf) | Read locally with pdftotext; the auditor couldn't open the PDF |
| C-03 | We = 4.133 × SDx | Medium | "It is multiplied by 4.133, which corresponds to a z-score of ±2.066" | same PDF | Read locally only |
| C-04 | Submovement types 1 and 2 | Medium | "the initial smooth, bell-shaped portion of the velocity profile was defined as a primary submovement." | [Fradet, Lee & Dounskaia 2008](https://pmc.ncbi.nlm.nih.gov/articles/PMC2600723/) | Confirmed |
| C-05 | 5% of peak / 150 ms settle rule | Medium | "with cursor velocity being lower than 5% of its peak for at least 150 ms" | same | Confirmed (discrete movements) |
| C-06 | The game must apply the deadzone; defaults 7849/8689 of 32767, trigger 30 of 255 | High | "In order for users to have a consistent gameplay experience, your game must implement dead zone correctly." | [Microsoft: Getting started with XInput](https://learn.microsoft.com/en-us/windows/win32/xinput/getting-started-with-xinput) | Confirmed |
| C-07 | Scaled radial deadzone; typical 0.1–0.2 | Low (T3) | "We just need to rescale the clipped input vector into the non-dead zone space." | [Josh Sutphin 2013 (reprint)](https://www.gamedeveloper.com/disciplines/doing-thumbstick-dead-zones-right) | Confirmed |
| C-08 | Frame timestamps use QPC; AccumulatedFrames > 1 = merged frames | High | "The operating system calls the QueryPerformanceCounter function to obtain the value." | [Microsoft: DXGI_OUTDUPL_FRAME_INFO](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_2/ns-dxgi1_2-dxgi_outdupl_frame_info) | Confirmed |
| C-09 | Packet number changes only on a state change; no step size promised | High | "The dwPacketNumber member is incremented only if the status of the controller has changed since the controller was last polled." | [Microsoft: XINPUT_STATE](https://learn.microsoft.com/en-us/windows/win32/api/xinput/ns-xinput-xinput_state) | Confirmed |
| C-10 | Epic ToS bans cheat software and hardware, even having it connected | Low | "Have cheat software, tools, or hardware present on or connected to your device..." | [ConductAtlas excerpt](https://conductatlas.com/platform/epic-games/epic-games-terms-of-service/provision/CA-P-023160/prohibition-on-cheats-hacks-and-unauthorized-mods/) (ToS version of Sept 2026, not checked against Nov 2026; [Epic's page](https://www.epicgames.com/site/en-US/tos) returned 403) | Partly: excerpt is out of date; no definition of "Cheats" found |
| C-11 | PC controller aim assist raised on 23 Nov 2026 | Medium | "PC controller aim assist gets a small bump up to be in line with consoles" (quoting @FortniteStatus) | [esportnow.gg](https://esportnow.gg/games/news/fortnite-buffs-aim-assist-in-nov-23-mini-update), [gameriv](https://gameriv.com/fortnite-aim-assist-update-buffs-pc-controllers-and-changes-close-range-tracking/) | Confirmed |
| C-12 | Aimlabs tracks over/underflicks; supports controller; core free | High | "track every underflick/overflick, shaky tracking moment, your reaction time, and more." | [Aimlabs on Steam](https://store.steampowered.com/app/714010/Aimlabs/) | Confirmed; those metrics are Pro |
| C-13 | "Raw Aim Analysis" is Aimlabs Pro | Medium | "Raw Aim Analysis includes advanced metrics like Overflicks & Underflicks, Smoothness, Shot Timing, and more." | [Corsair](https://www.corsair.com/it/en/explorer/gamer/mice/what-is-aimlabs-pro/) | Confirmed |
| C-14 | KovaaK's cm/360 converter, benchmarks | High | "Track aim training progress with rank progression and score comparisons across benchmarks." | [kovaaks.com/llms.txt](https://www.kovaaks.com/llms.txt) | Confirmed |
| C-15 | 3D Aim Trainer stats | High | "Track stats like accuracy, reaction time, undershoot, overshoot and many more." | [Steam](https://store.steampowered.com/app/1600530) | Confirmed |
| C-16 | Aiming.Pro metric definitions (in-game world space; higher ratio = less efficient) | High | "Path efficiency: (Mouse path distance) / (Direct distance from shot start point to end point)." | [Aiming.Pro metrics help](https://aiming.pro/aiming-metrics-help) | Confirmed |
| C-17 | Sticks Aim Trainer | High | "Over 130 controller-specific settings with input curve precision at every 1% of analog movement" | [Steam](https://store.steampowered.com/app/3362100) | Confirmed |
| C-18 | ControllerMeta | High | "The curve tool allows you to custom add and edit multi-point curves and Bezier curves" | [Steam](https://store.steampowered.com/app/4474670) | Confirmed |
| C-19 | ProPulse reviews uploaded clips | Low (T3) | "Upload clips for instant feedback on building, aim, and game sense." | [Product Hunt](https://www.producthunt.com/p/propulse-2) | Confirmed |
| C-20 | FPSci: frame-wise logging; licence is non-commercial | High | "This software is shared under Attribution-NonCommercial-ShareAlike 4.0 International (CC BY-NC-SA 4.0)." | [NVIDIA Research](https://research.nvidia.com/publication/2022-08_firstpersonscience-open-source-tool-studying-fps-esports-aiming), NVlabs/FPSci LICENSE.txt | Partly: not permissive open source |
| C-21 | Polling (Gamepadla) is MIT and times stick changes | High | "Polling measures the latency between successive changes in the position of the analog stick on the gamepad." | [cakama3a/Polling](https://github.com/cakama3a/Polling) | Confirmed |
| C-22 | Polling's own caveat | High | "The results obtained from Polling should be used as a guide, not as an exact measurement of input latency." | same | Confirmed |
| C-23 | Xbox Series pad latency in ms: button/stick, USB 6.5/8.3, dongle 7.21/8.88, Bluetooth 12.23/12.98 | Medium | (table values) "Latency in ms" | [gamepadla.com](https://gamepadla.com/) | Confirmed via the fetched table |
| C-24 | DS4Windows: GPLv3, archived, emulates an Xbox 360 pad | High | "By emulating an Xbox 360 controller, many more games are accessible." | [schmaldeo/DS4Windows](https://github.com/schmaldeo/DS4Windows) | Confirmed |
| C-25 | ViGEmBus retired (BSD-3) | High | "THIS PROJECT HAS BEEN RETIRED" | [ViGEm/ViGEmBus](https://github.com/ViGEm/ViGEmBus) | Confirmed |
| C-26 | Steam Input shows up as an Xbox pad | High | "When Steam is sending gamepad input it will appear in your game as regular Xbox controller input, rather than the normal device." | [Steamworks docs](https://partner.steamgames.com/doc/features/steam_controller/getting_started_for_devs) | Confirmed (doesn't cover non-Steam games) |
| C-27 | Gamepad Viewer is display-only, last update 2017 | High | "This is a web-based tool used for representing gamepad input visually." | [gamepadviewer.com](https://gamepadviewer.com/) | Confirmed |
| C-28 | input-overlay is GPL-2.0 | High | "Show keyboard, gamepad and mouse input on stream" | [univrsal/input-overlay](https://github.com/univrsal/input-overlay) | Confirmed |
| C-29 | Fast warm-up each day (Aim Lab, mouse, N=7,174) | High | "There was a rapid improvement in hits per second over the first few runs on each successive day." | [Listman et al. 2021](https://www.frontiersin.org/articles/10.3389/fnhum.2021.777779/full) | Confirmed |
| C-30 | About 65% (± 52%) of learning retained day to day; ICC 0.88–0.94 for hits/s at 3 runs | High | "Specifically, we observed that players retained ∼65% (on average) of their learning from day 1 to day 2." | same (published version) | Confirmed |
| C-31 | Practice effect within a session (KovaaK's, mouse, n=10) | High | "all performance outcome variables showed the highest scores in the final round of the final experimental trial." | [Rogers et al. 2024](https://www.frontiersin.org/journals/sports-and-active-living/articles/10.3389/fspor.2024.1309991/full) | Confirmed |
| C-32 | Block randomization beats ABBA when practice isn't linear | Medium | "Block randomization is preferred over ABBA counterbalancing when practice effects are not linear, or when participants' performance can be affected by anticipation effects." | [McGraw-Hill textbook companion, ch. 8](https://highered.mheducation.com/sites/0072494468/student_view0/chapter8/learning_objectives.html) | Confirmed (student summary page) |
| C-33 | Randomization tests need real randomization | High | "As their name implies, randomization tests require that randomization be incorporated into the experimental design." | [Weaver & Lloyd](https://pmc.ncbi.nlm.nih.gov/articles/PMC6768928) | Confirmed |
| C-34 | DXcam 0.3.0, MIT, cp313; claims exclusive-fullscreen capture | High for the facts; the capture claim is the maker's own | "Stable capture for full-screen exclusive Direct3D apps" | [ra1nty/DXcam](https://github.com/ra1nty/DXcam), [PyPI JSON](https://pypi.org/pypi/dxcam/json) | Confirmed; counter-reports (T4) for 24H2 |
| C-35 | DXcam open issues: HDR too bright, comtypes error | High | "#77: Capturing on HDR display has very bright output" | [DXcam issues](https://github.com/ra1nty/DXcam/issues) | Confirmed |
| C-36 | windows-capture 2.0.1, MIT, adds DXGI | High | "New support for the DXGI Desktop Duplication API" | [NiiightmareXD/windows-capture](https://github.com/NiiightmareXD/windows-capture) | Partly: quote corrected |
| C-37 | D3DShot archived 2022 | High | "archived by the owner on Aug 23, 2022" | [SerpentAI/D3DShot](https://github.com/SerpentAI/D3DShot) | Confirmed |
| C-38 | XInput-Python lists default deadzones (whether it applies them is unverified) | Medium | "Right thumb stick deadzone (default is 8689)" | [PyPI](https://pypi.org/pypi/XInput-Python/json) | Partly |
| C-39 | XInputTest is GPL-3.0 | High | "Xbox 360 Controller (XInput) Polling Rate Checker" | [chrizonix/XInputTest](https://github.com/chrizonix/XInputTest) | Confirmed |
| C-40 | aim_trainer_analysis: AGPL-3.0, YOLOv8 + OCR, KovaaK's only | High | "uses YOLOv8 for target segmentation and PaddleOCR" | [Ngambarde/aim_trainer_analysis](https://github.com/Ngambarde/aim_trainer_analysis) | Confirmed |
| C-41 | gamepad-tester.com → hardwaretester.com (301) | High | "301 Moved Permanently" | https://gamepad-tester.com/ | Confirmed |

**Not confirmed (kept for reference, not relied on):**
- "Tweak Zone" or "Tweak Zone Aiming" as a Fortnite controller setting (snippets only; the guides returned 403/410). "Tweak Offset": no source at all.
- Separate "Precision" and "Tracking" aim-assist sliders: one 404'd page only. A single "Aim Assist Strength" is what the readable guides list.
- Cronus restriction dates (2021 vs 2022), and Epic's "Restricted Hardware Warning" page (403). Snippets name only hardware ("Cronus hardware and any other device that offers a competitive advantage"). Nothing found, readable or not, about passive screen recording or read-only controller apps.
- That `ClientSettings.Sav` holds controller settings: a forum post, and editing it needs unofficial tools. **Don't read or edit it**, per your rules.
- Steam Input breaking with Fortnite at times; reWASD blocked by EAC in compatibility mode (vendor forum). These are reasons to test, not evidence.
- Optional stopping with p-values inflates false positives (well known, but only snippets were read this run). The rule "fix N in advance" stands either way.
- No published "smallest detectable change" for any aim-trainer score, and no data on time of day vs objective aim.

**Gaps:**
- Fortnite's exact controller setting names, ranges, defaults and deadzone shape: you'll type them in from the menu.
- An Epic or EAC statement on passive tools: read the ToS and EULA yourself (Batch 0).
- Any study of how deadzone or curve changes affect thumbstick aim.
- How `hardwaretester.com/gamepad` works: the page is rendered by JavaScript and couldn't be read.
