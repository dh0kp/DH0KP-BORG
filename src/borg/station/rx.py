# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RX activity detection on PCM16 frames and RX-event capture into the logbook (#30).

Receive only. Nothing here keys, calls a guard, plays audio or sends a tone.

`ActivityDetector` measures energy in dBFS over a sliding window of frames
and opens a segment at `open_dbfs`, closes it below `close_dbfs`
(hysteresis), bridges gaps up to `hang_s` (hang time) and drops segments
shorter than `min_duration_s`. Times come from an injected UTC clock read
once at the first frame; afterwards they follow the sample count, so a run is
deterministic.

`RxCapture` writes one `rx_event` per segment. It never sets a callsign or a
locator and never writes `swl`, `qso_candidate` or `qso`: energy above squelch
says nothing about who transmitted (docs/FIRST_CONTACT_RX.md, R5-R7).
"""
from __future__ import annotations

import math
import sys
import uuid
from array import array
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Callable

from borg.audio import Codec, Packet
from borg.logbook import Entry, Kind, Logbook, LogbookError

from .path import PathCategory, to_logbook
from .profiles import Purpose, RadioProfile, RepeaterProfile, plan

DETECTOR_VERSION = "1"
FLOOR_DBFS = -120.0   # level reported for digital silence
FULL_SCALE = 32768.0
_ID_NS = uuid.UUID("5b0f0a3e-3c1d-4c55-9a52-30b0a9f1c001")  # namespace for RX-event ids


def frame_power(payload: bytes) -> tuple[float, int]:
    """Sum of squared PCM16 LE samples and the sample count."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) % 2:
        raise ValueError("frame must be PCM16 bytes (even length)")
    a = array("h")
    a.frombytes(bytes(payload))
    if sys.byteorder != "little":
        a.byteswap()
    return float(sum(x * x for x in a)), len(a)


def dbfs(power_sum: float, n: int) -> float:
    """RMS level relative to full scale (32768). A full-scale square wave is
    0 dBFS, a full-scale sine about -3 dBFS. Silence gives FLOOR_DBFS."""
    if n <= 0 or power_sum <= 0:
        return FLOOR_DBFS
    return max(FLOOR_DBFS, 10 * math.log10(power_sum / n / FULL_SCALE ** 2))


@dataclass(frozen=True)
class DetectorConfig:
    open_dbfs: float = -35.0
    close_dbfs: float = -42.0       # must be below open_dbfs (hysteresis)
    window_frames: int = 5          # sliding energy window, in frames
    min_duration_s: float = 0.3     # shorter segments are dropped
    hang_s: float = 0.3             # gaps below close_dbfs up to this length are bridged
    confidence_span_db: float = 20.0

    def __post_init__(self):
        for n in ("open_dbfs", "close_dbfs", "min_duration_s", "hang_s", "confidence_span_db"):
            v = getattr(self, n)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"{n} must be a finite number")
        if not self.close_dbfs < self.open_dbfs <= 0:
            raise ValueError("need close_dbfs < open_dbfs <= 0 dBFS")
        if not isinstance(self.window_frames, int) or self.window_frames < 1:
            raise ValueError("window_frames must be an integer >= 1")
        if self.min_duration_s < 0 or self.hang_s < 0 or self.confidence_span_db <= 0:
            raise ValueError("durations must be >= 0 and confidence_span_db > 0")


@dataclass(frozen=True)
class Segment:
    start_utc: datetime
    end_utc: datetime
    peak_dbfs: float      # highest window level inside the segment
    mean_dbfs: float      # energy mean over the active frames of the segment
    confidence: float     # see confidence()

    @property
    def duration_s(self) -> float:
        return (self.end_utc - self.start_utc).total_seconds()


def confidence(mean_dbfs: float, cfg: DetectorConfig) -> float:
    """c = clamp((mean_dbfs - close_dbfs) / confidence_span_db, 0, 1).

    0 at the closing threshold, 1 at `confidence_span_db` above it. It is a
    measure of how clearly the energy exceeds the squelch, not of whether it
    was speech, a station or a repeater."""
    return min(1.0, max(0.0, (mean_dbfs - cfg.close_dbfs) / cfg.confidence_span_db))


class ActivityDetector:
    def __init__(self, sample_rate: int, utc: Callable[[], datetime],
                 config: DetectorConfig | None = None):
        if not isinstance(sample_rate, int) or sample_rate <= 0:
            raise ValueError("sample_rate must be a positive integer")
        self.rate, self.utc = sample_rate, utc
        self.cfg = config or DetectorConfig()
        self._win: deque = deque(maxlen=self.cfg.window_frames)
        self._t0: datetime | None = None
        self._samples = 0          # samples fed so far
        self._open = False
        self._start = self._last_active = 0   # sample positions
        self._peak = FLOOR_DBFS
        self._pow = 0.0
        self._n = 0

    @classmethod
    def for_codec(cls, codec, utc, config=None) -> "ActivityDetector":
        return cls(Codec(codec).sample_rate, utc, config)

    def _at(self, sample: int) -> datetime:
        return self._t0 + timedelta(seconds=sample / self.rate)

    def feed(self, frame) -> list[Segment]:
        """Feed one frame (PCM16 LE bytes or a borg.audio Packet); return closed segments."""
        if isinstance(frame, Packet):
            if frame.codec.sample_rate != self.rate:
                raise ValueError("packet codec does not match the detector sample rate")
            frame = frame.payload
        p, n = frame_power(frame)
        if self._t0 is None:
            self._t0 = self._aware(self.utc())
        begin, end = self._samples, self._samples + n
        self._samples = end
        if n == 0:
            return []
        self._win.append((p, n))
        level = dbfs(sum(x for x, _ in self._win), sum(y for _, y in self._win))
        out: list[Segment] = []
        if not self._open:
            if level >= self.cfg.open_dbfs:
                self._open, self._start = True, begin
                self._peak, self._pow, self._n = level, 0.0, 0
                self._active(level, p, n, end)
        elif level >= self.cfg.close_dbfs:
            self._active(level, p, n, end)
        elif (end - self._last_active) / self.rate > self.cfg.hang_s:
            out += self._close()
        return out

    @staticmethod
    def _aware(t) -> datetime:
        if not isinstance(t, datetime) or t.tzinfo is None:
            raise ValueError("utc clock must return a timezone-aware datetime")
        return t

    def _active(self, level, p, n, end) -> None:
        self._last_active = end
        self._peak = max(self._peak, level)
        self._pow += p
        self._n += n

    def _close(self) -> list[Segment]:
        self._open = False
        start, end = self._start, self._last_active
        if (end - start) / self.rate < self.cfg.min_duration_s:
            return []
        mean = dbfs(self._pow, self._n)
        return [Segment(self._at(start), self._at(end), round(self._peak, 2), round(mean, 2),
                        round(confidence(mean, self.cfg), 3))]

    def flush(self) -> list[Segment]:
        """End of stream: close an open segment (still subject to the minimum duration)."""
        return self._close() if self._open else []


@dataclass(frozen=True)
class ActiveChannel:
    """What the station is listening to. Frequency and mode come from a profile only."""
    rx_hz: int
    mode: str
    path: PathCategory
    radio: RadioProfile
    repeater_id: str | None = None

    def __post_init__(self):
        # Normalise once here, so identity checks such as `path is PathCategory.DIRECT`
        # downstream can never be fooled by a plain string ("direct"); unknown values
        # are refused instead of silently falling through to a weaker path.
        try:
            object.__setattr__(self, "path", PathCategory(self.path))
        except ValueError:
            raise ValueError(f"unknown path category: {self.path!r}") from None
        if not isinstance(self.rx_hz, int) or isinstance(self.rx_hz, bool) or self.rx_hz <= 0:
            raise ValueError("rx_hz must be a positive integer")
        if not isinstance(self.radio, RadioProfile):
            raise ValueError("radio must be a RadioProfile")

    @classmethod
    def from_repeater(cls, rep: RepeaterProfile, radio: RadioProfile) -> "ActiveChannel":
        p = plan(rep, Purpose.RX)   # RX planning is allowed for unverified profiles
        return cls(p.frequency_hz, p.mode, PathCategory.REPEATER, radio, rep.id)


class RxCapture:
    """Writes one logbook `rx_event` per activity segment."""

    def __init__(self, logbook: Logbook, channel: ActiveChannel, by: str = "rx-capture"):
        self.log, self.ch, self.by = logbook, channel, by
        self.source = "rx-capture-sim" if channel.radio.simulated else "rx-capture"
        self.skipped_duplicates = 0

    def entry_for(self, seg: Segment) -> Entry:
        ch = self.ch
        e = Entry(kind=Kind.RX_EVENT, start_utc=seg.start_utc, end_utc=seg.end_utc,
                  rx_mhz=ch.rx_hz / 1e6, mode=ch.mode, path=to_logbook(ch.path),
                  repeater_id=ch.repeater_id, source=self.source, confidence=seg.confidence,
                  notes="activity above squelch; no station identified",
                  extra={"APP_BORG_RADIO_PROFILE": ch.radio.id,
                         "APP_BORG_RX_DETECTOR": DETECTOR_VERSION,
                         "APP_BORG_RX_PEAK_DBFS": f"{seg.peak_dbfs:.2f}",
                         "APP_BORG_RX_MEAN_DBFS": f"{seg.mean_dbfs:.2f}"}).validated()
        # Deterministic id over what was received: the same segment captured
        # twice is the same entry (dedupe through the logbook's unique id).
        key = "|".join((self.source, str(ch.rx_hz), ch.path.value, ch.repeater_id or "",
                        e.start_utc.isoformat(), e.end_utc.isoformat()))
        return replace(e, id=str(uuid.uuid5(_ID_NS, key)))

    def capture(self, seg: Segment) -> str | None:
        """Log the segment; return the entry id, or None if it is already logged."""
        e = self.entry_for(seg)
        try:
            self.log.get(e.id)
        except LogbookError:
            return self.log.add(e, by=self.by, reason="rx activity detected")
        self.skipped_duplicates += 1
        return None
