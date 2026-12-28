# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Downmix and integer-factor downsampling for receive audio (#9).

A USB sound card typically captures at 48 kHz (often stereo); the audio engine
and the consumers behind it (#20 CW/ASR, monitor) use PCM16 mono at 8 or
16 kHz (`packet.Codec`). Standard library only, PCM16 little-endian `bytes` in
and out, like `alsa_capture.Capture.read` and `sim.pcm16`.

- `downmix(frame, channels)`: interleaved multi-channel -> mono (mean, rounded
  half to even, Python's round()).
- `Decimator(factor)`: windowed-sinc low-pass (Blackman) at 0.9 x the new
  Nyquist frequency, then keeps every `factor`-th sample. The filter state is
  carried across frames, so frame boundaries add no clicks and the output does
  not depend on how the input is split. Output is clipped to the PCM16 range.
  Delay: (taps - 1) / 2 input samples.

RX only; nothing here opens a device or touches PTT.
"""
from __future__ import annotations

import math
import sys
from array import array

MAX_FACTOR = 12


def _decode(frame) -> array:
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


def _encode(values) -> bytes:
    a = array("h", values)
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def downmix(frame, channels: int) -> bytes:
    """Interleaved PCM16 with `channels` channels -> mono, mean of the channels."""
    if isinstance(channels, bool) or not isinstance(channels, int) or not 1 <= channels <= 8:
        raise ValueError("channels must be an int 1..8")
    a = _decode(frame)
    if len(a) % channels:
        raise ValueError("frame is not a whole number of multi-channel samples")
    if channels == 1:
        return _encode(a)
    return _encode(int(round(sum(a[i:i + channels]) / channels)) for i in range(0, len(a), channels))


def lowpass_taps(factor: int, taps: int) -> list[float]:
    """Blackman-windowed sinc, cut-off 0.9 x (fs / factor / 2), unity DC gain."""
    fc = 0.9 * 0.5 / factor            # in cycles per input sample
    m = taps - 1
    h = []
    for n in range(taps):
        x = n - m / 2
        s = 2 * fc if x == 0 else math.sin(2 * math.pi * fc * x) / (math.pi * x)
        w = 0.42 - 0.5 * math.cos(2 * math.pi * n / m) + 0.08 * math.cos(4 * math.pi * n / m)
        h.append(s * w)
    g = sum(h)
    return [v / g for v in h]


class Decimator:
    def __init__(self, factor: int, taps: int | None = None):
        if isinstance(factor, bool) or not isinstance(factor, int) or not 1 <= factor <= MAX_FACTOR:
            raise ValueError(f"factor must be an int 1..{MAX_FACTOR}")
        taps = 16 * factor + 1 if taps is None else taps
        if isinstance(taps, bool) or not isinstance(taps, int) or taps < 3 or taps % 2 == 0:
            raise ValueError("taps must be an odd int >= 3")
        self.factor = factor
        self._h = lowpass_taps(factor, taps) if factor > 1 else [1.0]
        self.taps = len(self._h)                 # 1 for factor 1: no filter
        self._hist = [0] * (len(self._h) - 1)   # last input samples, oldest first
        self._phase = 0                          # input samples until the next output

    @property
    def next_offset(self) -> int:
        """Index, in the next input frame, of the input sample the next output
        sample is aligned to (before the filter delay)."""
        return self._phase

    @property
    def delay_samples(self) -> float:
        return (len(self._h) - 1) / 2

    def process(self, frame) -> bytes:
        """Mono PCM16 LE in, mono PCM16 LE at rate / factor out."""
        a = _decode(frame)
        if self.factor == 1:
            return _encode(a)
        buf = self._hist + list(a)
        h, n_h, out = self._h, len(self._h), []
        i = len(self._hist) + self._phase        # index in buf of the next output sample
        while i < len(buf):
            acc = 0.0
            base = i - n_h + 1
            for k in range(n_h):
                acc += h[k] * buf[base + k]
            out.append(max(-32768, min(32767, int(round(acc)))))
            i += self.factor
        self._phase = i - len(buf)
        self._hist = buf[len(buf) - (n_h - 1):]
        return _encode(out)
