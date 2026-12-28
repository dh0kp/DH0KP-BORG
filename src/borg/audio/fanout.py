# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fanout of receive audio to several consumers with backpressure (#9).

One capture, several consumers (#20 CW decoder, ASR, the monitor page): each
consumer gets its own bounded queue. `publish()` never blocks and never waits
for a consumer, so a slow or hung consumer cannot stall the capture loop or the
other consumers.

- Full queue: the consumer's policy decides. "drop-oldest" (default, for live
  listening: keep the newest audio) or "drop-newest" (keep a contiguous start,
  e.g. for a decoder that must not see a hole in the middle). Every dropped
  frame is counted per consumer, and the next frame it receives carries
  `gap_before` = frames lost directly before it, so a consumer knows where its
  stream has holes.
- Health per consumer: frames delivered, dropped, queue depth, last get time.
  A consumer that has not called get() for `stale_s` is reported "stale"; one
  that is blocked inside get() waiting for audio is "waiting" (the source is
  silent, the consumer is not hung).
- Only immutable `bytes` are accepted: a capture loop that reuses a bytearray
  buffer would otherwise change frames that consumers still hold.
- Thread-safe (one lock); consumers may run in their own threads.

Frames are passed by reference and not copied or stored beyond the queue bound;
nothing is written anywhere (#20/#17 policy). RX only: no device, no PTT.
"""
from __future__ import annotations

import collections
import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

POLICIES = ("drop-oldest", "drop-newest")


@dataclass(frozen=True)
class Item:
    seq: int             # publish counter, the same for all consumers
    t: float             # capture time given by the publisher
    frame: object        # PCM16 LE bytes as published (not copied)
    gap_before: int      # frames this consumer lost directly before this one
    tag: object = None   # optional publisher tag, e.g. the squelch segment id


class _Queue:
    def __init__(self, name, maxlen, policy, now):
        self.name, self.maxlen, self.policy = name, maxlen, policy
        self.q = collections.deque()
        self.delivered = self.dropped = 0
        self.pending_gap = 0             # drops not yet reported on an item
        self.last_get = now
        self.waiting = 0
        self.cond = None


class Fanout:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic, stale_s: float = 5.0):
        if isinstance(stale_s, bool) or not isinstance(stale_s, (int, float)) \
                or not math.isfinite(stale_s) or stale_s <= 0:
            raise ValueError("stale_s must be a finite number > 0")
        self._clock, self.stale_s = clock, stale_s
        self._lock = threading.Lock()
        self._consumers: dict[str, _Queue] = {}
        self._seq = 0

    def add(self, name: str, maxlen: int = 50, policy: str = "drop-oldest") -> None:
        if not isinstance(name, str) or not name.isprintable() or not 0 < len(name) <= 32:
            raise ValueError("name must be a short printable string")
        if isinstance(maxlen, bool) or not isinstance(maxlen, int) or not 1 <= maxlen <= 10000:
            raise ValueError("maxlen must be an int 1..10000")
        if policy not in POLICIES:
            raise ValueError(f"policy must be one of {POLICIES}")
        with self._lock:
            if name in self._consumers:
                raise ValueError(f"consumer {name!r} already exists")
            c = _Queue(name, maxlen, policy, self._clock())
            c.cond = threading.Condition(self._lock)
            self._consumers[name] = c

    def remove(self, name: str) -> None:
        with self._lock:
            c = self._consumers.pop(name, None)
            if c:
                c.cond.notify_all()

    def publish(self, t: float, frame, tag=None) -> int:
        """Offer one frame to every consumer; never blocks. Returns its seq."""
        if type(frame) is not bytes:
            raise ValueError("frame must be immutable bytes (copy a reused buffer with bytes())")
        with self._lock:
            self._seq += 1
            seq = self._seq
            for c in self._consumers.values():
                if len(c.q) >= c.maxlen:
                    c.dropped += 1
                    if c.policy == "drop-newest":
                        c.pending_gap += 1
                        continue
                    old = c.q.popleft()          # drop-oldest: its loss is a gap before the next one
                    if c.q:
                        nxt = c.q[0]
                        c.q[0] = Item(nxt.seq, nxt.t, nxt.frame, nxt.gap_before + old.gap_before + 1, nxt.tag)
                    else:
                        c.pending_gap += old.gap_before + 1
                c.q.append(Item(seq, t, frame, c.pending_gap, tag))
                c.pending_gap = 0
                c.cond.notify()
            return seq

    def get(self, name: str, timeout: Optional[float] = None) -> Optional[Item]:
        """Next item for a consumer, or None.

        timeout: None or 0 = do not wait (unlike queue.Queue, where None waits
        forever); a positive number = wait at most that many seconds."""
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                                    or not math.isfinite(timeout) or timeout < 0):
            raise ValueError("timeout must be None or a finite number >= 0")
        with self._lock:
            c = self._consumers.get(name)
            if c is None:
                raise KeyError(name)
            c.last_get = self._clock()
            if not c.q and timeout:
                c.waiting += 1
                try:
                    c.cond.wait(timeout)
                finally:
                    c.waiting -= 1
                    c.last_get = self._clock()
                if self._consumers.get(name) is not c:
                    return None
            if not c.q:
                return None
            c.delivered += 1
            return c.q.popleft()

    def health(self) -> dict:
        now = self._clock()
        with self._lock:
            return {c.name: {"delivered": c.delivered, "dropped": c.dropped, "queued": len(c.q),
                             "maxlen": c.maxlen, "policy": c.policy,
                             "state": "waiting" if c.waiting else
                             "stale" if now - c.last_get > self.stale_s else "ok"}
                    for c in self._consumers.values()}
