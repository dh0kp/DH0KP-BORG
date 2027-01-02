# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stored DXCC entity hint of a logbook entry, and its comparison with the
ADIF fields `DXCC` / `COUNTRY` of an imported record (#31). Pure, no I/O.

The hint comes from the callsign prefix (borg.logbook.cty, CTY.DAT or CTY.CSV). It is a
hint, never a verified country: a prefix says which administration issued the
callsign, not where the station is. The hint is derived data; it is kept apart
from the entry (own table, no revision) and never replaces a value of the file.

CTY.DAT carries no DXCC entity numbers, so `dxcc_number` stays empty for hints
from that format and an ADIF `DXCC` number cannot be checked against it
(`unchecked`). CTY.CSV carries the number; with it `DXCC` is compared. `COUNTRY` is compared by name: case and runs of whitespace are
ignored, nothing else. ADIF uses the ARRL entity names, CTY.DAT its own short
names, so a `mismatch` means "the two differ, have a look", not "one is wrong".
"""
from __future__ import annotations

from dataclasses import dataclass

MATCH, MISMATCH, UNCHECKED = "match", "mismatch", "unchecked"
CHECKS = (MATCH, MISMATCH, UNCHECKED)
BASIS = "callsign prefix (CTY data); a hint, not a verified country"


@dataclass(frozen=True)
class StoredHint:
    entry_id: str
    call: str                    # normalized callsign the lookup was made for
    entity: str | None           # None: the lookup found nothing (no hint)
    dxcc_number: int | None      # only from CTY.CSV; CTY.DAT never gives one
    is_dxcc: bool | None         # False for a '*' record (not a DXCC entity)
    prefix: str | None           # the alias that matched
    exact: bool | None           # matched an =CALL entry
    continent: str | None
    cq_zone: int | None
    itu_zone: int | None
    cty_version: str | None      # =VERyyyymmdd of the CTY file, if it has one
    cty_sha256: str | None
    adif_dxcc: str | None        # the file's DXCC as given (also kept in Entry.extra)
    adif_country: str | None     # the file's COUNTRY as given (also kept in Entry.extra)
    adif_check: str | None       # match | mismatch | unchecked; None: no DXCC/COUNTRY
    basis: str
    computed_utc: str

    @property
    def mismatch(self) -> bool:
        return self.adif_check == MISMATCH


def adif_values(extra) -> tuple[str | None, str | None]:
    """`DXCC` and `COUNTRY` of an entry's extra fields (ADIF names are case-insensitive)."""
    if not isinstance(extra, dict):
        return None, None
    up = {str(k).upper(): v for k, v in extra.items()}
    vals = []
    for name in ("DXCC", "COUNTRY"):
        v = up.get(name)
        vals.append(str(v) if v is not None and str(v).strip() else None)
    return vals[0], vals[1]


def _norm(s: str) -> str:
    return " ".join(s.split()).casefold()


def compare(entity: str | None, dxcc_number: int | None,
            adif_dxcc: str | None, adif_country: str | None) -> str | None:
    """Result of comparing the hint with the file's DXCC/COUNTRY.

    None when the file has neither. Per field: `unchecked` when there is nothing
    to compare against (no hint, or no DXCC number in the CTY data) or the file's
    DXCC is not a number; otherwise `match` or `mismatch`. Overall: `mismatch` if
    any field differs, else `match` if any field matched, else `unchecked`."""
    if adif_dxcc is None and adif_country is None:
        return None
    results = []
    if adif_dxcc is not None:
        s = adif_dxcc.strip()
        if dxcc_number is None or not (s.isascii() and s.isdigit()):
            results.append(UNCHECKED)
        else:
            results.append(MATCH if int(s) == dxcc_number else MISMATCH)
    if adif_country is not None:
        if entity is None:
            results.append(UNCHECKED)
        else:
            results.append(MATCH if _norm(adif_country) == _norm(entity) else MISMATCH)
    if MISMATCH in results:
        return MISMATCH
    return MATCH if MATCH in results else UNCHECKED


def build(entry, table, computed_utc: str) -> StoredHint | None:
    """Hint row for a validated entry, or None if the entry has no callsign."""
    call = entry.call
    if not call:
        return None
    h = table.lookup(call)
    number = getattr(h, "dxcc_number", None) if h is not None else None
    adif_dxcc, adif_country = adif_values(entry.extra)
    return StoredHint(
        entry_id=entry.id, call=call,
        entity=h.entity.name if h else None,
        dxcc_number=number,
        is_dxcc=h.entity.dxcc if h else None,
        prefix=h.matched if h else None,
        exact=h.exact if h else None,
        continent=h.entity.continent if h else None,
        cq_zone=h.cq_zone if h else None,
        itu_zone=h.itu_zone if h else None,
        cty_version=table.version, cty_sha256=table.sha256,
        adif_dxcc=adif_dxcc, adif_country=adif_country,
        adif_check=compare(h.entity.name if h else None, number, adif_dxcc, adif_country),
        basis=BASIS, computed_utc=computed_utc)
