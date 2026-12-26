# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""AX.25 UI frames as Bell 202 AFSK1200 audio (#46 PoC 3).

Pipeline: UI frame -> FCS (CRC-16/X.25, sent LSB first) -> HDLC bits (LSB first,
zero insertion after five ones, 0x7E flags) -> NRZI (0 = tone change, 1 = no
change) -> phase-continuous AFSK, mark 1200 Hz, space 2200 Hz, 1200 baud.

The result is PCM16 mono samples or a WAV file for offline decoders (Dire Wolf
`atest` in CI). Nothing is played or sent; this module has no audio output and
no PTT (AGENTS.md: no transmissions).
"""
from __future__ import annotations

import math
import re
import struct
import wave
from dataclasses import dataclass

MARK_HZ, SPACE_HZ, BAUD = 1200.0, 2200.0, 1200
FLAG = 0x7E
CONTROL_UI, PID_NO_L3 = 0x03, 0xF0
MAX_INFO = 256
MAX_DIGIS = 8
_CALL = re.compile(r"[A-Z0-9]{1,6}")


class Ax25Error(ValueError):
    pass


def encode_address(call: str, ssid: int = 0, last: bool = False, h_bit: bool = False) -> bytes:
    """Seven-byte AX.25 address field: callsign shifted left, SSID byte. `h_bit` is
    bit 7 of the SSID byte: "has been repeated" for a digipeater address."""
    if not isinstance(call, str) or not _CALL.fullmatch(call):
        raise Ax25Error(f"AX.25 callsign must be 1-6 of A-Z 0-9, got {call!r}")
    if not isinstance(ssid, int) or isinstance(ssid, bool) or not 0 <= ssid <= 15:
        raise Ax25Error("SSID must be 0..15")
    body = bytes(ord(c) << 1 for c in call.ljust(6))
    return body + bytes([(0x80 if h_bit else 0) | 0x60 | (ssid << 1) | (1 if last else 0)])


def decode_address(b: bytes) -> tuple[str, int, bool]:
    """(callsign, SSID, last-address bit). See `h_bit` for bit 7."""
    if len(b) != 7:
        raise Ax25Error("address field must be 7 bytes")
    call = "".join(chr(x >> 1) for x in b[:6]).rstrip()
    return call, (b[6] >> 1) & 0x0F, bool(b[6] & 1)


def h_bit(b: bytes) -> bool:
    return bool(b[6] & 0x80)


def crc16_x25(data: bytes) -> int:
    """CRC-16/X.25 (reflected poly 0x8408, init 0xFFFF, xorout 0xFFFF)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


@dataclass(frozen=True)
class Digi:
    """One digipeater address of the path; `repeated` is its H bit."""
    call: str
    ssid: int = 0
    repeated: bool = False

    def __post_init__(self):
        encode_address(self.call, self.ssid)   # validates call and SSID

    def label(self) -> str:
        return self.call + (f"-{self.ssid}" if self.ssid else "")


@dataclass(frozen=True)
class Frame:
    """An AX.25 UI frame, optionally with up to eight digipeater addresses."""
    src: str
    dest: str
    info: bytes
    src_ssid: int = 0
    dest_ssid: int = 0
    path: tuple[Digi, ...] = ()

    def __post_init__(self):
        if not isinstance(self.info, (bytes, bytearray)) or len(self.info) > MAX_INFO:
            raise Ax25Error(f"info must be bytes, at most {MAX_INFO}")
        if not isinstance(self.path, tuple) or not all(isinstance(d, Digi) for d in self.path):
            raise Ax25Error("path must be a tuple of Digi")
        if len(self.path) > MAX_DIGIS:
            raise Ax25Error(f"at most {MAX_DIGIS} digipeaters")
        rep = [d.repeated for d in self.path]
        if rep != sorted(rep, reverse=True):
            raise Ax25Error("a digipeater can only be marked repeated if all before it are")

    def tnc2(self) -> str:
        """TNC2 monitor format; `*` after the last digipeater that has repeated."""
        s = self.src + (f"-{self.src_ssid}" if self.src_ssid else "")
        d = self.dest + (f"-{self.dest_ssid}" if self.dest_ssid else "")
        last_rep = max((i for i, x in enumerate(self.path) if x.repeated), default=-1)
        hops = "".join("," + x.label() + ("*" if i == last_rep else "")
                       for i, x in enumerate(self.path))
        return f"{s}>{d}{hops}:{bytes(self.info).decode('ascii', 'replace')}"


def frame_bytes(f: Frame) -> bytes:
    """Address, control, PID, info and FCS (low byte first); no flags."""
    n = len(f.path)
    addr = encode_address(f.dest, f.dest_ssid) + encode_address(f.src, f.src_ssid, last=n == 0)
    for i, d in enumerate(f.path):
        addr += encode_address(d.call, d.ssid, last=i == n - 1, h_bit=d.repeated)
    body = addr + bytes([CONTROL_UI, PID_NO_L3]) + bytes(f.info)
    return body + struct.pack("<H", crc16_x25(body))


def hdlc_bits(payload: bytes, preamble_flags: int = 40, tail_flags: int = 4) -> list[int]:
    """Bits on the line before NRZI: flags, stuffed payload (LSB first), flags."""
    if preamble_flags < 1 or tail_flags < 1:
        raise Ax25Error("need at least one opening and one closing flag")
    flag = [(FLAG >> i) & 1 for i in range(8)]
    out = flag * preamble_flags
    ones = 0
    for byte in payload:
        for i in range(8):
            bit = (byte >> i) & 1
            out.append(bit)
            if bit:
                ones += 1
                if ones == 5:
                    out.append(0)   # zero insertion
                    ones = 0
            else:
                ones = 0
    return out + flag * tail_flags


def afsk1200(bits: list[int], sample_rate: int = 48000, amplitude: int = 12000) -> list[int]:
    """NRZI + phase-continuous Bell 202 AFSK; returns PCM16 samples."""
    if sample_rate % BAUD:
        raise Ax25Error("sample_rate must be a multiple of 1200")
    if not 0 < amplitude <= 32767:
        raise Ax25Error("amplitude must be 1..32767")
    spb = sample_rate // BAUD
    tone_mark = True
    phase = 0.0
    out: list[int] = []
    for bit in bits:
        if bit == 0:
            tone_mark = not tone_mark
        step = 2 * math.pi * (MARK_HZ if tone_mark else SPACE_HZ) / sample_rate
        for _ in range(spb):
            out.append(round(amplitude * math.sin(phase)))
            phase = (phase + step) % (2 * math.pi)
    return out


def write_wav(path: str, samples: list[int], sample_rate: int = 48000) -> None:
    """Write mono PCM16 WAV. A file only; never an audio device."""
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
