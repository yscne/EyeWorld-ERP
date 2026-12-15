"""One save, once.

On weak Wi-Fi the answer to a save can get lost after the save itself went
through, and the person presses Save again. of_mobile.js marks each save with
the page it came from and a fingerprint of what was typed (?_once=...). When
the same mark comes back within the hour, the first answer is given again and
nothing is saved twice. Kept in memory: the app runs as one process.
"""
from __future__ import annotations

import asyncio
import time

KEEP_SECONDS = 3600
MAX_KEPT = 5000


class Once:
    def __init__(self) -> None:
        self._done: dict[tuple, tuple[float, str]] = {}   # key -> (when, where it went)
        self._busy: dict[tuple, asyncio.Event] = {}

    async def claim(self, key: tuple) -> str | None:
        """Where the first save went, or None when this one should go ahead.
        Waits while the first one is still being saved."""
        while key in self._busy:
            await self._busy[key].wait()
        hit = self._done.get(key)
        if hit and time.monotonic() - hit[0] < KEEP_SECONDS:
            return hit[1]
        self._busy[key] = asyncio.Event()
        return None

    def finish(self, key: tuple, location: str | None) -> None:
        """location: where a successful save sends the browser; None when it
        was refused, so it can be corrected and sent again."""
        if location:
            now = time.monotonic()
            if len(self._done) >= MAX_KEPT:
                self._done = {k: v for k, v in self._done.items() if now - v[0] < KEEP_SECONDS}
                while len(self._done) >= MAX_KEPT:
                    self._done.pop(next(iter(self._done)))
            self._done[key] = (now, location)
        waiting = self._busy.pop(key, None)
        if waiting:
            waiting.set()


saves = Once()
