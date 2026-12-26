# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Maidenhead locator (4 or 6 characters) and great-circle distance.

Pure functions, no I/O. An invalid locator raises LocatorError; nothing is
guessed or completed. Coordinates are the centre of the field/square/subsquare.

Grid (Maidenhead): field A..R = 20 deg lon x 10 deg lat, square 0..9 = 2 deg x 1 deg,
subsquare a..x = 5' lon x 2.5' lat (2/24 deg x 1/24 deg).
"""
from __future__ import annotations

import math
import re

# Spherical earth. The radius is a profile parameter; this is only the default
# used when no profile is given. It is a model assumption, not a ruling.
DEFAULT_EARTH_RADIUS_KM = 6371.0

_LOC = re.compile(r"[A-R]{2}[0-9]{2}([A-X]{2})?")


class LocatorError(ValueError):
    """Malformed Maidenhead locator."""


def validate_locator(raw) -> str:
    """Return the normalized locator (upper case) or raise LocatorError.
    Accepts exactly 4 or 6 characters; whitespace is not stripped silently."""
    if not isinstance(raw, str):
        raise LocatorError("locator must be a string")
    loc = raw.upper()
    if not _LOC.fullmatch(loc):
        raise LocatorError(f"not a 4/6-character Maidenhead locator: {raw!r}")
    return loc


def to_latlon(raw) -> tuple[float, float]:
    """Centre of the locator's square (4) or subsquare (6) as (lat, lon) in degrees."""
    loc = validate_locator(raw)
    lon = -180.0 + (ord(loc[0]) - 65) * 20.0 + int(loc[2]) * 2.0
    lat = -90.0 + (ord(loc[1]) - 65) * 10.0 + int(loc[3]) * 1.0
    if len(loc) == 4:
        return lat + 0.5, lon + 1.0
    lon += (ord(loc[4]) - 65) * (2.0 / 24.0) + 1.0 / 24.0
    lat += (ord(loc[5]) - 65) * (1.0 / 24.0) + 1.0 / 48.0
    return lat, lon


def distance_km(a, b, radius_km: float = DEFAULT_EARTH_RADIUS_KM) -> float:
    """Unrounded great-circle distance between two locator centres on a sphere
    (haversine). Rounding to points is the profile's job."""
    if not isinstance(radius_km, (int, float)) or isinstance(radius_km, bool) \
            or not math.isfinite(radius_km) or radius_km <= 0:
        raise ValueError("radius_km must be a positive finite number")
    lat1, lon1 = map(math.radians, to_latlon(a))
    lat2, lon2 = map(math.radians, to_latlon(b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * radius_km * math.asin(min(1.0, math.sqrt(h)))
