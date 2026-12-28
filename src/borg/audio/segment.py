# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Energy squelch and segmentation of receive audio (#9, P0 for #20/#30).

Splits a stream of mono PCM16 little-endian frames (`bytes`, as delivered by
`alsa_capture.Capture.read`, `Packet.payload` and `sim.pcm16`) into transmissions ("segments") with a
start and end time. RX only: nothing here can key a transmitter.

- Open when a frame's RMS reaches `open_dbfs`; close when it stays below
  `close_dbfs` (< open_dbfs: hysteresis) for `hang_s`. The hang time is not part
  of the segment's end time.
- Segments shorter than `min_s` are dropped as noise bursts; a segment that
  reaches `max_s` is cut and a new one starts at once (the cut is marked). The
  continuation after a cut is never dropped for being short, so a cut segment
  always has its continuation. If the transmission ended on the cutting frame,
  that continuation is empty: duration 0 and peak FLOOR_DBFS; it carries
  `continued=True` so a consumer (e.g. ASR) can recognise and skip it. A segment's length is at most max_s plus hang_s
  plus one frame: a gap that is bridged (<= hang_s) can push it past max_s
  before the cut.
- Frames are passed on to an optional `sink(segment_id, t, frame)` while the
  squelch is open, and are never stored here. Whether anything is recorded is
  decided by the consumer under the #20/#17 policy (default: no recording).
  A dropped short segment may already have reached the sink; the sink sees
  `on_drop(segment_id)` so it can discard it. If the sink raises, the error
  propagates and the hang/cut check for that frame does not run; the frame is
  counted. The caller should treat a sink error as end of stream.
- Time is the caller's clock (seconds, e.g. capture timestamps); a frame whose
  time goes backwards closes an open segment and is otherwise ignored, and a
  frame with the same start time as the previous one is ignored as a duplicate.
- A forward gap (missing frames: capture dropout, reconnect, lost packets)
  longer than `hang_s` closes an open segment at its old end ("gap") before the
  new frame is looked at, so two transmissions are never merged across a gap.
- After a cut at `max_s` the next segment starts at the end of the cutting
  frame, with no peak yet: its peak comes from its own frames only.

This is an energy squelch, not a voice detector: a carrier with noise opens it
as well. Thresholds are placeholders until measured on the real RX chain.
"""
from __future__ import annotations

import math
import sys
from array import array
from dataclasses import dataclass
from typing import Callable, Optional

FLOOR_DBFS = -120.0


def _finite(v) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:          # int too large for a float
        return False


def samples(frame) -> array:
    """Decode a PCM16 little-endian frame (bytes, bytearray or memoryview).
    Anything else, and an odd byte count, is a ValueError: decoding bytes as if
    they were samples would measure the wrong level silently."""
    if not isinstance(frame, (bytes, bytearray, memoryview)):
        raise ValueError("frame must be PCM16 little-endian bytes")
    b = bytes(frame)
    if len(b) % 2:
        raise ValueError("frame has an odd number of bytes (not PCM16)")
    a = array("h")
    a.frombytes(b)
    if sys.byteorder != "little":
        a.byteswap()
    return a


def rms_dbfs(frame) -> float:
    """RMS of a PCM16 LE frame in dBFS (full scale 32768); FLOOR_DBFS for silence."""
    frame = samples(frame)
    n = len(frame)
    if not n:
        return FLOOR_DBFS
    ms = sum(int(x) * int(x) for x in frame) / n
    return FLOOR_DBFS if ms <= 0 else max(FLOOR_DBFS, 10 * math.log10(ms / (32768.0 * 32768.0)))


@dataclass(frozen=True)
class SquelchConfig:
    open_dbfs: float = -40.0
    close_dbfs: float = -46.0
    hang_s: float = 0.5
    min_s: float = 0.2
    max_s: float = 60.0

    def __post_init__(self):
        for k in ("open_dbfs", "close_dbfs", "hang_s", "min_s", "max_s"):
            if not _finite(getattr(self, k)):
                raise ValueError(f"{k} must be a finite number")
        if not FLOOR_DBFS < self.close_dbfs < self.open_dbfs <= 0:
            raise ValueError("need -120 < close_dbfs < open_dbfs <= 0 (hysteresis)")
        if self.hang_s < 0 or self.min_s < 0 or self.max_s <= self.min_s:
            raise ValueError("need hang_s >= 0, min_s >= 0 and max_s > min_s")


@dataclass(frozen=True)
class Segment:
    id: int
    start: float          # time of the first frame at or above open_dbfs
    end: float            # end of the last frame at or above close_dbfs (hang time excluded)
    peak_dbfs: float      # highest frame RMS inside the segment
    frames: int           # frames passed on while open (incl. hang time)
    cut: bool = False     # ended by max_s, the next segment continues at once
    reason: str = "squelch"   # squelch | max | gap | clock | flush
    continued: bool = False   # continuation of a cut segment (may be empty, see module doc)

    @property
    def duration(self) -> float:
        return self.end - self.start


class Segmenter:
    def __init__(self, config: SquelchConfig | None = None, *,
                 sink: Optional[Callable[[int, float, bytes], None]] = None,
                 on_drop: Optional[Callable[[int], None]] = None):
        self.config = config or SquelchConfig()
        self.sink, self.on_drop = sink, on_drop
        self.dropped = 0
        self._next_id = 1
        self._open = None          # dict while a segment is open
        self._last_t = None
        self._last_end = None      # end of the previous frame

    @property
    def is_open(self) -> bool:
        return self._open is not None

    def _start(self, t, level=FLOOR_DBFS, continued=False):
        self._open = {"id": self._next_id, "start": t, "end": t, "peak": level,
                      "frames": 0, "below_since": None, "continued": continued}
        self._next_id += 1

    def _finish(self, reason, cut=False):
        o, self._open = self._open, None
        seg = Segment(o["id"], o["start"], o["end"], round(o["peak"], 1), o["frames"], cut, reason,
                      o["continued"])
        if seg.duration < self.config.min_s and reason != "max" and not o["continued"]:
            self.dropped += 1
            if self.on_drop:
                self.on_drop(seg.id)
            return None
        return seg

    def feed(self, t: float, frame, duration: float) -> list[Segment]:
        """One frame starting at time t, `duration` seconds long. Returns the
        segments that ended with this frame (usually none, at most two)."""
        for name, v in (("t", t), ("duration", duration)):
            if not _finite(v):
                raise ValueError(f"{name} must be a finite number")
        if not duration > 0:
            raise ValueError("duration must be > 0")
        out = []
        if self._last_t is not None and t < self._last_t:
            if self._open:
                seg = self._finish("clock")
                if seg:
                    out.append(seg)
            self._last_t, self._last_end = t, t + duration
            return out
        if self._last_t is not None and t == self._last_t:
            return out                                   # duplicate frame
        if (self._open is not None and self._last_end is not None
                and t - self._last_end > self.config.hang_s):
            seg = self._finish("gap")
            if seg:
                out.append(seg)
        self._last_t, self._last_end = t, t + duration
        c = self.config
        level = rms_dbfs(frame)
        o = self._open
        if o is None:
            if level >= c.open_dbfs:
                self._start(t, level)
                o = self._open
            else:
                return out
        if level >= c.close_dbfs:
            o["below_since"] = None
            o["end"] = t + duration
            o["peak"] = max(o["peak"], level)
        elif o["below_since"] is None:
            o["below_since"] = t
        o["frames"] += 1
        if self.sink:
            self.sink(o["id"], t, frame)
        if o["below_since"] is not None and t + duration - o["below_since"] >= c.hang_s:
            seg = self._finish("squelch")
            if seg:
                out.append(seg)
        elif o["end"] - o["start"] >= c.max_s:
            out.append(self._finish("max", cut=True))
            if level >= c.close_dbfs:
                self._start(t + duration, continued=True)
        return out

    def flush(self) -> list[Segment]:
        """End of stream: close an open segment."""
        if self._open is None:
            return []
        seg = self._finish("flush")
        return [seg] if seg else []
