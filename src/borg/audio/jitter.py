# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fixed-depth jitter buffer with silence concealment (#9).

Model: one stream, fixed frame size. Playout starts once `target_depth`
frames are buffered; after that the caller pulls exactly one frame per frame
period with `pop()`. A missing frame is played as silence and counted as
lost. The buffer never adapts its depth and never time-stretches.

Classification of an arriving packet (first match wins):
  rejected   wrong stream, codec or frame size
  duplicate  same sequence number already buffered or recently played
  late       its slot has already been played out (as silence, or a
             duplicate of a packet older than the recent-played window)
  overflow   too far ahead of playout (more than `capacity` frames)
  reordered  accepted, but older than the newest sequence number seen
Every accepted packet (reordered included) also counts as received.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, asdict
from typing import NamedTuple, Optional

from .packet import Codec, Packet, seq_diff


@dataclass
class JitterStats:
    received: int = 0
    lost: int = 0        # frames concealed with silence at playout
    late: int = 0
    duplicate: int = 0
    reordered: int = 0
    overflow: int = 0
    rejected: int = 0
    played: int = 0      # frames played from real packets

    def as_dict(self) -> dict:
        return asdict(self)


class Frame(NamedTuple):
    seq: Optional[int]        # extended (unwrapped) sequence number; None before start
    payload: bytes
    concealed: bool
    timestamp: Optional[int]  # sender timestamp in samples; None if concealed


class JitterBuffer:
    def __init__(self, codec: Codec, frame_samples: int, target_depth: int = 3,
                 capacity: int = 64, stream_id: Optional[int] = None):
        if frame_samples <= 0:
            raise ValueError("frame_samples must be > 0")
        if not 1 <= target_depth <= capacity:
            raise ValueError("need 1 <= target_depth <= capacity")
        self.codec = Codec(codec)
        self.frame_samples = frame_samples
        self.frame_bytes = frame_samples * self.codec.bytes_per_sample
        self.target_depth = target_depth
        self.capacity = capacity
        self.stream_id = stream_id
        self.stats = JitterStats()
        self._silence = bytes(self.frame_bytes)
        self._buf: dict[int, Packet] = {}
        self._played: deque[int] = deque(maxlen=4 * capacity)  # recently played ext seqs
        self._played_set: set[int] = set()
        self._newest_ext: Optional[int] = None
        self._newest_seq: Optional[int] = None
        self._next: Optional[int] = None    # next ext seq to play
        self.started = False

    @property
    def depth(self) -> int:
        return len(self._buf)

    @property
    def next_seq(self) -> Optional[int]:
        """Extended sequence number of the next frame to play (None before start)."""
        return self._next

    def _extend(self, seq: int) -> int:
        if self._newest_ext is None:
            return seq
        return self._newest_ext + seq_diff(seq, self._newest_seq)

    def push(self, pkt: Packet) -> str:
        """Insert a packet; return its classification (see module doc)."""
        s = self.stats
        if (pkt.codec is not self.codec or len(pkt.payload) != self.frame_bytes
                or (self.stream_id is not None and pkt.stream_id != self.stream_id)):
            s.rejected += 1
            return "rejected"
        if self.stream_id is None:
            self.stream_id = pkt.stream_id  # lock onto the first stream
        ext = self._extend(pkt.seq)
        if ext in self._buf or ext in self._played_set:
            s.duplicate += 1
            return "duplicate"
        if self._next is not None and ext < self._next:
            s.late += 1
            return "late"
        floor = self._next if self._next is not None else (
            min(self._buf) if self._buf else ext)
        if ext - floor >= self.capacity:
            s.overflow += 1
            return "overflow"
        kind = "received"
        if self._newest_ext is not None and ext < self._newest_ext:
            s.reordered += 1
            kind = "reordered"
        else:
            self._newest_ext, self._newest_seq = ext, pkt.seq
        s.received += 1
        self._buf[ext] = pkt
        if not self.started and len(self._buf) >= self.target_depth:
            self.started = True
            self._next = min(self._buf)
        return kind

    def _mark_played(self, ext: int) -> None:
        if len(self._played) == self._played.maxlen:
            self._played_set.discard(self._played[0])
        self._played.append(ext)
        self._played_set.add(ext)

    def pop(self) -> Frame:
        """Pull one frame for playout. Before start: silence, seq None."""
        if not self.started:
            return Frame(None, self._silence, True, None)
        ext = self._next
        self._next += 1
        pkt = self._buf.pop(ext, None)
        if pkt is None:
            self.stats.lost += 1
            return Frame(ext, self._silence, True, None)
        self._mark_played(ext)
        self.stats.played += 1
        return Frame(ext, pkt.payload, False, pkt.timestamp)
