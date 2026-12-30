# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Class of one squelch segment before CW decoding (#20).

The CW decoder (`borg.ear.cw`) does not tell speech from Morse: voice energy on
its pitch can give characters. This module looks at a whole segment and says
what kind of signal it is, so a caller can drop CW text from segments that are
not keyed tones:

    r = classify(pcm16_bytes, 16000)      # or a sequence of PCM16-scale samples
    r.kind      # "tonal_keyed" | "carrier" | "voice" | "noise" | "unknown"
    r.features  # the measured values (dict of numbers)
    r.reason    # one line of text: which rule gave the class

    c = SegmentClassifier(16000)          # streaming: feed frames, then result()
    for frame in frames:
        c.feed(frame)
    r = c.result()

Classes:
- tonal_keyed: one narrow tone on a stable frequency, switched on and off
  (CW keyed on an FM carrier, MCW, A1A after a product detector; only MCW-like
  synthetic audio was tested).
- carrier: one narrow tone on a stable frequency without keying (every on-run
  at least CARRIER_S), e.g. a 1750 Hz tone call or an unmodulated tone.
- voice: broadband, no stable single frequency, a spectrum far from flat
  (harmonics and formants), a level that swings, and an envelope with much
  of its modulation at the syllable rate (about 3-8 Hz).
- noise: broadband, flat spectrum, steady envelope; or nothing above
  SILENCE_DBFS at all.
- unknown: everything else, and segments shorter than MIN_SEGMENT_S. When in
  doubt the answer is unknown, not a guess: no probability is given.

Method (no audio is kept, only a few numbers per block):
1. 16 kHz input is low-passed with [1, 2, 1] / 4 and decimated to 8 kHz.
2. Blocks of BLOCK_N = 256 samples (32 ms, no overlap), Hann window, FFT; bins
   are 31.25 Hz wide. Per block: level (dBFS), energy in BAND_HZ, the strongest
   bin in TONE_HZ, the share of the band energy within one bin of it
   ("concentration") and the spectral flatness over the band.
3. A block is tonal if its concentration is at least CONC_TONE and its peak is
   one tone, not a harmonic series (PURE_DB, SIDE_NOISE_DB). The segment's
   tone frequency is the most common peak bin of the tonal blocks; tonal
   blocks within one bin of it are "on". Stability is the share of tonal
   blocks that are on.
4. On-runs (single-block gaps bridged) give the keying: runs shorter than
   CARRIER_S count as elements.
5. Without a stable tone: level depth (p90 - p10 of the blocks above
   SILENCE_DBFS), median flatness of the loud blocks and the share of the
   envelope's modulation energy in SYLLABLE_HZ decide voice, noise or unknown.

All thresholds are named constants below, chosen on synthetic signals only
(tests/test_ear_segclass.py). They are not measured on the FM audio of a real
receiver. Stage A (ADR-0016).

RX only. No device, no storage, no transmission.
"""
from __future__ import annotations

import cmath
import math
import sys
from array import array
from dataclasses import dataclass, field

CLASSIFIER_VERSION = "1"           # bump when the class of a given input can change
KINDS = ("tonal_keyed", "carrier", "voice", "noise", "unknown")
RATES = (8000, 16000)
WORK_RATE = 8000
BLOCK_N = 256                      # 32 ms at 8 kHz, bins of 31.25 Hz
BLOCK_S = BLOCK_N / WORK_RATE
BAND_HZ = (200.0, 3400.0)          # voice band of an FM receiver's audio
TONE_HZ = (250.0, 2600.0)          # where a CW pitch or a tone call can be (1750 Hz included)
MAX_BLOCKS = 4096                  # about 131 s; later blocks are counted, not analysed

# A pure tone in a Hann window puts more than 90 % of its energy into the peak
# bin and its two neighbours, wherever it falls between bins. A tone 0 dB above
# white noise over the whole 4 kHz band still holds about half of the band
# energy there; a bin of white noise holds under 0.1. The strongest harmonic of
# the synthetic voice often holds more than this too, so concentration alone
# does not separate voice (see the next two).
CONC_TONE = 0.45
# One tone, not a harmonic series: outside +/- SIDE_BINS of the peak, the
# strongest bin of the band is either far below the peak (PURE_DB: a clean
# tone; the synthetic voice stays under about 19 dB in 80 % of its blocks) or
# looks like noise, i.e. stands at most SIDE_NOISE_DB above the band's median
# bin. The largest of about 100 bins of white noise is about 8 dB above their
# median; a voice harmonic between formants stands about 17-35 dB above it.
SIDE_BINS = 3
PURE_DB = 20.0
SIDE_NOISE_DB = 14.0
# Share of tonal blocks that sit on the segment's tone frequency (+/- 1 bin).
# A keyed tone or a carrier is on one frequency; voice harmonics wander with
# the pitch of the voice. Every synthetic Morse and carrier signal gave 1.0.
STABLE_MIN = 0.9
MIN_TONE_BLOCKS = 4                # at least about 0.13 s of tone
# Share of the segment's blocks above SILENCE_DBFS that are on: a few tonal
# blocks inside a long stretch of voice are no keyed tone.
TONE_SHARE_MIN = 0.15
# A run of tone at least this long is not a Morse element (same as the CW
# decoder's carrier_s): the slowest dash in practice is well under 1 s.
CARRIER_S = 1.0
MIN_ELEMENTS = 3                   # on-runs shorter than CARRIER_S for "keyed"
MIN_SEGMENT_S = 0.4                # shorter segments are unknown
SILENCE_DBFS = -60.0               # blocks below this are silence
LOUD_DB = 10.0                     # "loud" blocks: within this of the p90 level
# Voice: the level swings with the syllables (p90 - p10 of the blocks above
# SILENCE_DBFS) ...
VOICE_DEPTH_DB = 12.0
# ... the spectrum of the loud blocks is far from flat (harmonics, formants);
# white noise in one periodogram gives a flatness of about 0.56 ...
VOICE_FLAT_MAX = 0.25
# ... and much of the envelope's modulation (0.5-15 Hz) lies at the syllable
# rate, 2.5-9 Hz. This is the weakest of the three: an envelope with a flat
# modulation spectrum already puts about 45 % there (6.5 of 14.5 Hz). It only
# keeps slow swells (a fading carrier, a squelch pumping at 1 Hz) out of
# "voice"; depth and flatness carry the decision.
SYLLABLE_HZ = (2.5, 9.0)
MOD_HZ = (0.5, 15.0)
SYLLABLE_SHARE_MIN = 0.3
MIN_VOICE_S = 1.0                  # the syllable rate needs about a second
ENV_CHUNK = 64                     # envelope chunk for the modulation spectrum (2.05 s)
# Noise: steady level and a flat spectrum.
NOISE_DEPTH_DB = 6.0
NOISE_FLAT_MIN = 0.35
FLOOR_DB = -120.0


@dataclass(frozen=True)
class Result:
    kind: str
    features: dict = field(default_factory=dict)
    reason: str = ""

    def as_dict(self) -> dict:
        return {"kind": self.kind, "reason": self.reason, "features": dict(self.features),
                "version": CLASSIFIER_VERSION}


def _fft_tables(n):
    bits = n.bit_length() - 1
    rev = [int(format(i, f"0{bits}b")[::-1], 2) for i in range(n)]
    tw = [cmath.exp(-2j * math.pi * k / n) for k in range(n // 2)]
    return rev, tw


_REV, _TW = _fft_tables(BLOCK_N)
_HANN = [0.5 - 0.5 * math.cos(2 * math.pi * i / BLOCK_N) for i in range(BLOCK_N)]
_BIN_HZ = WORK_RATE / BLOCK_N
_B_LO, _B_HI = int(math.ceil(BAND_HZ[0] / _BIN_HZ)), int(BAND_HZ[1] / _BIN_HZ)
_T_LO, _T_HI = int(math.ceil(TONE_HZ[0] / _BIN_HZ)), int(TONE_HZ[1] / _BIN_HZ)


def _power_spectrum(x):
    """|FFT|^2 of one windowed block (bins 0..N/2), iterative radix 2."""
    n = BLOCK_N
    a = [complex(x[_REV[i]] * _HANN[_REV[i]]) for i in range(n)]
    size = 2
    while size <= n:
        half, step = size // 2, n // size
        for start in range(0, n, size):
            k = 0
            for j in range(start, start + half):
                t = _TW[k] * a[j + half]
                a[j + half] = a[j] - t
                a[j] = a[j] + t
                k += step
        size *= 2
    return [(v.real * v.real + v.imag * v.imag) for v in a[: n // 2 + 1]]


def _pcm(frame):
    if isinstance(frame, (bytes, bytearray, memoryview)):
        b = bytes(frame)
        if len(b) % 2:
            raise ValueError("PCM16 frame with an odd number of bytes")
        a = array("h")
        a.frombytes(b)
        if sys.byteorder == "big":
            a.byteswap()
        return a
    try:
        vals = [float(v) for v in frame]
    except (TypeError, ValueError):
        raise ValueError("frame must be PCM16 LE bytes or a sequence of numbers") from None
    if any(not math.isfinite(v) for v in vals):
        raise ValueError("samples must be finite")
    return vals


def _pct(vals, q):
    s = sorted(vals)
    return s[min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))]


def _r(v, nd=3):
    return None if v is None else round(v, nd)


class SegmentClassifier:
    """Streaming form of classify(): feed() frames of one segment, then result()."""

    def __init__(self, rate: int):
        if rate not in RATES:
            raise ValueError(f"rate must be one of {RATES}")
        self.rate = rate
        self._dec = rate // WORK_RATE
        self._hist = [0.0, 0.0]          # last two input samples for the [1, 2, 1] filter
        self._phase = 0
        self._buf = []
        # per block: (level dBFS, peak bin, concentration (0 unless one pure tone), flatness)
        self._blocks = []
        self.samples = 0
        self.skipped_blocks = 0

    def feed(self, frame) -> None:
        x = _pcm(frame)
        self.samples += len(x)
        if self._dec == 2:
            h1, h2 = self._hist
            out = []
            ph = self._phase
            for v in x:
                if ph:
                    out.append((v + 2 * h1 + h2) * 0.25)
                h2, h1 = h1, v
                ph ^= 1
            self._hist, self._phase = [h1, h2], ph
            x = out
        buf = self._buf
        buf.extend(x)
        while len(buf) >= BLOCK_N:
            self._block(buf[:BLOCK_N])
            del buf[:BLOCK_N]

    def _block(self, x):
        if len(self._blocks) >= MAX_BLOCKS:
            self.skipped_blocks += 1
            return
        ms = sum(v * v for v in x) / BLOCK_N
        level = FLOOR_DB if ms <= 0 else max(FLOOR_DB, 10 * math.log10(ms / 1073741824.0))
        if level < SILENCE_DBFS:
            self._blocks.append((level, None, 0.0, None))
            return
        p = _power_spectrum(x)
        band = p[_B_LO:_B_HI + 1]
        e = sum(band)
        if e <= 0:
            self._blocks.append((level, None, 0.0, None))
            return
        k = max(range(_T_LO, _T_HI + 1), key=p.__getitem__)
        conc = (p[k - 1] + p[k] + p[k + 1]) / e
        lo, hi = k - SIDE_BINS - _B_LO, k + SIDE_BINS + 1 - _B_LO
        side = max(max(band[:max(0, lo)], default=0.0), max(band[max(0, hi):], default=0.0))
        med = sorted(band)[len(band) // 2]
        if side <= 0:                         # nothing beside the peak: a clean tone
            pure = True
        else:
            purity = 10 * math.log10(max(p[k], 1e-30) / side)
            side_db = 99.0 if med <= 0 else 10 * math.log10(side / med)
            pure = purity >= PURE_DB or side_db <= SIDE_NOISE_DB
        tiny = e * 1e-12 / len(band)
        flat = math.exp(sum(math.log(v + tiny) for v in band) / len(band)) / (e / len(band))
        self._blocks.append((level, k, conc if pure else 0.0, flat))

    def result(self) -> Result:
        blocks = self._blocks
        dur = self.samples / self.rate
        f = {"duration_s": _r(dur), "blocks": len(blocks)}
        if self.skipped_blocks:
            f["blocks_not_analysed"] = self.skipped_blocks
        if dur < MIN_SEGMENT_S or len(blocks) < 2:
            return Result("unknown", f, f"segment of {dur:.2f} s is shorter than {MIN_SEGMENT_S} s")
        active = [b for b in blocks if b[0] >= SILENCE_DBFS]
        f["active_share"] = _r(len(active) / len(blocks))
        if not active:
            return Result("noise", f, f"no block above {SILENCE_DBFS:.0f} dBFS (silence)")
        levels = [b[0] for b in active]
        f["level_p90_dbfs"] = _r(_pct(levels, 0.9), 1)

        # -- one stable narrow tone? ----------------------------------------
        tonal = [b for b in active if b[2] >= CONC_TONE]
        f["tonal_share"] = _r(len(tonal) / len(active))
        if len(tonal) >= MIN_TONE_BLOCKS:
            counts = {}
            for b in tonal:
                counts[b[1]] = counts.get(b[1], 0) + 1
            # most common peak bin, with its neighbours (a tone between two bins)
            k0 = max(counts, key=lambda k: (counts.get(k - 1, 0) + counts[k] + counts.get(k + 1, 0),
                                            counts[k]))
            on = [b[1] is not None and b[2] >= CONC_TONE and abs(b[1] - k0) <= 1 for b in blocks]
            n_on = sum(on)
            stability = n_on / len(tonal)
            f.update(tone_hz=round(k0 * _BIN_HZ, 1), stability=_r(stability),
                     on_share=_r(n_on / len(active)))
            if stability >= STABLE_MIN and n_on / len(active) >= TONE_SHARE_MIN:
                runs = self._runs(on)
                short = [r for r in runs if r * BLOCK_S < CARRIER_S]
                longest = max(runs) * BLOCK_S
                f.update(on_runs=len(runs), element_runs=len(short), longest_run_s=_r(longest),
                         duty=_r(n_on / len(blocks)))
                if len(short) >= MIN_ELEMENTS:
                    return Result("tonal_keyed", f,
                                  f"stable tone at {f['tone_hz']:.0f} Hz, {len(short)} keyed "
                                  f"elements shorter than {CARRIER_S} s")
                if longest >= CARRIER_S:
                    return Result("carrier", f,
                                  f"stable tone at {f['tone_hz']:.0f} Hz, {len(runs)} run(s), "
                                  f"longest {longest:.1f} s, no keying")
                return Result("unknown", f,
                              f"stable tone at {f['tone_hz']:.0f} Hz but only {len(short)} "
                              f"element(s): too few to call it keyed")
            if stability >= STABLE_MIN:
                # A tone on one frequency, but in few blocks: weak, or short against the
                # rest. Not noise and not voice: say so instead of guessing.
                return Result("unknown", f,
                              f"stable tone at {f['tone_hz']:.0f} Hz in only {n_on / len(active):.0%} "
                              f"of the blocks (under {TONE_SHARE_MIN:.0%}): weak or rare")

        # -- broadband: voice or noise ----------------------------------------
        p90 = _pct(levels, 0.9)
        depth = p90 - _pct(levels, 0.1)
        loud = [b[3] for b in active if b[0] >= p90 - LOUD_DB and b[3] is not None]
        flat = _pct(loud, 0.5) if loud else None
        syl = self._syllable_share(blocks)
        f.update(depth_db=_r(depth, 1), flatness=_r(flat), syllable_share=_r(syl))
        tone_note = "" if len(tonal) < MIN_TONE_BLOCKS else \
            f" (tone at {f['tone_hz']:.0f} Hz not stable or too rare)"
        if flat is not None and flat <= VOICE_FLAT_MAX and depth >= VOICE_DEPTH_DB \
                and syl is not None and syl >= SYLLABLE_SHARE_MIN and dur >= MIN_VOICE_S:
            return Result("voice", f, f"no stable tone{tone_note}; uneven spectrum "
                          f"(flatness {flat:.2f}), level swings {depth:.0f} dB, "
                          f"{syl:.0%} of the envelope modulation at the syllable rate")
        if flat is not None and flat >= NOISE_FLAT_MIN and depth < NOISE_DEPTH_DB:
            return Result("noise", f, f"no stable tone{tone_note}; flat spectrum "
                          f"(flatness {flat:.2f}) and steady level ({depth:.0f} dB)")
        return Result("unknown", f, f"no stable tone{tone_note}; neither voice nor noise "
                      f"by the rules (flatness {flat if flat is None else round(flat, 2)}, "
                      f"depth {depth:.0f} dB, syllable share {syl if syl is None else round(syl, 2)})")

    @staticmethod
    def _runs(on):
        """Lengths of the on-runs in blocks; a gap of a single block is bridged."""
        on = list(on)
        for i in range(1, len(on) - 1):
            if not on[i] and on[i - 1] and on[i + 1]:
                on[i] = True
        runs, n = [], 0
        for v in on:
            if v:
                n += 1
            elif n:
                runs.append(n)
                n = 0
        if n:
            runs.append(n)
        return runs

    @staticmethod
    def _syllable_share(blocks):
        """Share of the envelope's modulation energy (MOD_HZ) that lies in SYLLABLE_HZ.
        The envelope is the block level in dB, clamped 50 dB under its maximum; its
        spectrum is averaged over chunks of ENV_CHUNK blocks (about 2 s, 0.5 Hz steps)."""
        n = len(blocks)
        if n * BLOCK_S < MIN_VOICE_S:
            return None
        top = max(b[0] for b in blocks)
        env_all = [max(b[0], top - 50.0) for b in blocks]
        m = min(n, ENV_CHUNK)
        fs = 1 / BLOCK_S
        ks = [k for k in range(1, m // 2 + 1) if MOD_HZ[0] <= k * fs / m <= MOD_HZ[1]]
        tot = syl = 0.0
        for start in range(0, n - m + 1, m):
            env = env_all[start:start + m]
            mean = sum(env) / m
            env = [v - mean for v in env]
            for k in ks:
                w = 2 * math.pi * k / m
                re = sum(v * math.cos(w * i) for i, v in enumerate(env))
                im = sum(v * math.sin(w * i) for i, v in enumerate(env))
                pw = re * re + im * im
                tot += pw
                if SYLLABLE_HZ[0] <= k * fs / m <= SYLLABLE_HZ[1]:
                    syl += pw
        return None if tot <= 0 else syl / tot


def classify(pcm_or_samples, rate: int) -> Result:
    """Class of one whole segment: PCM16 LE bytes, or a sequence of samples on the
    PCM16 scale (full scale 32768), mono, at 8 or 16 kHz."""
    c = SegmentClassifier(rate)
    c.feed(pcm_or_samples)
    return c.result()
