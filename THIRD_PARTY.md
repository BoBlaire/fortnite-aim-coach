# Third-party code, ideas and sources

The project's own code has no licence file yet. This page lists everything that
came from somewhere else, so credit and licences stay clear.

## Code copied into the project

| What | Where | Licence | Notes |
|---|---|---|---|
| [uPlot](https://github.com/leeoniya/uPlot) 1.6.32 by Leon Sorokin | `aimcoach/web/vendor/uPlot.iife.min.js`, `uPlot.min.css` | MIT | Unchanged. The licence notice is kept in `aimcoach/web/vendor/uPlot-LICENSE.txt`. Draws the dashboard's charts. |

No other code was copied. Nothing comes from GPL or AGPL projects, closed-source
software, or decompiled or leaked code.

## From the owner's own projects

| What | From | Notes |
|---|---|---|
| The dashboard's base look (colours, panels, buttons, callouts) in `app.css`, and the helper, chart and router patterns in `app.js` | The owner's Roblox CCU tracker | Same owner, so both tools match. Not third-party. |

## Ideas, facts and numbers (no code copied)

| Used for | Source | Licence of the source | How it's used |
|---|---|---|---|
| Raw stick values with no deadzone; the game must apply its own deadzone; the trigger threshold of 30 (of 255) | [Microsoft: Getting started with XInput](https://learn.microsoft.com/en-us/windows/win32/xinput/getting-started-with-xinput) | Documentation | The deadzone test reads raw values. A trigger past 30 marks a test "moved". The result is labelled a starting point because Fortnite's own processing comes on top. |
| `dwPacketNumber` changes only when the state changes, with no promised step size | [Microsoft: XINPUT_STATE](https://learn.microsoft.com/en-us/windows/win32/api/xinput/ns-xinput-xinput_state) | Documentation | New reports are spotted by a changed packet number. Jumps of more than 1 count as "possibly skipped", labelled as needing a check against the real pad. |
| Reading vendor and product ids with `XInputGetCapabilitiesEx` (ordinal 108 of xinput1_4) and the layout of `XINPUT_CAPABILITIES_EX` | [SDL](https://github.com/libsdl-org/SDL), which reads them the same way | zlib | The idea and the structure layout only. The ctypes binding in `controller/xinput.py` was written for this project. The call is read-only. |
| Virtual pads present themselves as an Xbox 360 controller (045E:028E) | [Steamworks: Steam Input](https://partner.steamgames.com/doc/features/steam_controller/getting_started_for_devs); [DS4Windows](https://github.com/schmaldeo/DS4Windows); [ViGEmBus](https://github.com/ViGEm/ViGEmBus) | Documentation; GPL-3.0; BSD-3-Clause | The fact only, for the "may be virtual" flag and auto-mode's preference for a real pad. Only these projects' README pages were read; no code was copied. |
| A 150 ms settle window after a movement | [Fradet, Lee & Dounskaia 2008](https://pmc.ncbi.nlm.nih.gov/articles/PMC2600723/) (a mouse-cursor study) | Paper | The deadzone test reads where a stick stopped 150 ms after a flick came back. The paper's full rule (under 5% of peak speed for 150 ms) isn't used yet. |

The research behind these, with quotes and how sure each source is, is in
`REVIEW.md` §7 (sources C-01 to C-41).

## Packages

Sessions (Milestone 2), target detection (Milestone 3: numpy only) and the
capture test (`tools/capture_spike.py`) use these packages, installed in the project's own `.venv`, each one approved by
the owner (2026-12-12). Everything else in the app is Python's standard library,
and the app still runs without them (sessions and analysis are then switched off):

| Package | Version | Licence | Publisher | Used for |
|---|---|---|---|---|
| [dxcam](https://pypi.org/project/dxcam/) | 0.3.0 | MIT | ra1nty ([source](https://github.com/ra1nty/DXcam)) | Reading the screen with DXGI Desktop Duplication |
| [numpy](https://pypi.org/project/numpy/) | 2.5.5 | BSD-3-Clause (bundled parts: 0BSD, MIT, Zlib, CC0-1.0) | NumPy developers | Needed by dxcam: frames are numpy arrays |
| [comtypes](https://pypi.org/project/comtypes/) | 1.5.0 | MIT | Thomas Heller / enthought | Needed by dxcam: talks to DirectX through COM |

None of their code is copied into the project. `aimcoach/capture/worker.py`
(and `tools/capture_spike.py`) read `DXGI_OUTDUPL_FRAME_INFO` by putting a small
subclass in place of dxcam's own structure, inside the recorder process only.
That tells a new image from a pointer-only update and gives the time Windows
showed each frame. The recorder also turns off dxcam's multi-threaded colour
conversion (`set_parallel_pixels_threshold`, a public dxcam setting). dxcam
itself isn't changed on disk.

Each package added later is listed here with its licence, after the owner has
approved it.
