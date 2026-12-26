# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Raw interleaved IQ files as written by common SDR tools (#46).

* `cu8`:  unsigned 8-bit I,Q (rtl_sdr), centre 127.5
* `cs16`: signed 16-bit little-endian I,Q
* `cf32`: 32-bit float little-endian I,Q

Samples are complex numbers with |I|,|Q| <= 1. Files carry no metadata: the
sample rate and centre frequency must come from the caller.
"""
from __future__ import annotations

import struct

FORMATS = ("cu8", "cs16", "cf32")
_MAX_BYTES = 512 * 1024 * 1024   # refuse absurd files rather than exhausting memory


def _check(fmt: str) -> None:
    if fmt not in FORMATS:
        raise ValueError(f"unknown IQ format {fmt!r}; use one of {FORMATS}")


def read_iq(path: str, fmt: str, max_samples: int | None = None) -> list[complex]:
    _check(fmt)
    width = {"cu8": 2, "cs16": 4, "cf32": 8}[fmt]
    with open(path, "rb") as f:
        data = f.read(_MAX_BYTES + 1 if max_samples is None else max_samples * width)
    if len(data) > _MAX_BYTES:
        raise ValueError("IQ file too large for this PoC reader")
    data = data[: len(data) - len(data) % width]
    if fmt == "cu8":
        v = [(b - 127.5) / 127.5 for b in data]
    elif fmt == "cs16":
        v = [x / 32768.0 for x in struct.unpack(f"<{len(data) // 2}h", data)]
    else:
        v = list(struct.unpack(f"<{len(data) // 4}f", data))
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
