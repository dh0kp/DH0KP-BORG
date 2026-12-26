# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shadow contest evaluation (#18). Pure, no I/O, no transmission.

Takes logbook entries and scores them against a profile. The result is
HYPOTHETICAL: it does not confirm any contact and is never a submission.
Contest fields are read from the entry's ADIF `extra` (logbook keeps them
verbatim and its ADIF exporter writes them back unchanged):
  STX  serial number sent        SRX  serial number received
  GRIDSQUARE  locator received   MY_GRIDSQUARE  own locator (else `own_locator`)
Rules C1..C9 are listed in docs/CONTEST.md.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from ..logbook import Entry, Kind, Path, normalize_call
from ..logbook.model import parse_utc
from .locator import LocatorError, distance_km, validate_locator
from .profiles import Profile

ENGINE_VERSION = "contest-shadow-1"

_RST_PHONE = re.compile(r"[1-5][1-9]")
_RST_CW = re.compile(r"[1-5][1-9][1-9]")
_SERIAL = re.compile(r"[0-9]{1,4}")


class Status(str, Enum):
    VALID = "valid"                  # scored
    DUPE = "dupe"                    # logged, 0 points
    REPEATER = "repeater"            # via repeater or network link, 0 points
    NOT_SCORED = "not_scored"        # profile never scores (e.g. repeater profile)
    OUT_OF_PROFILE = "out_of_profile"  # band, mode or contest period does not match
    INCOMPLETE = "incomplete"        # exchange missing or malformed, never scored
    INVALID = "invalid"              # entry itself violates logbook rules
    NOT_A_CONTACT = "not_a_contact"  # rx_event / swl: never a contact


@dataclass(frozen=True)
class ScoredContact:
    entry: Entry
    status: Status
    points: int = 0
    distance_km: float | None = None
    locator_rcvd: str | None = None
    problems: tuple = ()


@dataclass(frozen=True)
class ContestResult:
    profile_id: str
    profile_version: int
    engine_version: str
    own_call: str | None
    own_locator: str | None
    contacts: tuple
    hypothetical: bool = True        # shadow evaluation, always
    meta: dict = field(default_factory=dict)

    @property
    def scored(self):
        return [c for c in self.contacts if c.status is Status.VALID]

    @property
    def total_points(self) -> int:
        return sum(c.points for c in self.contacts)

    @property
    def qso_count(self) -> int:
        return len(self.scored)

    @property
    def dupes(self) -> int:
        return sum(c.status is Status.DUPE for c in self.contacts)

    @property
    def odx(self) -> ScoredContact | None:
        cand = [c for c in self.scored if c.distance_km is not None]
        return max(cand, key=lambda c: c.distance_km) if cand else None


def _rst_ok(rst, mode) -> bool:
    if not isinstance(rst, str):
        return False
    return bool((_RST_CW if (mode or "").upper() == "CW" else _RST_PHONE).fullmatch(rst))


def _serial(v):
    if isinstance(v, str) and _SERIAL.fullmatch(v) and int(v) > 0:
        return int(v)
    return None


def _exchange_problems(e: Entry, own_loc, profile: Profile):
    """List of missing/malformed exchange fields (C3). Never fills anything in."""
    p = []
    x = e.extra if isinstance(e.extra, dict) else {}
    if not e.call_raw:
        p.append("call missing")
    if not e.own_call:
        p.append("own_call missing")
    if not _rst_ok(e.rst_sent, e.mode):
        p.append("rst_sent missing or malformed")
    if not _rst_ok(e.rst_rcvd, e.mode):
        p.append("rst_rcvd missing or malformed")
    if _serial(x.get("STX")) is None:
        p.append("serial_sent (STX) missing or malformed")
    if _serial(x.get("SRX")) is None:
        p.append("serial_rcvd (SRX) missing or malformed")
    loc = None
    try:
        loc = validate_locator(x.get("GRIDSQUARE"))
        if len(loc) not in profile.locator_lengths:
            p.append(f"locator_rcvd length {len(loc)} not in profile")
            loc = None
    except LocatorError:
        p.append("locator_rcvd (GRIDSQUARE) missing or malformed")
    if own_loc is None:
        p.append("own locator missing or malformed")
    return p, loc


def _own_locator(e: Entry, station, profile: Profile):
    raw = e.extra.get("MY_GRIDSQUARE") if isinstance(e.extra, dict) else None
    if raw is None:
        return station
    try:
        loc = validate_locator(raw)
    except LocatorError:
        return None
    if len(loc) not in profile.locator_lengths or (station is not None and loc != station):
        return None  # moving stations are out of scope; never guess which one counts
    return loc


def evaluate(entries, profile: Profile, own_locator: str | None = None,
             period: tuple | None = None) -> ContestResult:
    """Score entries in shadow mode. `own_locator` must be valid if given
    (LocatorError otherwise, never a silent default). `period` is an optional
    (start_utc, end_utc) contest window, inclusive."""
    station = None
    if own_locator is not None:
        station = validate_locator(own_locator)
        if len(station) not in profile.locator_lengths:
            raise LocatorError(f"own locator length {len(station)} not allowed by profile")
    if period is not None:
        start, end = parse_utc(period[0]), parse_utc(period[1])
        if end < start:
            raise ValueError("period end before start")
    indexed = []
    for i, raw in enumerate(entries):
        if not isinstance(raw, Entry):
            raise TypeError(f"entry {i}: not a logbook Entry")
        try:
            e = raw.validated()
        except ValueError as exc:
            indexed.append((None, i, raw, str(exc)))
            continue
        indexed.append((e.start_utc, i, e, None))
    # C5: time order decides which contact is first; invalid entries keep input order at the end.
    indexed.sort(key=lambda t: (t[0] is None, t[0] or datetime.min, t[1]))

    worked, out, own_calls = set(), [], set()
    for _, _, e, err in indexed:
        if err is not None:
            out.append(ScoredContact(e, Status.INVALID, problems=(err,)))
            continue
        if e.kind in (Kind.RX_EVENT, Kind.SWL):
            out.append(ScoredContact(e, Status.NOT_A_CONTACT, problems=("not a two-way contact",)))
            continue
        if e.own_call:
            own_calls.add(e.own_call)
        if e.path in (Path.REPEATER, Path.NETWORK_LINKED) or e.repeater_id:
            out.append(ScoredContact(e, Status.REPEATER, problems=("via repeater or network link",)))
            continue
        if not profile.scores:
            out.append(ScoredContact(e, Status.NOT_SCORED, problems=("profile never scores",)))
            continue
        why = []
        if e.band != profile.band:
            why.append(f"band {e.band!r} not {profile.band!r}")
        if (e.mode or "").upper() not in profile.modes:
            why.append(f"mode {e.mode!r} not in profile")
        if period is not None and not (start <= e.start_utc <= end):
            why.append("outside contest period")
        if why:
            out.append(ScoredContact(e, Status.OUT_OF_PROFILE, problems=tuple(why)))
            continue
        own = _own_locator(e, station, profile)
        problems, loc = _exchange_problems(e, own, profile)
        if problems:
            out.append(ScoredContact(e, Status.INCOMPLETE, locator_rcvd=loc, problems=tuple(problems)))
            continue
        km = distance_km(own, loc, profile.earth_radius_km)
        key = (e.call, e.band)
        if key in worked:
            out.append(ScoredContact(e, Status.DUPE, 0, km, loc, ("dupe: call already worked on band",)))
            continue
        worked.add(key)
        out.append(ScoredContact(e, Status.VALID, profile.points_for(km), km, loc))
    return ContestResult(profile.id, profile.version, ENGINE_VERSION,
                         own_calls.pop() if len(own_calls) == 1 else None, station, tuple(out))


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def metrics(result: ContestResult, reference_calls=None, reaction_times_s=None) -> dict:
    """Benchmark metrics from available data only. Anything that cannot be
    computed from the given data is None; nothing is estimated (C9)."""
    contacts = [c for c in result.contacts if c.status is not Status.NOT_A_CONTACT]
    heard = set()
    for c in result.contacts:
        try:
            if c.entry.call_raw:
                heard.add(c.entry.call)
        except ValueError:
            pass
    detection = None
    if reference_calls:
        ref = {normalize_call(r) for r in reference_calls}
        detection = len(ref & heard) / len(ref)
    durations = [(c.entry.end_utc - c.entry.start_utc).total_seconds() for c in contacts
                 if c.status is not Status.INVALID and c.entry.end_utc is not None]
    reaction = None
    if reaction_times_s:
        vals = [float(v) for v in reaction_times_s]
        if any(not math.isfinite(v) or v < 0 for v in vals):
            raise ValueError("reaction times must be finite and non-negative")
        reaction = _mean(vals)
    errors = sum(c.status in (Status.INCOMPLETE, Status.INVALID) for c in contacts)
    dists = [c.distance_km for c in result.scored if c.distance_km is not None]
    return {
        "detection_rate": detection,
        "mean_qso_duration_s": _mean(durations),
        "reaction_time_s": reaction,
        "error_rate": errors / len(contacts) if contacts else None,
        "odx_km": max(dists) if dists else None,
        "mean_distance_km": _mean(dists),
        "contacts": len(contacts),
        "durations_known": len(durations),
    }

