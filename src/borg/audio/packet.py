# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Versioned audio packet format (#9).

Layout (network byte order, 16-byte header, then payload):

  offset size field
  0      2    magic b"BA"
  2      1    version (1)
  3      1    codec id (see Codec)
  4      4    stream id
  8      2    sequence number, wraps at 2**16
  10     4    timestamp in samples of the first payload sample, wraps at 2**32
  14     2    payload length in bytes
  16     n    payload: PCM16 little-endian mono samples

`Packet.decode` validates strictly and raises only PacketError for any input,
so foreign or truncated bytes cannot crash a receiver.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

MAGIC = b"BA"
VERSION = 1
_HEADER = struct.Struct(">2sBBIHIH")
HEADER_SIZE = _HEADER.size  # 16
MAX_PAYLOAD = 1920          # 60 ms at 16 kHz PCM16 mono
SEQ_MOD = 1 << 16
TS_MOD = 1 << 32


class PacketError(ValueError):
    """Raised for every malformed, unsupported or out-of-range packet."""


class Codec(IntEnum):
    PCM16_8K = 1    # PCM16 little-endian mono, 8000 Hz
    PCM16_16K = 2   # PCM16 little-endian mono, 16000 Hz

    @property
    def sample_rate(self) -> int:
        return {Codec.PCM16_8K: 8000, Codec.PCM16_16K: 16000}[self]

    @property
    def bytes_per_sample(self) -> int:
        return 2


def seq_diff(a: int, b: int) -> int:
    """Signed distance a - b on the 16-bit sequence circle, in [-32768, 32767]."""
    return ((a - b + SEQ_MOD // 2) % SEQ_MOD) - SEQ_MOD // 2


@dataclass(frozen=True)
class Packet:
    stream_id: int
    seq: int
    timestamp: int
    codec: Codec
    payload: bytes

    def __post_init__(self):
        if not 0 <= self.stream_id < 1 << 32:
            raise PacketError("stream_id out of range")
        if not 0 <= self.seq < SEQ_MOD:
            raise PacketError("seq out of range")
        if not 0 <= self.timestamp < TS_MOD:
            raise PacketError("timestamp out of range")
        try:
            object.__setattr__(self, "codec", Codec(self.codec))
        except ValueError:
            raise PacketError(f"unknown codec {self.codec!r}") from None
        if not isinstance(self.payload, (bytes, bytearray)):
            raise PacketError("payload must be bytes")
        object.__setattr__(self, "payload", bytes(self.payload))
        if len(self.payload) > MAX_PAYLOAD:
            raise PacketError("payload too long")
        if len(self.payload) % self.codec.bytes_per_sample:
            raise PacketError("payload is not a whole number of samples")

    @property
    def samples(self) -> int:
        return len(self.payload) // self.codec.bytes_per_sample

    def encode(self) -> bytes:
        return _HEADER.pack(MAGIC, VERSION, self.codec, self.stream_id, self.seq,
                            self.timestamp, len(self.payload)) + self.payload

    @classmethod
    def decode(cls, data) -> "Packet":
        try:
            data = bytes(data)
        except (TypeError, ValueError):
            raise PacketError("not bytes") from None
        if len(data) < HEADER_SIZE:
            raise PacketError("short packet")
        magic, version, codec, stream_id, seq, ts, length = _HEADER.unpack_from(data)
        if magic != MAGIC:
            raise PacketError("bad magic")
        if version != VERSION:
            raise PacketError(f"unsupported version {version}")
        if length != len(data) - HEADER_SIZE:
            raise PacketError("length field does not match datagram size")
        return cls(stream_id, seq, ts, codec, data[HEADER_SIZE:])
