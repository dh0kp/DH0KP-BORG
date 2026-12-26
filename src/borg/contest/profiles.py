# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Versioned contest profiles as data.

These are SIMPLIFIED MODELS for shadow evaluation. The rules that apply are
always the organiser's current rules (reference only, no interpretation:
see `reference`). Nothing here is a binding reading of any contest rule.
Every value marked as an assumption in docs/CONTEST.md must be checked
against the organiser's text before a profile is used for anything but shadow.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

IARU_R1_VHF_RULES = "https://www.iaru-r1.org/wp-content/uploads/2026/09/Rules-IARU-R1-VHF-up-Contests.pdf"

ROUNDINGS = ("floor_plus_one", "floor", "round_half_up")


@dataclass(frozen=True)
class Profile:
    id: str
    version: int
    title: str
    band: str | None                 # ADIF band name, e.g. "2m"
    modes: frozenset                 # ADIF MODE values accepted
    exchange: tuple                  # required exchange fields, documented in CONTEST.md
    scores: bool                     # False: never gives contest points
    points_per_km: float
    rounding: str                    # how a distance becomes points (assumption)
    earth_radius_km: float           # spherical model (assumption)
    locator_lengths: tuple           # accepted received/own locator lengths
    edi_band: str | None             # PBand text for EDI
    reference: str | None
    note: str

    def points_for(self, km: float) -> int:
        if not self.scores:
            return 0
        if not math.isfinite(km) or km < 0:
            raise ValueError("distance must be a non-negative finite number")
        d = km * self.points_per_km
        if self.rounding == "floor_plus_one":
            return math.floor(d) + 1
        if self.rounding == "floor":
            return math.floor(d)
        if self.rounding == "round_half_up":
            return math.floor(d + 0.5)
        raise ValueError(f"unknown rounding {self.rounding!r}")


EXCHANGE_RST_SERIAL_LOCATOR = ("rst_sent", "rst_rcvd", "serial_sent", "serial_rcvd", "locator_rcvd")

PROFILES = {p.id: p for p in (
    Profile(
        id="iaru-r1-vhf-2m", version=1,
        title="IARU Region 1 VHF contest, 2 m (simplified model)",
        band="2m", modes=frozenset({"SSB", "FM", "CW"}),
        exchange=EXCHANGE_RST_SERIAL_LOCATOR,
        scores=True, points_per_km=1.0,
        # Assumptions to be verified against the organiser's rules:
        rounding="floor_plus_one", earth_radius_km=6371.291, locator_lengths=(6,),
        edi_band="144 MHz", reference=IARU_R1_VHF_RULES,
        note="Simplified model. The organiser's current rules apply; shadow only."),
    Profile(
        id="repeater-fm", version=1,
        title="Repeater / relay operation (never contest scoring)",
        band=None, modes=frozenset({"FM"}),
        exchange=(), scores=False, points_per_km=0.0,
        rounding="floor", earth_radius_km=6371.0, locator_lengths=(4, 6),
        edi_band=None, reference=None,
        note="Repeater contacts are not contest contacts and never give points."),
)}


def get_profile(profile_id: str, version: int | None = None) -> Profile:
    p = PROFILES.get(profile_id)
    if p is None or (version is not None and p.version != version):
        raise KeyError(f"unknown contest profile {profile_id!r} version {version!r}")
    return p
