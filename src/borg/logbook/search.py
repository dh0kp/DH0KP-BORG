# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Search and filter for logbook entries (#31). Pure, no I/O.

One filter for the local views `list`, `list-dxcc`, `stats` and `export-adif`:
callsign (exact or with `*`/`?` wildcards on the normalized call), band, mode,
path and a UTC time range on the start time. All given criteria must hold.
A filter only selects entries; it never changes, confirms or re-labels one, so
the export rules (only `qso` and `swl`, `asr` entries only after confirm-swl)
apply to the selected entries unchanged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache

from .model import _BANDS, Entry, Path, parse_utc

UNKNOWN = "unknown"     # no band / no mode, as `stats` shows it
BAND_CHOICES = tuple(name for name, _lo, _hi in _BANDS) + (UNKNOWN,)
_PATTERN = re.compile(r"[A-Z0-9/*?]{1,32}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@lru_cache(maxsize=64)
def call_pattern(raw: str) -> re.Pattern:
    """Compiled pattern for a callsign search. Case and whitespace are ignored;
    `*` stands for any run of characters, `?` for one. Raises ValueError."""
    if not isinstance(raw, str):
        raise ValueError("callsign pattern must be a string")
    p = re.sub(r"\s+", "", raw).upper()
    if not _PATTERN.fullmatch(p):
        raise ValueError(f"not a callsign pattern (A-Z, 0-9, /, * and ? only): {raw!r}")
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in p)
    return re.compile(rx)


def parse_bound(value) -> datetime:
    """A UTC bound: `YYYY-MM-DD` (00:00 UTC that day) or ISO 8601 with an offset."""
    if isinstance(value, str) and _DATE.fullmatch(value):
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    return parse_utc(value)


NO_COUNTRY = "none"      # filter value: entries without a recorded country


@dataclass(frozen=True)
class Filter:
    call: str | None = None       # callsign or pattern with * / ?
    band: str | None = None       # ADIF band name or "unknown"
    mode: str | None = None       # as logged, case-insensitive; "unknown" = no mode
    path: Path | None = None
    since: datetime | None = None  # start_utc >= since
    until: datetime | None = None  # start_utc < until
    country: str | None = None    # ISO code of the country catalog, or "none" = no country

    def checked(self) -> "Filter":
        """Normalized copy; raises ValueError for a bad criterion."""
        band = None if self.band is None else self.band.strip().lower()
        if band is not None and band not in BAND_CHOICES:
            raise ValueError(f"not an ADIF band: {self.band!r}")
        mode = None if self.mode is None else self.mode.strip().upper()
        if mode is not None and not mode:
            raise ValueError("empty mode")
        if self.call is not None:
            call_pattern(self.call)
        since = None if self.since is None else parse_bound(self.since)
        until = None if self.until is None else parse_bound(self.until)
        if since is not None and until is not None and until <= since:
            raise ValueError("until must be later than since")
        country = None
        if self.country is not None:
            from .countries import known_codes
            country = str(self.country).strip().upper()
            if country != NO_COUNTRY.upper() and country not in known_codes():
                raise ValueError(f"not a code of the country catalog: {self.country!r}")
            country = NO_COUNTRY if country == NO_COUNTRY.upper() else country
        return Filter(call=self.call, band=band, mode=mode,
                      path=None if self.path is None else Path(self.path),
                      since=since, until=until, country=country)

    def matches(self, e: Entry) -> bool:
        if self.call is not None:
            call = e.call
            if call is None or not call_pattern(self.call).fullmatch(call):
                return False
        if self.band is not None and (e.band or UNKNOWN) != self.band:
            return False
        if self.mode is not None and ((e.mode or "").strip().upper() or UNKNOWN.upper()) \
                != self.mode:
            return False
        if self.path is not None and Path(e.path) is not self.path:
            return False
        start = parse_utc(e.start_utc)
        if self.since is not None and start < self.since:
            return False
        if self.until is not None and start >= self.until:
            return False
        if self.country is not None and (e.country or NO_COUNTRY) != self.country:
            return False
        return True


def select(entries, f: Filter | None) -> list[Entry]:
    """The entries that match every criterion of `f`, in their given order."""
    if f is None:
        return list(entries)
    f = f.checked()
    return [e for e in entries if f.matches(e)]
