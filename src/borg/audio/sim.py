# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated radio, simulated channel and UDP loopback link (#9).

Everything here is simulation: no sound card, no radio, no RF. Sockets bind
and send only on 127.0.0.1; any other address is refused. Time is virtual
(integer milliseconds), so runs are deterministic for a given seed and do
not sleep. Only the datagrams themselves really cross the loopback socket.

The simulated radio has no PTT input of its own: it only *reads* a PTT
callable (normally `TxGuard.ptt`). TX audio fed to it while that reads False
is discarded and counted; audio never keys anything (no VOX).
"""
from __future__ import annotations

import heapq
import math
import random
import select
import socket
import statistics
import sys
from array import array
from dataclasses import dataclass, field
from typing import Callable, Optional

from .jitter import JitterBuffer, JitterStats
from .packet import Codec, Packet, PacketError, SEQ_MOD, TS_MOD

LOOPBACK = "127.0.0.1"


def require_loopback(host: str) -> str:
    """Accept exactly 127.0.0.1; refuse every other address or name."""
    if host != LOOPBACK:
        raise ValueError(f"refusing {host!r}: the audio simulation is loopback-only "
                         f"({LOOPBACK})")
    return host


class LoopbackUdp:
    """UDP socket bound to 127.0.0.1 that only sends to 127.0.0.1."""

    def __init__(self, host: str = LOOPBACK, port: int = 0):
        require_loopback(host)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind((host, port))
        except OSError:
            self.sock.close()
            raise
        self.address = self.sock.getsockname()

    def send(self, data: bytes, addr) -> None:
        require_loopback(addr[0])
        self.sock.sendto(data, addr)

    def recv(self, timeout: float = 0.0):
        """Return (data, addr) or None if nothing arrives within `timeout` s."""
        ready, _, _ = select.select([self.sock], [], [], max(0.0, timeout))
        if not ready:
            return None
        return self.sock.recvfrom(65535)

    def close(self) -> None:
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def pcm16(samples) -> bytes:
    """Pack ints as PCM16 little-endian."""
    a = array("h", samples)
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def peak(payload: bytes) -> int:
    a = array("h")
    a.frombytes(payload)
    if sys.byteorder != "little":
        a.byteswap()
    return max((abs(x) for x in a), default=0)


class ToneSource:
    """Deterministic sine tone, frame by frame."""

    def __init__(self, codec: Codec, frame_samples: int, freq_hz: float = 1000.0,
                 amplitude: int = 8000):
        self.codec, self.frame_samples = Codec(codec), frame_samples
        self.freq, self.amp, self.n = freq_hz, amplitude, 0

    def __call__(self) -> bytes:
        rate = self.codec.sample_rate
        out = [round(self.amp * math.sin(2 * math.pi * self.freq * (self.n + i) / rate))
               for i in range(self.frame_samples)]
        self.n += self.frame_samples
        return pcm16(out)


class SimulatedRadio:
    """Stand-in for a transceiver audio port. No hardware, no RF.

    `rx_frame()` yields received audio (a tone). `feed_tx()` accepts TX audio;
    it counts as "on air" (simulated) only while the PTT callable reads True.
    """

    def __init__(self, codec: Codec, frame_samples: int, ptt: Callable[[], bool],
                 tone_hz: float = 1000.0):
        self._ptt = ptt
        self.rx_frame = ToneSource(codec, frame_samples, tone_hz)
        self.tx_on_air = 0
        self.tx_discarded = 0

    @property
    def keyed(self) -> bool:
        return bool(self._ptt())

    def feed_tx(self, payload: bytes) -> None:
        if self.keyed:
            self.tx_on_air += 1
        else:
            self.tx_discarded += 1


@dataclass(frozen=True)
class ChannelConfig:
    delay_ms: int = 40
    jitter_ms: int = 0         # extra uniform delay 0..jitter_ms
    loss: float = 0.0          # drop probability per packet
    reorder: float = 0.0       # probability of an extra `reorder_ms` delay
    reorder_ms: int = 30
    duplicate: float = 0.0     # probability of a second copy
    seed: int = 1

    def __post_init__(self):
        for n in ("delay_ms", "jitter_ms", "reorder_ms"):
            if getattr(self, n) < 0:
                raise ValueError(f"{n} must be >= 0")
        for n in ("loss", "reorder", "duplicate"):
            if not 0.0 <= getattr(self, n) <= 1.0:
                raise ValueError(f"{n} must be within 0..1")


class SimulatedChannel:
    """Deterministic (seeded) delay, jitter, loss, reordering and duplication."""

    def __init__(self, cfg: ChannelConfig):
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self._heap: list = []
        self._n = 0
        self.submitted = self.dropped = self.duplicated = 0

    def _delay(self) -> int:
        c = self.cfg
        d = c.delay_ms + (self.rng.randint(0, c.jitter_ms) if c.jitter_ms else 0)
        if c.reorder and self.rng.random() < c.reorder:
            d += c.reorder_ms
        return d

    def submit(self, data: bytes, now_ms: int) -> None:
        self.submitted += 1
        if self.cfg.loss and self.rng.random() < self.cfg.loss:
            self.dropped += 1
            return
        copies = 1
        if self.cfg.duplicate and self.rng.random() < self.cfg.duplicate:
            copies, self.duplicated = 2, self.duplicated + 1
        for _ in range(copies):
            heapq.heappush(self._heap, (now_ms + self._delay(), self._n, data))
            self._n += 1

    def due(self, now_ms: int) -> list[bytes]:
        out = []
        while self._heap and self._heap[0][0] <= now_ms:
            out.append(heapq.heappop(self._heap)[2])
        return out

    @property
    def pending(self) -> int:
        return len(self._heap)


def _summary(values) -> dict:
    if not values:
        return {"n": 0, "min": None, "mean": None, "max": None, "stdev": None}
    return {"n": len(values), "min": min(values), "mean": statistics.fmean(values),
            "max": max(values), "stdev": statistics.pstdev(values)}


@dataclass
class StreamReport:
    """Measured values of one direction. Times in virtual milliseconds."""
    sent: int = 0
    datagrams: int = 0            # datagrams that crossed the loopback socket
    malformed: int = 0
    foreign: int = 0              # datagrams from an unexpected sender address
    arrived_unique: int = 0
    jitter: JitterStats = field(default_factory=JitterStats)
    transit_ms: dict = field(default_factory=dict)   # arrival - capture
    latency_ms: dict = field(default_factory=dict)   # playout - capture (end to end)

    @property
    def loss_rate(self) -> float:
        """Packets that never arrived, measured at the receiver."""
        return 1.0 - self.arrived_unique / self.sent if self.sent else 0.0

    @property
    def concealed_rate(self) -> float:
        total = self.jitter.played + self.jitter.lost
        return self.jitter.lost / total if total else 0.0


class _Stream:
    def __init__(self, source, sink, channel: SimulatedChannel, codec: Codec,
                 frame_ms: int, n_frames: int, target_depth: int, stream_id: int,
                 seq0: int, ts0: int):
        self.codec = Codec(codec)
        if (self.codec.sample_rate * frame_ms) % 1000:
            raise ValueError("frame_ms must give a whole number of samples")
        self.frame_samples = self.codec.sample_rate * frame_ms // 1000
        self.source, self.sink, self.channel = source, sink, channel
        self.frame_ms, self.n_frames = frame_ms, n_frames
        self.stream_id, self.seq0, self.ts0 = stream_id, seq0, ts0
        self.tx, self.rx = LoopbackUdp(), LoopbackUdp()
        self.jb = JitterBuffer(self.codec, self.frame_samples, target_depth,
                               stream_id=stream_id)
        self.report = StreamReport(jitter=self.jb.stats)
        self._seen: set[int] = set()
        self._transit: list[int] = []
        self._latency: list[int] = []
        self.last_ext = seq0 + n_frames - 1

    def _capture_ms(self, ts: int) -> int:
        return ((ts - self.ts0) % TS_MOD) * 1000 // self.codec.sample_rate

    def step(self, t: int) -> None:
        f = self.frame_ms
        if t % f == 0 and t // f < self.n_frames:
            k = t // f
            pkt = Packet(self.stream_id, (self.seq0 + k) % SEQ_MOD,
                         (self.ts0 + k * self.frame_samples) % TS_MOD, self.codec,
                         self.source())
            self.channel.submit(pkt.encode(), t)
            self.report.sent += 1
        due = self.channel.due(t)
        for data in due:
            self.tx.send(data, self.rx.address)
        got = 0
        while got < len(due):
            item = self.rx.recv(timeout=2.0)
            if item is None:
                raise RuntimeError("loopback datagram did not arrive")
            data, addr = item
            if addr != self.tx.address:
                self.report.foreign += 1
                continue
            got += 1
            self.report.datagrams += 1
            try:
                pkt = Packet.decode(data)
            except PacketError:
                self.report.malformed += 1
                continue
            key = (pkt.seq, pkt.timestamp)
            if key not in self._seen:
                self._seen.add(key)
                self.report.arrived_unique += 1
                self._transit.append(t - self._capture_ms(pkt.timestamp))
            self.jb.push(pkt)
        if t % f == 0 and self.jb.started and not self.done_playing:
            frame = self.jb.pop()
            if not frame.concealed:
                self._latency.append(t - self._capture_ms(frame.timestamp))
            self.sink(frame.payload)

    @property
    def done_playing(self) -> bool:
        return self.jb.next_seq is not None and self.jb.next_seq > self.last_ext

    def finished(self, t: int) -> bool:
        sent_all = t >= self.n_frames * self.frame_ms
        return sent_all and self.channel.pending == 0 and (
            self.done_playing or not self.jb.started)

    def close(self) -> StreamReport:
        self.tx.close()
        self.rx.close()
        self.report.transit_ms = _summary(self._transit)
        self.report.latency_ms = _summary(self._latency)
        return self.report


@dataclass
class StreamSpec:
    """One direction of the link: frames come from `source`, go to `sink`."""
    source: Callable[[], bytes]
    sink: Callable[[bytes], None]
    channel: ChannelConfig = field(default_factory=ChannelConfig)
    codec: Codec = Codec.PCM16_8K
    frame_ms: int = 20
    target_depth: int = 3
    stream_id: int = 1
    seq0: int = 0
    ts0: int = 0


def run_loopback(specs: list[StreamSpec], n_frames: int,
                 max_ms: Optional[int] = None) -> list[StreamReport]:
    """Run all streams over UDP on 127.0.0.1 in virtual time; return reports."""
    streams = []
    try:
        for s in specs:
            streams.append(_Stream(s.source, s.sink, SimulatedChannel(s.channel), s.codec,
                                   s.frame_ms, n_frames, s.target_depth, s.stream_id,
                                   s.seq0, s.ts0))
        limit = max_ms if max_ms is not None else (
            max(s.frame_ms for s in specs) * (n_frames + 64)
            + max(s.channel.delay_ms + s.channel.jitter_ms + s.channel.reorder_ms
                  for s in specs))
        t = 0
        while t <= limit:
            for st in streams:
                st.step(t)
            if all(st.finished(t) for st in streams):
                break
            t += 1
    finally:
        reports = [st.close() for st in streams]
    return reports
