# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""SPECTRUM workspace data for the COMMAND DECK (#275): GET /v0/spectrum.

Contract ``borg.core.spectrum-view`` 0.1. Stage A (ADR-0016): read-only.

The view is one power spectrum (dBFS per bin, Hann window, a few frames
averaged) of complex baseband samples, with centre frequency, span, bin width
and the time it was computed. The deck draws it as a static SVG trace.

Source: the core has no live spectrum source. The waterfall of the RX monitor
(tools/rx_monitor.py) is drawn in the browser from the sound card and never
reaches the core, and there is no SDR backend. So the only backends are:

  * ``SyntheticSpectrum``: deterministic test tones in noise, generated in
    memory (``backend.kind`` ``synthetic``);
  * ``IqFileSpectrum``: the start of a recorded IQ file read with
    ``borg.iq.read_iq`` (#46, ``backend.kind`` ``iq-file``); sample rate and
    centre frequency come from the operator, because the files carry none.

Both report ``source`` ``"simulation"``: neither is the station's receiver
now. ``SOURCES`` holds the only value this build knows; a backend that
reports anything else (also ``"live"``) is refused as an error.

Fail safe: no backend, a backend error, a source kind other than simulation,
or samples, rates or bins out of bounds give ``available`` false,
``display_state`` ``UNAVAILABLE/RX``, no bins and no frequencies. Nothing here
tunes, records or keys: every action is disabled with its reason.
"""
from __future__ import annotations

import cmath
import math
import os
import random
from datetime import datetime, timezone

from borg.iq import FORMATS, read_iq

CONTRACT = "borg.core.spectrum-view"
VERSION = "0.1"
UNAVAILABLE_RX = "UNAVAILABLE/RX"
SIMULATION = "SIMULATION"
SOURCES = ("simulation",)  # no live source exists in this build
MIN_BINS = 64
MAX_BINS = 4096
DEFAULT_BINS = 1024
FRAMES = 4               # frames averaged per spectrum
MAX_RATE_HZ = 100_000_000
MAX_CENTRE_HZ = 10_000_000_000
FLOOR_DB = -150.0
DECK_REASON = ("COMMAND DECK is read-only (stage A, #275): the spectrum is a simulation "
               "display with no tune, record or TX path")
ACTIONS = (
    ("tune-to-peak", "Tune to peak", "tune"),
    ("record", "Record IQ", "write"),
)
_ACTION_REASON = {
    "tune-to-peak": "tuning needs a command envelope and lease (ADR-0008), not offered here",
    "record": "the core has no recording path; recordings are made outside the deck",
}


class SpectrumUnavailable(Exception):
    """The spectrum cannot be shown; the message is a short fixed reason."""


def check_bins(bins) -> int:
    """A power of two MIN_BINS..MAX_BINS; ValueError otherwise."""
    if (not isinstance(bins, int) or isinstance(bins, bool) or not MIN_BINS <= bins <= MAX_BINS
            or bins & (bins - 1)):
        raise ValueError(f"bins must be a power of two {MIN_BINS}..{MAX_BINS}")
    return bins


def _check_rate_centre(rate_hz, centre_hz) -> None:
    for name, v, lo, hi in (("rate_hz", rate_hz, 1, MAX_RATE_HZ),
                            ("centre_hz", centre_hz, 0, MAX_CENTRE_HZ)):
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            raise ValueError(f"{name} must be an integer {lo}..{hi}")


def fft(x: list) -> list:
    """Iterative radix-2 FFT; ``len(x)`` must be a power of two."""
    n = len(x)
    if n == 0 or n & (n - 1):
        raise ValueError("FFT length must be a power of two")
    a = list(x)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            a[i], a[j] = a[j], a[i]
    size = 2
    while size <= n:
        w = cmath.exp(-2j * math.pi / size)
        half = size // 2
        for start in range(0, n, size):
            t = 1 + 0j
            for k in range(start, start + half):
                u, v = a[k], a[k + half] * t
                a[k], a[k + half] = u + v, u - v
                t *= w
        size *= 2
    return a


def power_db(samples: list, bins: int) -> list:
    """Averaged power spectrum in dBFS, DC in the middle (bin bins // 2).

    Hann window, normalised so that a full-scale complex tone exactly on a bin
    gives 0 dBFS. Uses up to FRAMES whole frames of ``bins`` samples."""
    frames = min(FRAMES, len(samples) // bins)
    if frames < 1:
        raise SpectrumUnavailable("fewer samples than one FFT frame")
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / bins) for i in range(bins)]
    norm = sum(win) ** 2
    acc = [0.0] * bins
    for f in range(frames):
        seg = samples[f * bins:(f + 1) * bins]
        for k, z in enumerate(fft([s * w for s, w in zip(seg, win)])):
            acc[k] += abs(z) ** 2
    out = []
    half = bins // 2
    for k in range(bins):
        p = acc[(k + half) % bins] / (frames * norm)  # fftshift: lowest frequency first
        out.append(round(max(FLOOR_DB, 10 * math.log10(p)) if p > 0 else FLOOR_DB, 1))
    return out


class SyntheticSpectrum:
    """Deterministic test signal: two tones exactly on bins in Gaussian noise
    (about -85 dBFS per bin at 1024 bins). Generated in memory; no device."""

    kind = "synthetic"
    source = "simulation"

    def __init__(self, bins: int = DEFAULT_BINS, rate_hz: int = 48_000, centre_hz: int = 0,
                 seed: int = 275):
        _check_rate_centre(rate_hz, centre_hz)
        self.bins, self.rate_hz, self.centre_hz, self.seed = check_bins(bins), rate_hz, centre_hz, seed
        # (offset in bins from the centre, amplitude): -20 dBFS and -40 dBFS.
        self.tones = ((bins // 8, 0.1), (-bins // 4, 0.01))

    def read(self) -> tuple:
        rng = random.Random(self.seed)
        n = self.bins * FRAMES
        out = []
        for i in range(n):
            z = complex(rng.gauss(0, 1e-3), rng.gauss(0, 1e-3))
            for k, amp in self.tones:
                z += amp * cmath.exp(2j * math.pi * k * i / self.bins)
            out.append(z)
        return self.centre_hz, self.rate_hz, out


class IqFileSpectrum:
    """The first FRAMES * bins samples of a recorded IQ file (borg.iq.read_iq).
    Opened read-only for each read; never created or changed."""

    kind = "iq-file"
    source = "simulation"

    def __init__(self, path, fmt: str, rate_hz: int, centre_hz: int, bins: int = DEFAULT_BINS):
        if fmt not in FORMATS:
            raise ValueError(f"format must be one of {FORMATS}")
        _check_rate_centre(rate_hz, centre_hz)
        self.path = os.path.abspath(os.fspath(path))
        self.fmt, self.rate_hz, self.centre_hz, self.bins = fmt, rate_hz, centre_hz, check_bins(bins)

    def read(self) -> tuple:
        if not os.path.isfile(self.path):
            raise SpectrumUnavailable("IQ file not found")
        samples = read_iq(self.path, self.fmt, max_samples=self.bins * FRAMES)
        return self.centre_hz, self.rate_hz, samples


def available(reader) -> bool:
    """True when a spectrum can be computed right now (for the module manifest)."""
    return view(reader)["available"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def view(reader, now=_now) -> dict:
    """Build the spectrum view. ``reader`` is None or has ``kind``, ``source``,
    ``bins`` and ``read() -> (centre_hz, rate_hz, samples)``."""
    data = None
    if reader is None:
        backend = {"kind": "none", "status": "none", "error": "no spectrum source configured"}
    else:
        backend = {"kind": str(getattr(reader, "kind", "unknown")), "status": "ok", "error": None}
        try:
            if getattr(reader, "source", None) not in SOURCES:
                raise SpectrumUnavailable("unknown source kind (only simulation exists)")
            bins = check_bins(reader.bins)
            centre, rate, samples = reader.read()
            _check_rate_centre(rate, centre)
            if not all(isinstance(s, complex) and math.isfinite(s.real) and math.isfinite(s.imag)
                       for s in samples):
                raise SpectrumUnavailable("samples must be finite complex numbers")
            db = power_db(samples, bins)
            data = {"centre": centre, "rate": rate, "bins": db}
        except SpectrumUnavailable as e:
            backend.update(status="error", error=str(e))
        except Exception as e:  # any failure: unavailable, never old or partial data
            backend.update(status="error", error=type(e).__name__)
        if backend["status"] == "error":
            data = None
    ok = data is not None
    actions = [{"id": aid, "label": label, "kind": kind, "enabled": False,
                "reason": f"{DECK_REASON}; {_ACTION_REASON[aid]}"} for aid, label, kind in ACTIONS]
    out = {"contract": CONTRACT, "version": VERSION, "stage": "A", "read_only": True,
           "tx_authority": False, "available": ok,
           "display_state": SIMULATION if ok else UNAVAILABLE_RX,
           "source": "simulation" if ok else "none", "backend": backend,
           "timestamp": None, "centre_hz": None, "span_hz": None, "bin_hz": None,
           "bin_count": 0, "start_hz": None, "unit": "dBFS", "bins": [], "peak": None,
           "actions": actions}
    if ok:
        n = len(data["bins"])
        bin_hz = data["rate"] / n
        start = data["centre"] - data["rate"] / 2
        i = max(range(n), key=data["bins"].__getitem__)
        out.update(timestamp=now(), centre_hz=data["centre"], span_hz=data["rate"], bin_hz=bin_hz,
                   bin_count=n, start_hz=start, bins=data["bins"],
                   peak={"bin": i, "hz": start + i * bin_hz, "db": data["bins"][i],
                         "note": "information only, not a tune target"})
    return out
