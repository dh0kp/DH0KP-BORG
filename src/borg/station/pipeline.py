# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end RX over IP in simulation (#30, #9): node RX audio -> borg.audio
packets over loopback UDP through a simulated link (loss, jitter, reordering)
-> jitter buffer -> ActivityDetector -> one logbook rx_event per segment.

Receive only. Nothing here keys PTT, sends audio towards the radio or opens a
repeater. A dead link yields concealed silence at playout, which the detector
treats as no activity: a network failure never creates a phantom event and
never triggers transmission (AGENTS.md).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ..audio import Codec
from ..audio.sim import ChannelConfig, StreamReport, StreamSpec, pcm16, run_loopback
from ..logbook import Logbook
from .rx import ActiveChannel, ActivityDetector, DetectorConfig, RxCapture, Segment


class ScriptedRxAudio:
    """Deterministic RX audio for tests: a list of (seconds, amplitude) parts, each a
    1 kHz tone (amplitude 0 = silence). Synthetic; not a recording of anything."""

    def __init__(self, codec: Codec, frame_ms: int, parts: list[tuple[float, int]]):
        import math
        self.codec = Codec(codec)
        rate = self.codec.sample_rate
        self.frame_samples = rate * frame_ms // 1000
        samples: list[int] = []
        n = 0
        for seconds, amp in parts:
            if seconds < 0 or not 0 <= amp <= 32767:
                raise ValueError("parts need seconds >= 0 and 0 <= amplitude <= 32767")
            k = round(seconds * rate)
            samples += [round(amp * math.sin(2 * math.pi * 1000.0 * (n + i) / rate))
                        for i in range(k)]
            n += k
        pad = (-len(samples)) % self.frame_samples
        self._samples = samples + [0] * pad
        self._pos = 0

    @property
    def n_frames(self) -> int:
        return len(self._samples) // self.frame_samples

    def __call__(self) -> bytes:
        chunk = self._samples[self._pos:self._pos + self.frame_samples]
        self._pos += self.frame_samples
        if len(chunk) < self.frame_samples:      # source exhausted: silence
            chunk = [0] * self.frame_samples
        return pcm16(chunk)


@dataclass
class RxOverIpResult:
    report: StreamReport
    segments: list[Segment] = field(default_factory=list)
    entry_ids: list[str] = field(default_factory=list)
    frames_played: int = 0


def run_rx_over_ip(source: Callable[[], bytes], n_frames: int, logbook: Logbook,
                   channel: ActiveChannel, start_utc: datetime, *,
                   link: ChannelConfig | None = None, codec: Codec = Codec.PCM16_8K,
                   frame_ms: int = 20, target_depth: int = 3,
                   detector: DetectorConfig | None = None) -> RxOverIpResult:
    """Run one RX stream over loopback UDP in virtual time and log activity.

    `start_utc` is the (aware) UTC time of the first played frame; the detector's
    clock advances by the played audio, not by wall time.
    """
    if start_utc.tzinfo is None:
        raise ValueError("start_utc must be timezone-aware")
    det = ActivityDetector.for_codec(codec, utc=lambda: start_utc, config=detector)
    cap = RxCapture(logbook, channel)
    result_segments: list[Segment] = []
    played = [0]

    def sink(payload: bytes) -> None:
        played[0] += 1
        result_segments.extend(det.feed(payload))

    spec = StreamSpec(source=source, sink=sink, channel=link or ChannelConfig(), codec=codec,
                      frame_ms=frame_ms, target_depth=target_depth)
    (report,) = run_loopback([spec], n_frames)
    result_segments.extend(det.flush())
    ids = [i for i in (cap.capture(s) for s in result_segments) if i is not None]
    return RxOverIpResult(report, result_segments, ids, played[0])


__all__ = ["RxOverIpResult", "ScriptedRxAudio", "run_rx_over_ip"]
