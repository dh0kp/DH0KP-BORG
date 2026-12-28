# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Receive chain: capture frames -> mono -> decimate -> squelch -> fanout (#9).

Wires the existing engine parts together, no new DSP:
`resample.downmix`, `resample.Decimator`, `segment.Segmenter`, `fanout.Fanout`.
The source is whatever calls `push(t, frame)`: `alsa_capture.Capture` on the
station, a simulated source in tests. RX only: no device is opened here and
nothing can key a transmitter.

Timestamps: `t` is the capture time of the first sample of the pushed frame
(seconds, caller's clock). Output frames are stamped with the time of the input
sample they are aligned to, minus the decimator's filter delay, so segment
start/end times refer to the air, not to the filter output.

publish: "open" (default) passes only frames while the squelch is open to the
fanout, each tagged with its segment id (`Item.tag`); "all" passes every frame
untagged (e.g. for a level meter). A short burst is only known to be too short
after its frames went out: its id is then reported to `on_drop(segment_id)`
and kept in `dropped_ids` (bounded), so a consumer (ASR, CW) can discard the
frames with that tag.

Rates: out_rate must divide in_rate with a factor of at most
resample.MAX_FACTOR (12), e.g. 48 kHz -> 16 or 8 kHz, 96 kHz -> 8 kHz. Nothing is stored;
recent segment metadata (not audio) is kept, at most `keep_segments`.

Health: frames in/out, last level, squelch state, segments, dropped short
bursts, time since the last pushed frame ("silent" after `silent_s`, which
means the source stopped, not that the band is quiet), and the fanout's
per-consumer health.
"""
from __future__ import annotations

import collections
import math
import time
from typing import Callable, Optional

from .fanout import Fanout
from .resample import MAX_FACTOR, Decimator, downmix
from .segment import Segment, Segmenter, SquelchConfig, rms_dbfs

PUBLISH = ("open", "all")


class RxChain:
    def __init__(self, *, in_rate: int = 48000, channels: int = 1, out_rate: int = 16000,
                 squelch: SquelchConfig | None = None, fanout: Fanout | None = None,
                 publish: str = "open", keep_segments: int = 100, silent_s: float = 2.0,
                 on_segment: Optional[Callable[[Segment], None]] = None,
                 on_drop: Optional[Callable[[int], None]] = None,
                 clock: Callable[[], float] = time.monotonic):
        for name, v in (("in_rate", in_rate), ("out_rate", out_rate)):
            if isinstance(v, bool) or not isinstance(v, int) or not 8000 <= v <= 192000:
                raise ValueError(f"{name} must be an int 8000..192000")
        if in_rate % out_rate or not 1 <= in_rate // out_rate <= MAX_FACTOR:
            raise ValueError(f"in_rate {in_rate} must be out_rate {out_rate} times an integer "
                             f"factor 1..{MAX_FACTOR}")
        if publish not in PUBLISH:
            raise ValueError(f"publish must be one of {PUBLISH}")
        if isinstance(keep_segments, bool) or not isinstance(keep_segments, int) or not 0 <= keep_segments <= 10000:
            raise ValueError("keep_segments must be an int 0..10000")
        if isinstance(silent_s, bool) or not isinstance(silent_s, (int, float)) \
                or not math.isfinite(silent_s) or silent_s <= 0:
            raise ValueError("silent_s must be a finite number > 0")
        downmix(b"", channels)                       # validates channels
        self.in_rate, self.out_rate, self.channels = in_rate, out_rate, channels
        self.decimator = Decimator(in_rate // out_rate)
        self.fanout = fanout if fanout is not None else Fanout(clock=clock)
        self.publish_mode, self.silent_s, self._clock = publish, silent_s, clock
        self.on_segment, self.on_drop = on_segment, on_drop
        self.segments = collections.deque(maxlen=keep_segments)
        self.dropped_ids = collections.deque(maxlen=max(keep_segments, 1))
        self.segmenter = Segmenter(squelch, sink=self._sink, on_drop=self._drop)
        self.frames_in = self.frames_out = self.segment_count = 0
        self.last_level = None
        self._last_push = None
        self._current_t = None

    def _sink(self, seg_id, t, frame):
        if self.publish_mode == "open":
            self.fanout.publish(t, frame, tag=seg_id)

    def _drop(self, seg_id):
        self.dropped_ids.append(seg_id)               # also counted by the segmenter
        if self.on_drop:
            self.on_drop(seg_id)

    def _ended(self, segs):
        for s in segs:
            self.segment_count += 1
            self.segments.append(s)
            if self.on_segment:
                self.on_segment(s)

    def push(self, t: float, frame: bytes) -> list[Segment]:
        """One captured frame (PCM16 LE, `channels` interleaved, `in_rate`).
        Returns the segments that ended with it."""
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
            raise ValueError("t must be a finite number")
        mono = downmix(frame, self.channels)
        offset = self.decimator.next_offset
        out = self.decimator.process(mono)
        self.frames_in += 1
        self._last_push = self._clock()
        if not out:
            return []
        self.frames_out += 1
        t_out = t + (offset - self.decimator.delay_samples) / self.in_rate
        n = len(out) // 2
        self.last_level = round(rms_dbfs(out), 1)
        if self.publish_mode == "all":
            self.fanout.publish(t_out, out)
        ended = self.segmenter.feed(t_out, out, n / self.out_rate)
        self._ended(ended)
        return ended

    def flush(self) -> list[Segment]:
        ended = self.segmenter.flush()
        self._ended(ended)
        return ended

    def health(self) -> dict:
        now = self._clock()
        since = None if self._last_push is None else round(now - self._last_push, 3)
        return {
            "state": "no-input" if since is None else "silent" if since > self.silent_s else "ok",
            "seconds_since_frame": since,
            "frames_in": self.frames_in, "frames_out": self.frames_out,
            "level_dbfs": self.last_level, "squelch_open": self.segmenter.is_open,
            "segments": self.segment_count, "dropped_short": self.segmenter.dropped,
            "rates": {"in": self.in_rate, "out": self.out_rate, "channels": self.channels},
            "consumers": self.fanout.health(),
        }
