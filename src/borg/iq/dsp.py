# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Narrowband FM from complex baseband: FIR decimation and a quadrature
discriminator (#46). Pure Python, for files and tests, not for real-time use."""
from __future__ import annotations

import cmath
import math


def lowpass_taps(n: int, cutoff: float) -> list[float]:
    """Windowed-sinc (Hamming) low-pass, `cutoff` as a fraction of the sample rate
    (0 < cutoff < 0.5), unity gain at DC, odd length `n`."""
    if not isinstance(n, int) or n < 3 or n % 2 == 0:
        raise ValueError("n must be an odd integer >= 3")
    if not 0 < cutoff < 0.5:
        raise ValueError("cutoff must be between 0 and 0.5 of the sample rate")
    m = (n - 1) / 2
    taps = []
    for i in range(n):
        x = i - m
        h = 2 * cutoff if x == 0 else math.sin(2 * math.pi * cutoff * x) / (math.pi * x)
        taps.append(h * (0.54 - 0.46 * math.cos(2 * math.pi * i / (n - 1))))
    s = sum(taps)
    return [t / s for t in taps]


def decimate(samples, factor: int, taps: list[float] | None = None) -> list[complex]:
    """Low-pass then keep every `factor`-th sample (anti-aliasing included)."""
    if not isinstance(factor, int) or factor < 1:
        raise ValueError("factor must be a positive integer")
    if factor == 1:
        return list(samples)
    taps = taps or lowpass_taps(8 * factor + 1, 0.45 / factor)
    x = list(samples)
    n = len(taps)
    out = []
    for k in range(0, len(x), factor):
        acc = 0j
        for j in range(n):
            i = k - j
            if i < 0:
                break
            acc += taps[j] * x[i]
        out.append(acc)
    return out


def fm_demod(iq, rate: float, deviation_hz: float) -> list[float]:
    """Quadrature discriminator: arg(x[n] * conj(x[n-1])), scaled so that a
    frequency offset of `deviation_hz` gives 1.0. Output has len(iq) samples."""
    if rate <= 0 or deviation_hz <= 0:
        raise ValueError("rate and deviation must be positive")
    k = rate / (2 * math.pi * deviation_hz)
    out, prev = [], None
    for z in iq:
        if prev is None or z == 0 or prev == 0:
            out.append(0.0)
        else:
            out.append(cmath.phase(z * prev.conjugate()) * k)
        prev = z
    return out


def fm_modulate(audio, rate: float, deviation_hz: float, *, offset_hz: float = 0.0,
                amplitude: float = 0.9) -> list[complex]:
    """Test-signal generator: audio in [-1, 1] -> complex baseband FM. Writes no
    device; use it to make IQ files for tests."""
    if rate <= 0 or deviation_hz <= 0:
        raise ValueError("rate and deviation must be positive")
    phase, out = 0.0, []
    for a in audio:
        phase += 2 * math.pi * (offset_hz + deviation_hz * max(-1.0, min(1.0, a))) / rate
        phase %= 2 * math.pi
        out.append(cmath.rect(amplitude, phase))
    return out


def pcm16_to_unit(samples, peak: int | None = None) -> list[float]:
    """PCM16 samples -> floats scaled by `peak` (default: the largest magnitude
    present), for feeding audio into `fm_modulate`."""
    if peak is None:
        peak = max(1, max((abs(s) for s in samples), default=1))
    elif not isinstance(peak, int) or isinstance(peak, bool) or peak <= 0:
        raise ValueError("peak must be a positive integer")
    return [s / peak for s in samples]


def iq_to_pcm16(iq, iq_rate: int, *, decim: int, deviation_hz: float,
                gain: float = 0.5) -> tuple[list[int], int]:
    """IQ -> decimated -> FM demodulated -> PCM16 audio. Returns (samples, audio_rate).
    A DC offset from a mistuned carrier is removed with a slow high-pass."""
    if not isinstance(decim, int) or isinstance(decim, bool) or decim < 1:
        raise ValueError("decim must be a positive integer")
    if (not isinstance(iq_rate, int) or isinstance(iq_rate, bool) or iq_rate <= 0
            or iq_rate % decim):
        raise ValueError("iq_rate must be a positive integer multiple of decim")
    rate = iq_rate // decim
    audio = fm_demod(decimate(iq, decim), rate, deviation_hz)
    out, dc = [], 0.0
    alpha = 1 / (rate * 0.05)          # ~50 ms DC tracker
    for a in audio:
        dc += alpha * (a - dc)
        out.append(max(-32767, min(32767, round((a - dc) * gain * 32767))))
    return out, rate
