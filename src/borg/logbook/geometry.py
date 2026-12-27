# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Distance and azimuth of a logbook entry, only from recorded locators (#31).

Nothing is derived from a callsign prefix: without both locators the answer is
None. A Maidenhead square is an area, not a point, so the result carries how far
the true positions can lie from the two square centres (`uncertainty_km`).
Spherical earth, as in `borg.contest.locator`.
"""
from __future__ import annotations

import math

from borg.contest.locator import DEFAULT_EARTH_RADIUS_KM, distance_km, to_latlon, validate_locator


def _haversine(lat1, lon1, lat2, lon2, r=DEFAULT_EARTH_RADIUS_KM) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def half_diagonal_km(loc: str) -> float:
    """Largest distance from the square centre to one of its corners."""
    loc = validate_locator(loc)
    lat, lon = to_latlon(loc)
    dlat, dlon = (0.5, 1.0) if len(loc) == 4 else (1.0 / 48.0, 1.0 / 24.0)
    return max(_haversine(lat, lon, lat + sy * dlat, lon + sx * dlon)
               for sy in (-1, 1) for sx in (-1, 1))


def azimuth_deg(a: str, b: str) -> float:
    """Initial great-circle bearing from the centre of a to the centre of b, 0..360."""
    lat1, lon1 = map(math.radians, to_latlon(a))
    lat2, lon2 = map(math.radians, to_latlon(b))
    dl = lon2 - lon1
    y = math.sin(dl) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360.0


def entry_geometry(e) -> dict | None:
    """{"distance_km", "azimuth_deg", "uncertainty_km", "azimuth_uncertainty_deg", "basis"}
    or None without both locators. Azimuth is None when the centres coincide (same
    square). Both true positions may lie up to `uncertainty_km` from the centres, so the
    azimuth uncertainty is the half-angle asin(uncertainty / distance); when the
    uncertainty reaches the distance the direction is undetermined and the value is
    180 (e.g. neighbouring 4-character squares)."""
    if not (e.locator and e.own_locator):
        return None
    d = distance_km(e.own_locator, e.locator)
    u = half_diagonal_km(e.own_locator) + half_diagonal_km(e.locator)
    return {"distance_km": round(d, 1),
            "azimuth_deg": round(azimuth_deg(e.own_locator, e.locator), 1) if d > 0 else None,
            "uncertainty_km": round(u, 1),
            "azimuth_uncertainty_deg": (None if d == 0 else 180.0 if u >= d
                                        else round(math.degrees(math.asin(u / d)), 1)),
            "basis": f"locator centres {e.own_locator} -> {e.locator}, spherical earth"}
