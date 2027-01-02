# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Analogue FM voice from instantaneous RSSI on a filter slope (#358), offline.

Idea of #358: an SX1262 (Heltec V3) in continuous GFSK receive is tuned so the
FM carrier sits on one flank of its receive filter. Frequency deviation then
moves the carrier up and down that flank, so the instantaneous RSSI
(GetRssiInst, 0x15: RSSI = -raw/2 dBm, 0.5 dB steps) follows the audio. The
ESP32 samples RSSI with timestamps; this module reads those samples offline.

Stage A (ADR-0016): everything here runs on recorded or simulated data. The
simulator only shows that the chain works on its own model; it says nothing
about a real receiver. No radio is touched, nothing is transmitted.

Raw format ``borg.rssi-capture`` v1 (text, one sample per line):

    # borg.rssi-capture 1
    # key=value            optional metadata lines (freq_hz, bw_hz, note, ...)
    <t_us> <raw>            t_us: integer microseconds, strictly increasing;
                            raw: GetRssiInst byte 0..255

Chain (``demodulate``): raw -> dBm (-raw/2) -> uniform grid at the output rate
by linear interpolation over the timestamps (a gap longer than MAX_GAP_S is
filled with the mean of the whole capture and counted) -> DC removal -> speech band
(2nd-order high-pass 300 Hz and low-pass 3000 Hz, each applied twice) ->
optional de-emphasis (first order, time constant in us) -> float samples.
``to_wav8`` writes 8-bit unsigned PCM mono, normalised to the peak.

The tone check (``tone_snr_db``) compares the Goertzel power at the test tone
with the median power of 24 bins spread over 300..3000 Hz away from the tone
and its second harmonic. ``sweep_flank`` takes the mean RSSI per tuning offset
of an unmodulated carrier (experiment 2 of #358) and picks the steepest flank.
"""
from __future__ import annotations

import math
import random
import statistics
import wave
from dataclasses import dataclass, field

FORMAT = "borg.rssi-capture"
FORMAT_VERSION = 1
RSSI_STEP_DB = 0.5              # GetRssiInst: RSSI = -raw / 2 dBm
MAX_SAMPLES = 20_000_000        # a capture larger than this is refused
MAX_GAP_S = 0.005               # longer gaps are filled with the mean and counted
BAND_LOW_HZ = 300.0
BAND_HIGH_HZ = 3000.0


class CaptureError(ValueError):
    pass


@dataclass
class Capture:
    t_us: list = field(default_factory=list)     # int microseconds, strictly increasing
    raw: list = field(default_factory=list)      # int 0..255
    meta: dict = field(default_factory=dict)

    def dbm(self) -> list:
        return [-r * RSSI_STEP_DB for r in self.raw]

    def check(self) -> "Capture":
        if len(self.t_us) != len(self.raw) or len(self.raw) < 2:
            raise CaptureError("need at least two samples with one timestamp each")
        if len(self.raw) > MAX_SAMPLES:
            raise CaptureError(f"more than {MAX_SAMPLES} samples")
        for i, (t, r) in enumerate(zip(self.t_us, self.raw)):
            if not (isinstance(t, int) and isinstance(r, int) and 0 <= r <= 255 and t >= 0):
                raise CaptureError(f"sample {i}: t_us must be an int >= 0, raw an int 0..255")
            if i and t <= self.t_us[i - 1]:
                raise CaptureError(f"sample {i}: timestamps must increase strictly")
        return self


# -- file format ------------------------------------------------------------------------
def write_capture(cap: Capture, path) -> None:
    cap.check()
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write(f"# {FORMAT} {FORMAT_VERSION}\n")
        for k in sorted(cap.meta):
            v = str(cap.meta[k])
            if not k.isidentifier() or "\n" in v or not v.isascii():
                raise CaptureError(f"bad metadata {k!r}")
            f.write(f"# {k}={v}\n")
        for t, r in zip(cap.t_us, cap.raw):
            f.write(f"{t} {r}\n")


def read_capture(path) -> Capture:
    """Strict reader: a wrong header, a bad line or a broken timestamp order refuses the file."""
    cap = Capture()
    with open(path, "r", encoding="ascii", errors="strict") as f:
        first = f.readline().rstrip("\n")
        if first != f"# {FORMAT} {FORMAT_VERSION}":
            raise CaptureError(f"first line must be '# {FORMAT} {FORMAT_VERSION}'")
        for n, line in enumerate(f, 2):
            line = line.rstrip("\n")
            if line.startswith("# "):
                k, sep, v = line[2:].partition("=")
                if not sep or not k.isidentifier():
                    raise CaptureError(f"line {n}: metadata must be '# key=value'")
                cap.meta[k] = v
                continue
            parts = line.split(" ")
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                raise CaptureError(f"line {n}: expected '<t_us> <raw>'")
            cap.t_us.append(int(parts[0]))
            cap.raw.append(int(parts[1]))
            if len(cap.raw) > MAX_SAMPLES:
                raise CaptureError(f"more than {MAX_SAMPLES} samples")
    return cap.check()


# -- simulation -------------------------------------------------------------------------
def filter_db(offset_hz: float, bw_hz: float, order: int = 4) -> float:
    """Model receive filter: Butterworth magnitude of the given order, -3 dB at +-bw/2."""
    return -10.0 * math.log10(1.0 + (2.0 * offset_hz / bw_hz) ** (2 * order))


def simulate(*, seconds: float = 1.0, rate: float = 12_000.0, carrier_offset_hz: float,
             bw_hz: float = 11_700.0, tone_hz: float | None = 1000.0, deviation_hz: float = 2500.0,
             audio=None, audio_rate: float | None = None, level_dbm: float = -60.0,
             noise_db: float = 0.5, jitter_us: float = 5.0, drop_rate: float = 0.0,
             seed: int = 1) -> Capture:
    """RSSI samples of an FM carrier at ``carrier_offset_hz`` from the receive centre.

    Modulation: a sine of ``tone_hz`` (None: unmodulated carrier) or ``audio`` (floats in
    -1..1 at ``audio_rate``), with peak deviation ``deviation_hz``. Noise is Gaussian in dB,
    the sample clock has Gaussian jitter, and ``drop_rate`` of the samples is lost. The
    output is quantised to 0.5 dB steps like GetRssiInst. Deterministic for a seed."""
    if rate <= 0 or seconds <= 0 or bw_hz <= 0:
        raise ValueError("rate, seconds and bw_hz must be positive")
    rnd = random.Random(seed)
    n = int(seconds * rate)
    cap = Capture(meta={"source": "simulation", "rate_hz": f"{rate:g}", "bw_hz": f"{bw_hz:g}",
                        "offset_hz": f"{carrier_offset_hz:g}"})
    period_us = 1e6 / rate
    last = -1
    for i in range(n):
        t = i / rate
        if audio is not None:
            k = min(int(t * audio_rate), len(audio) - 1)
            m = audio[k]
        elif tone_hz is not None:
            m = math.sin(2 * math.pi * tone_hz * t)
        else:
            m = 0.0
        p = level_dbm + filter_db(carrier_offset_hz + deviation_hz * m, bw_hz) + rnd.gauss(0, noise_db)
        raw = max(0, min(255, round(-p / RSSI_STEP_DB)))
        t_us = round(i * period_us + rnd.gauss(0, jitter_us))
        if t_us <= last:
            t_us = last + 1
        if drop_rate and rnd.random() < drop_rate:
            continue
        cap.t_us.append(t_us)
        cap.raw.append(raw)
        last = t_us
    return cap.check()


# -- timing -----------------------------------------------------------------------------
def timing(cap: Capture) -> dict:
    """Measured sample rate (from the mean interval), jitter (standard deviation of the
    interval) and gaps (intervals over 1.5 times the median)."""
    d = [b - a for a, b in zip(cap.t_us, cap.t_us[1:])]
    med = statistics.median(d)
    span = cap.t_us[-1] - cap.t_us[0]
    return {"samples": len(cap.raw), "rate_hz": (len(d) / span) * 1e6,
            "interval_us_median": med, "jitter_us": statistics.pstdev(d),
            "gaps": sum(1 for x in d if x > 1.5 * med), "longest_gap_us": max(d)}


# -- demodulation -----------------------------------------------------------------------
def _biquad(x, b, a):
    y, x1, x2, y1, y2 = [], 0.0, 0.0, 0.0, 0.0
    for v in x:
        o = b[0] * v + b[1] * x1 + b[2] * x2 - a[1] * y1 - a[2] * y2
        x2, x1, y2, y1 = x1, v, y1, o
        y.append(o)
    return y


def _rbj(kind: str, f0: float, rate: float, q: float = 1 / math.sqrt(2)):
    w = 2 * math.pi * f0 / rate
    alpha, cw = math.sin(w) / (2 * q), math.cos(w)
    if kind == "lp":
        b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]
    else:
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
    a0 = 1 + alpha
    return [v / a0 for v in b], [1.0, -2 * cw / a0, (1 - alpha) / a0]


def demodulate(cap: Capture, rate: float = 8000.0, *, deemphasis_us: float | None = None,
               invert: bool = False) -> tuple[list, dict]:
    """Audio (floats) at ``rate`` from a capture, and a report with timing and gap counts.

    On the lower flank a rising frequency raises the RSSI, on the upper flank it lowers
    it: ``invert`` flips the sign so both flanks give the same polarity."""
    cap.check()
    t0, t1 = cap.t_us[0], cap.t_us[-1]
    n = int((t1 - t0) / 1e6 * rate)
    if n < 2:
        raise CaptureError("capture shorter than two output samples")
    p = cap.dbm()
    mean = statistics.fmean(p)
    out, j, filled = [], 0, 0
    for i in range(n):
        t = t0 + i * 1e6 / rate
        while j + 1 < len(cap.t_us) - 1 and cap.t_us[j + 1] <= t:
            j += 1
        ta, tb = cap.t_us[j], cap.t_us[j + 1]
        if tb - ta > MAX_GAP_S * 1e6:
            out.append(mean)
            filled += 1
            continue
        w = (t - ta) / (tb - ta)
        out.append(p[j] + w * (p[j + 1] - p[j]))
    x = [v - mean for v in out]
    for kind, f0 in (("hp", BAND_LOW_HZ), ("hp", BAND_LOW_HZ), ("lp", BAND_HIGH_HZ), ("lp", BAND_HIGH_HZ)):
        if f0 < rate / 2:
            x = _biquad(x, *_rbj(kind, f0, rate))
    if deemphasis_us:
        a = 1.0 - math.exp(-1.0 / (rate * deemphasis_us * 1e-6))
        y, s = [], 0.0
        for v in x:
            s += a * (v - s)
            y.append(s)
        x = y
    if invert:
        x = [-v for v in x]
    rep = timing(cap)
    rep.update(out_rate_hz=rate, out_samples=n, filled_samples=filled)
    return x, rep


# -- checks -----------------------------------------------------------------------------
def _goertzel(x, rate, f):
    w = 2 * math.pi * f / rate
    c = 2 * math.cos(w)
    s1 = s2 = 0.0
    for v in x:
        s1, s2 = v + c * s1 - s2, s1
    return s1 * s1 + s2 * s2 - c * s1 * s2


def tone_snr_db(x, rate: float, tone_hz: float, *, skip_s: float = 0.05) -> float:
    """Tone power over the median power of reference bins in the speech band, in dB.
    The first ``skip_s`` seconds (filter settling) are left out."""
    x = x[int(skip_s * rate):]
    refs = [BAND_LOW_HZ + k * (BAND_HIGH_HZ - BAND_LOW_HZ) / 23 for k in range(24)]
    refs = [f for f in refs if abs(f - tone_hz) > 150 and abs(f - 2 * tone_hz) > 150]
    ref = statistics.median(_goertzel(x, rate, f) for f in refs)
    sig = _goertzel(x, rate, tone_hz)
    return 10 * math.log10(max(sig, 1e-30) / max(ref, 1e-30))


def sweep_flank(points) -> dict:
    """Steepest flank from (offset_hz, mean_dbm) points of an unmodulated carrier.

    Returns the offset with the largest |slope| in dB/kHz on each side of the peak and
    the measured -3 dB width. Needs at least five points with distinct offsets."""
    pts = sorted((float(f), float(v)) for f, v in points)
    if len(pts) < 5 or len({f for f, _ in pts}) != len(pts):
        raise ValueError("need at least five points with distinct offsets")
    peak = max(range(len(pts)), key=lambda i: pts[i][1])
    top = pts[peak][1]
    slopes = []
    for (fa, va), (fb, vb) in zip(pts, pts[1:]):
        slopes.append(((fa + fb) / 2, (vb - va) / ((fb - fa) / 1000.0)))
    low = [s for s in slopes if s[0] < pts[peak][0]]
    high = [s for s in slopes if s[0] > pts[peak][0]]
    inside = [f for f, v in pts if v >= top - 3.0]
    return {"peak_offset_hz": pts[peak][0], "peak_dbm": top,
            "width_3db_hz": max(inside) - min(inside),
            "lower_flank": max(low, key=lambda s: s[1]) if low else None,
            "upper_flank": min(high, key=lambda s: s[1]) if high else None}


def to_wav8(x, rate: float, path) -> dict:
    """8-bit unsigned PCM mono, normalised to the peak (silence stays at 128)."""
    peak = max((abs(v) for v in x), default=0.0)
    scale = 127.0 / peak if peak else 0.0
    data = bytes(max(0, min(255, round(128 + v * scale))) for v in x)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(int(rate))
        w.writeframes(data)
    return {"frames": len(data), "rate_hz": int(rate), "peak": peak}
