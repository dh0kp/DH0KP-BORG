# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Raw interleaved IQ files as written by common SDR tools (#46).

* `cu8`:  unsigned 8-bit I,Q (rtl_sdr), centre 127.5
* `cs16`: signed 16-bit little-endian I,Q
* `cf32`: 32-bit float little-endian I,Q

Samples are complex numbers. For cu8 and cs16 |I|,|Q| <= 1 by construction; cf32
may exceed 1 (gain above full scale). Files carry no metadata: the sample rate and
centre frequency must come from the caller.
"""
from __future__ import annotations

import math
import struct

FORMATS = ("cu8", "cs16", "cf32")
# The reader holds every sample as a Python complex (~100 bytes each in lists), so
# the limit is on samples, not on file size: 4 M samples are a few hundred MB of
# RAM, i.e. about 40 s at 96 kHz. Larger recordings need a streaming reader.
MAX_SAMPLES = 4_000_000
_WIDTH = {"cu8": 2, "cs16": 4, "cf32": 8}


def _check(fmt: str) -> None:
    if fmt not in FORMATS:
        raise ValueError(f"unknown IQ format {fmt!r}; use one of {FORMATS}")


def read_iq(path: str, fmt: str, max_samples: int | None = None) -> list[complex]:
    """Read at most `max_samples` (default and upper bound MAX_SAMPLES) complex samples.
    A file with more samples than allowed is refused unless `max_samples` asks for a
    prefix; a trailing partial sample is dropped. cf32 values that are NaN or
    infinite are refused; values beyond +-1 are allowed (recordings from GNU Radio or
    SoapySDR can exceed it with gain, and the FM discriminator only uses the phase)."""
    _check(fmt)
    if max_samples is not None and (not isinstance(max_samples, int)
                                    or isinstance(max_samples, bool)
                                    or not 0 < max_samples <= MAX_SAMPLES):
        raise ValueError(f"max_samples must be an integer 1..{MAX_SAMPLES}")
    width = _WIDTH[fmt]
    limit = max_samples or MAX_SAMPLES
    with open(path, "rb") as f:
        data = f.read(limit * width + width)
    if len(data) >= (limit + 1) * width and max_samples is None:
        raise ValueError(f"IQ file has more than {MAX_SAMPLES} samples; pass max_samples "
                         "to read a prefix")
    data = data[: limit * width]
    data = data[: len(data) - len(data) % width]
    if fmt == "cu8":
        v = [(b - 127.5) / 127.5 for b in data]
    elif fmt == "cs16":
        v = [x / 32768.0 for x in struct.unpack(f"<{len(data) // 2}h", data)]
    else:
        v = list(struct.unpack(f"<{len(data) // 4}f", data))
        if not all(math.isfinite(x) for x in v):
            raise ValueError("cf32 data must be finite (no NaN or infinity)")
    return [complex(v[k], v[k + 1]) for k in range(0, len(v), 2)]


def write_iq(path: str, samples, fmt: str) -> None:
    """Write test IQ files. Values are clipped to [-1, 1]."""
    _check(fmt)
    flat = []
    for z in samples:
        flat += (max(-1.0, min(1.0, z.real)), max(-1.0, min(1.0, z.imag)))
    if fmt == "cu8":
        data = bytes(max(0, min(255, round(x * 127.5 + 127.5))) for x in flat)
    elif fmt == "cs16":
        data = struct.pack(f"<{len(flat)}h", *(max(-32768, min(32767, round(x * 32768)))
                                              for x in flat))
    else:
        data = struct.pack(f"<{len(flat)}f", *flat)
    with open(path, "wb") as f:
        f.write(data)
