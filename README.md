# Fortnite Aim Coach

A passive coach for controller aim in Fortnite Creative aim maps. It records your controller and a small crop of the screen while you play, finds the target in every frame, scores your aim, and tracks it over time against your settings. The last milestone adds suggestions and A/B tests.

**Status:** milestone 5 of 6.

## What it does now

- Reads the controller 1000 times a second and shows the sticks live.
- Measures your pad's real report rate.
- **Deadzone test:** measures how far your sticks drift at rest and after flicks, and suggests a starting deadzone.
- Records 2-minute sessions with the controller and the screen on one clock, accurate to the microsecond.
- Finds the target in every recorded frame (about 93% of frames on the owner's aim map), and shows random frames for you to check by eye.
- Scores each session: time on target, how far off you typically are, how quickly you re-find a lost target, overshoots, corrections, an approximate throughput, and how you use the right stick.
- Keeps your controller settings as versioned profiles, links every session to the exact version it used, and shows your score over time on the Home page.

## What it never does

It only reads. It never sends or remaps inputs, never touches Fortnite's process, memory or files, and shows nothing during play. The dashboard runs on `127.0.0.1` only, and nothing is uploaded.

**Built with:** Python, XInput through ctypes, DXGI Desktop Duplication (dxcam), SQLite, uPlot

## Quick start (Windows, Python 3.11+)

```powershell
.\aim serve
```

This opens the dashboard at http://127.0.0.1:8788. Recording sessions also needs three packages in a `.venv`; see [DETAILS.md](DETAILS.md#setup).

Tests: `.venv\Scripts\python -X utf8 -m unittest discover -s tests -v`

## Roadmap

1. ✅ Controller logger and deadzone test
2. ✅ Screen capture and timestamp sync
3. ✅ Target calibration and detection
4. ✅ Metrics and scoring
5. ✅ Full dashboard
6. Suggestions and A/B testing

## More

- [DETAILS.md](DETAILS.md): setup, how each test works, settings and folder layout
- [REVIEW.md](REVIEW.md): a full code audit and the fix plan
- [THIRD_PARTY.md](THIRD_PARTY.md): code and ideas from elsewhere, with licences
