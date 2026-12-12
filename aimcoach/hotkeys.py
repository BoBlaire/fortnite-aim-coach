"""Global Start/Stop keys (F9 / F10 by default) that work while the game is in front.

Read-only: it asks Windows whether a key is down (GetAsyncKeyState), the same way any
program can. It doesn't register, block or send keys, so the game still gets every
keypress and nothing is injected anywhere.
"""

from __future__ import annotations

import ctypes
import logging
import threading

log = logging.getLogger("hotkeys")

VK = {f"F{i}": 0x6F + i for i in range(1, 25)}      # F1 = 0x70 ... F24 = 0x87


def _read_key(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


class HotkeyWatcher:
    """Calls on_press[name]() once each time that key goes down."""

    def __init__(self, on_press: dict, read=_read_key, period_s: float = 0.02):
        for name in on_press:
            if name not in VK:
                raise ValueError(f"unknown key {name!r}")
        self.on_press, self.read, self.period_s = on_press, read, period_s
        self._down = {name: False for name in on_press}
        self._stop = threading.Event()
        self._thread = None

    def poll(self) -> None:
        for name, fn in self.on_press.items():
            down = self.read(VK[name])
            if down and not self._down[name]:
                try:
                    fn()
                except Exception:  # noqa: BLE001 - a hotkey must never kill the watcher
                    log.exception("hotkey %s failed", name)
            self._down[name] = down

    def start(self) -> None:
        def loop():
            while not self._stop.wait(self.period_s):
                self.poll()
        self._thread = threading.Thread(target=loop, name="hotkeys", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
