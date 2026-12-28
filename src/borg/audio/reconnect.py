# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture source that reopens itself after a failure (#9).

`Reconnecting(open_source)` wraps any source with `read() -> bytes` (and
optionally `close()` and `overruns`). When `read()` or the open fails with an
OSError (ENODEV when the USB card is pulled, EIO, a card id that is not there
yet), it closes the old source and calls `open_source()` again after a delay
that doubles from `min_delay_s` to `max_delay_s`. `open_source` should resolve
the device again (e.g. `cards.capture_path(card_id)`), because the card index
can change when the card comes back.

`read()` blocks until it has a frame. `stop()` ends it: `read()` then raises
`Stopped`. Errors that are not OSError (bugs) are not retried.

RX only: this never opens a playback device and has no TX path. Health:
state (open/reconnecting/stopped), reconnects, failed attempts, last error,
seconds in the current outage.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Callable


class Stopped(Exception):
    """read() after stop()."""


class Reconnecting:
    def __init__(self, open_source: Callable[[], object], *, min_delay_s: float = 0.5,
                 max_delay_s: float = 10.0, clock: Callable[[], float] = time.monotonic,
                 log: Callable[[str], None] | None = None):
        for name, v in (("min_delay_s", min_delay_s), ("max_delay_s", max_delay_s)):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
                raise ValueError(f"{name} must be a finite number > 0")
        if min_delay_s > max_delay_s:
            raise ValueError("min_delay_s must not exceed max_delay_s")
        self._open, self.min_delay_s, self.max_delay_s = open_source, min_delay_s, max_delay_s
        self._clock, self._log = clock, log
        self._stop = threading.Event()
        self._src = None
        self.state = "closed"
        self.reconnects = 0          # successful reopens after a failure
        self.failed_attempts = 0
        self.last_error = None
        self._down_since = None
        self._overruns_done = 0      # overruns of sources already closed

    @property
    def overruns(self) -> int:
        return self._overruns_done + (getattr(self._src, "overruns", 0) if self._src else 0)

    def _close(self):
        if self._src is not None:
            self._overruns_done += getattr(self._src, "overruns", 0)
            try:
                close = getattr(self._src, "close", None)
                if close:
                    close()
            except OSError:
                pass
            self._src = None

    def _fail(self, e: OSError):
        self.last_error = f"{type(e).__name__}: {e}"
        if self._down_since is None:
            self._down_since = self._clock()
        self.state = "reconnecting"
        if self._log:
            self._log(f"capture lost: {self.last_error}")

    def _ensure_open(self):
        delay, first = self.min_delay_s, True
        while self._src is None:
            if self._stop.is_set():
                raise Stopped()
            if not first or self._down_since is not None:
                if self._stop.wait(delay):
                    raise Stopped()
                delay = min(delay * 2, self.max_delay_s)
            first = False
            try:
                self._src = self._open()
            except OSError as e:
                self.failed_attempts += 1
                self._fail(e)
                continue
            if self._down_since is not None:
                self.reconnects += 1
                if self._log:
                    self._log(f"capture back after {self._clock() - self._down_since:.1f} s")
                self._down_since = None
            self.state = "open"

    def read(self) -> bytes:
        while True:
            self._ensure_open()
            try:
                return self._src.read()
            except OSError as e:
                self._close()
                self._fail(e)

    def stop(self):
        self._stop.set()
        self._close()
        self.state = "stopped"

    def close(self):
        self.stop()

    def health(self) -> dict:
        down = None if self._down_since is None else round(self._clock() - self._down_since, 1)
        return {"state": self.state, "reconnects": self.reconnects,
                "failed_attempts": self.failed_attempts, "last_error": self.last_error,
                "seconds_down": down}
