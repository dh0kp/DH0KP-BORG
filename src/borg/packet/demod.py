# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bell 202 AFSK1200 receiver: PCM16 samples -> AX.25 UI frames (#46).

Receive only. Steps: per-sample mark/space discrimination with one-bit sliding
correlators -> digital PLL bit clock (works with a non-integer number of samples
per bit, e.g. 44.1 kHz) -> NRZI decode -> HDLC flag search and zero removal ->
FCS check. Frames that fail the FCS are counted and dropped, never returned.
"""
from __future__ import annotations

import math
import struct
import wave
from dataclasses import dataclass, field

from .ax25 import BAUD, CONTROL_UI, MARK_HZ, MAX_DIGIS, PID_NO_L3, SPACE_HZ, Ax25Error, Digi, \
    Frame, crc16_x25, decode_address, h_bit

MIN_FRAME = 7 + 7 + 2 + 2  # two addresses, control, PID, FCS
MAX_FRAME = 7 * 10 + 2 + 256 + 2


@dataclass
class DecodeStats:
    flags: int = 0
    candidates: int = 0
    bad_fcs: int = 0
    not_ui: int = 0
    frames: int = 0


class _Correlator:
    """Sliding one-bit-window I/Q correlator at a fixed frequency."""

    def __init__(self, freq: float, rate: int, n: int):
        self.w = 2 * math.pi * freq / rate
        self.n = n
        self.buf_i = [0.0] * n
        self.buf_q = [0.0] * n
        self.si = self.sq = 0.0
        self.k = 0
        self.t = 0

    def push(self, x: float) -> float:
        ph = self.w * self.t
        self.t += 1
        i, q = x * math.cos(ph), x * math.sin(ph)
        j = self.k
        self.si += i - self.buf_i[j]
        self.sq += q - self.buf_q[j]
        self.buf_i[j], self.buf_q[j] = i, q
        self.k = (j + 1) % self.n
        return self.si * self.si + self.sq * self.sq


def _bits_from_samples(samples, rate: int, positions: list[int] | None = None) -> list[int]:
    """Raw line bits (after NRZI decode) using a DPLL locked to tone transitions.
    If `positions` is given, the sample index at which each bit was decided is
    appended to it (one entry per returned bit)."""
    spb = rate / BAUD
    n = max(4, round(spb))
    mark, space = _Correlator(MARK_HZ, rate, n), _Correlator(SPACE_HZ, rate, n)
    bits: list[int] = []
    phase = 0.0          # position within the current bit, 0..spb
    last_tone = None     # tone (True = mark) of the previous decided bit
    prev = None          # previous per-sample tone decision
    for idx, x in enumerate(samples):
        d = mark.push(x) > space.push(x)
        if prev is not None and d != prev:
            # a tone transition marks a bit boundary; nudge the clock towards it
            # (the correlator delays decisions by about half a window)
            err = phase - spb / 2
            if err > spb / 2:
                err -= spb
            phase -= 0.25 * err
        prev = d
        phase += 1.0
        if phase >= spb:
            phase -= spb
            if last_tone is not None:
                bits.append(1 if d == last_tone else 0)
                if positions is not None:
                    positions.append(idx)
            last_tone = d
    return bits


def _frames_from_bits(bits: list[int], stats: DecodeStats) -> list[tuple[bytes, int]]:
    """Candidate frames with the bit index of their closing flag's last bit."""
    out: list[tuple[bytes, int]] = []
    shift = 0
    ones = 0
    cur: list[int] = []
    in_frame = False
    for bit_index, b in enumerate(bits):
        shift = ((shift >> 1) | (b << 7)) & 0xFF
        if shift == 0x7E:              # flag (LSB first: 0 1 1 1 1 1 1 0)
            stats.flags += 1
            # bits collected so far include the first 7 bits of this flag
            body = cur[:-7] if len(cur) >= 7 else []
            if in_frame and len(body) >= 8 * MIN_FRAME and len(body) % 8 == 0:
                stats.candidates += 1
                out.append((bytes(sum(body[k + i] << i for i in range(8))
                                  for k in range(0, len(body), 8)), bit_index))
            cur, ones, in_frame = [], 0, True
            continue
        if not in_frame:
            continue
        if b:
            ones += 1
            if ones > 6:               # abort / idle: seven or more ones
                cur, in_frame = [], False
                continue
            cur.append(1)
        else:
            if ones == 5:              # stuffed zero: drop it
                ones = 0
                continue
            ones = 0
            cur.append(0)
        if len(cur) > 8 * MAX_FRAME + 16:
            cur, in_frame = [], False
    return out


def parse_ui(raw: bytes) -> Frame:
    """Check FCS and parse a UI frame with up to eight digipeater addresses."""
    if len(raw) < MIN_FRAME:
        raise Ax25Error("frame too short")
    body, fcs = raw[:-2], int.from_bytes(raw[-2:], "little")
    if crc16_x25(body) != fcs:
        raise Ax25Error("bad FCS")
    dest, dssid, dlast = decode_address(body[0:7])
    if dlast:
        raise Ax25Error("address field ends after the destination")
    src, sssid, last = decode_address(body[7:14])
    path: list[Digi] = []
    pos = 14
    while not last:
        if len(path) == MAX_DIGIS:
            raise Ax25Error(f"more than {MAX_DIGIS} digipeaters")
        if pos + 7 > len(body) - 2:
            raise Ax25Error("address field runs past the frame")
        call, ssid, last = decode_address(body[pos:pos + 7])
        path.append(Digi(call, ssid, h_bit(body[pos:pos + 7])))
        pos += 7
    if len(body) < pos + 2 or body[pos] != CONTROL_UI or body[pos + 1] != PID_NO_L3:
        raise Ax25Error("not a UI frame with PID F0")
    return Frame(src=src, dest=dest, info=bytes(body[pos + 2:]), src_ssid=sssid,
                 dest_ssid=dssid, path=tuple(path))


@dataclass(frozen=True)
class TimedFrame:
    """A decoded frame and where it ended: the sample index at which the last bit
    of its closing flag was decided, and that position in seconds from the start."""
    frame: Frame
    end_sample: int
    end_s: float


def decode_samples_timed(samples, rate: int,
                         stats: DecodeStats | None = None) -> list[TimedFrame]:
    """Every frame that passes the FCS, in order, with its end position.

    Frames with identical content are all returned: repeated beacons are normal,
    and deciding what counts as a duplicate is the caller's job (PacketCapture
    uses a time window)."""
    if not isinstance(rate, int) or rate < 9600:
        raise ValueError("sample rate must be an integer >= 9600")
    st = stats if stats is not None else DecodeStats()
    positions: list[int] = []
    bits = _bits_from_samples(samples, rate, positions)
    out: list[TimedFrame] = []
    for raw, bit_index in _frames_from_bits(bits, st):
        try:
            f = parse_ui(raw)
        except Ax25Error as e:
            if "FCS" in str(e):
                st.bad_fcs += 1
            else:
                st.not_ui += 1
            continue
        end = positions[bit_index]
        out.append(TimedFrame(f, end, end / rate))
        st.frames += 1
    return out


def decode_samples(samples, rate: int, stats: DecodeStats | None = None) -> list[Frame]:
    """Every frame that passes the FCS, in order (see decode_samples_timed)."""
    return [t.frame for t in decode_samples_timed(samples, rate, stats)]


def read_wav(path: str) -> tuple[list[int], int]:
    """Mono or first channel of a PCM16 WAV file."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit PCM WAV is supported")
        ch, rate, n = w.getnchannels(), w.getframerate(), w.getnframes()
        data = w.readframes(n)
    samples = struct.unpack(f"<{len(data) // 2}h", data)
    return list(samples[::ch]), rate


def decode_wav(path: str, stats: DecodeStats | None = None) -> list[Frame]:
    samples, rate = read_wav(path)
    return decode_samples(samples, rate, stats)


def decode_wav_timed(path: str, stats: DecodeStats | None = None) -> list[TimedFrame]:
    samples, rate = read_wav(path)
    return decode_samples_timed(samples, rate, stats)
