# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local logbook statistics for the operator at the station (#31).

Counts by kind, band, mode and path, optionally by month (UTC). This is a local
view of the operator's own logbook: no small-cell suppression and no closed
vocabularies, so modes show as logged (FT4 stays FT4). It is not an export
format; the only data meant to leave the station is the aggregate (ADR-0009).

Confirmed contacts and QSLs are kept apart (#31): `qso` rows are operator-
confirmed by construction, `qsl` counts QSL received among them, and receptions
(rx_event, swl) and candidates are never mixed into them.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import timezone

from .model import Entry, Kind

HEADER = ("month", "kind", "band", "mode", "path", "count", "qsl")


@dataclass(frozen=True)
class Row:
    month: str        # "YYYY-MM" (UTC) or "all"
    kind: str
    band: str
    mode: str
    path: str
    count: int
    qsl: int

    def tsv(self) -> str:
        return "\t".join((self.month, self.kind, self.band, self.mode, self.path,
                          str(self.count), str(self.qsl)))


def rows(entries, *, by_month: bool = False) -> list[Row]:
    count: Counter = Counter()
    qsl: Counter = Counter()
    for e in (x.validated() for x in entries):
        month = e.start_utc.astimezone(timezone.utc).strftime("%Y-%m") if by_month else "all"
        key = (month, e.kind.value, e.band or "unknown",
               (e.mode or "").strip().upper() or "unknown", e.path.value)
        count[key] += 1
        if e.kind is Kind.QSO and e.qsl_rcvd:
            qsl[key] += 1
    order = {k.value: i for i, k in enumerate(Kind)}
    return [Row(*k, count[k], qsl[k])
            for k in sorted(count, key=lambda k: (k[0], order[k[1]], k[2], k[3], k[4]))]


def summary(entries) -> dict:
    """Totals per kind, plus confirmed QSOs and QSLs kept apart from receptions."""
    es: list[Entry] = [e.validated() for e in entries]
    totals = {k.value: sum(1 for e in es if e.kind is k) for k in Kind}
    return {"totals": totals,
            "received": totals["rx_event"] + totals["swl"],
            "qso_operator_confirmed": totals["qso"],
            "qsl_received": sum(1 for e in es if e.kind is Kind.QSO and e.qsl_rcvd)}


ENTITY_HEADER = ("kind", "entity", "continent", "dxcc", "count", "calls")
UNKNOWN = "unknown"     # no CTY.DAT match, /MM, /AM or ambiguous form
NO_CALL = "no-call"     # entry without a callsign (e.g. an rx_event)


@dataclass(frozen=True)
class EntityRow:
    kind: str
    entity: str
    continent: str
    dxcc: str          # "yes", "no" (a '*' record) or "-" for unknown/no-call
    count: int         # entries
    calls: int         # distinct callsigns

    def tsv(self) -> str:
        return "\t".join((self.kind, self.entity, self.continent, self.dxcc,
                          str(self.count), str(self.calls)))


def entity_rows(entries, table) -> list[EntityRow]:
    """Counts by DXCC entity *hint* (borg.logbook.cty), per kind (#31).

    Computed at report time from the callsign prefix; nothing is stored, and a
    hint is not proof of where a station was. Kinds stay apart, so receptions are
    never counted as contacts. Entities are ordered by name, unknown/no-call last."""
    count: Counter = Counter()
    calls: dict = {}
    meta: dict = {}
    for e in (x.validated() for x in entries):
        c = e.call
        if not c:
            key = (e.kind.value, NO_CALL)
            meta[key] = ("-", "-")
        else:
            h = table.lookup(c)
            if h is None:
                key = (e.kind.value, UNKNOWN)
                meta[key] = ("-", "-")
            else:
                key = (e.kind.value, h.entity.name)
                meta[key] = (h.entity.continent, "yes" if h.entity.dxcc else "no")
        count[key] += 1
        if c:
            calls.setdefault(key, set()).add(c)
    order = {k.value: i for i, k in enumerate(Kind)}
    last = {UNKNOWN: 1, NO_CALL: 2}
    return [EntityRow(k[0], k[1], *meta[k], count[k], len(calls.get(k, ())))
            for k in sorted(count, key=lambda k: (order[k[0]], last.get(k[1], 0), k[1]))]


def dxcc_coverage(entries, table) -> dict:
    """How many of the table's DXCC entities the entries reach, by callsign-prefix *hint*
    (#31): confirmed QSOs, QSOs with a QSL received and receptions (rx_event + swl) apart;
    candidates count for none. Counted by DXCC number with CTY.CSV, by entity name with
    CTY.DAT (which has no numbers). A hint, not proof of where a station was."""
    from .cty import dxcc_key
    keys = table.dxcc_keys()
    groups = {"qso_operator_confirmed": set(), "qsl_received": set(), "received": set()}
    for e in (x.validated() for x in entries):
        if not e.call:
            continue
        h = table.lookup(e.call)
        k = dxcc_key(h.entity) if h is not None else None
        if k is None or k not in keys:
            continue
        if e.kind is Kind.QSO:
            groups["qso_operator_confirmed"].add(k)
            if e.qsl_rcvd:
                groups["qsl_received"].add(k)
        elif e.kind in (Kind.RX_EVENT, Kind.SWL):
            groups["received"].add(k)
    basis = "number" if all(isinstance(k, int) for k in keys) and keys else "name"
    return {name: {"counted": len(got), "denominator": len(keys), "basis": basis,
                   "entities": sorted(got, key=str)}
            for name, got in groups.items()}


def hint_summary(entries, hints) -> dict:
    """Stored DXCC hints (#31) among `entries`: how many entries with a callsign
    have one, how many lookups found nothing, and the ADIF DXCC/COUNTRY
    comparison results (`mismatch` is the flag to review)."""
    es = [e for e in entries if e.call]
    stored = [hints[e.id] for e in es if e.id in hints]
    checks = Counter(h.adif_check for h in stored if h.adif_check is not None)
    return {"with_call": len(es), "stored": len(stored),
            "no_match": sum(1 for h in stored if h.entity is None),
            "match": checks["match"], "mismatch": checks["mismatch"],
            "unchecked": checks["unchecked"]}


# -- by country (country catalog, #31) ------------------------------------------
COUNTRY_HEADER = ("kind", "country", "count", "qsl")
NO_COUNTRY = "none"      # the operator recorded no country


def country_rows(entries) -> list[tuple]:
    """(kind, country, count, qsl) per kind and recorded country. The country is the
    operator's `country` field; nothing is derived from a prefix."""
    count: Counter = Counter()
    qsl: Counter = Counter()
    for e in (x.validated() for x in entries):
        key = (e.kind.value, e.country or NO_COUNTRY)
        count[key] += 1
        if e.kind is Kind.QSO and e.qsl_rcvd:
            qsl[key] += 1
    return [(k, c, n, qsl[(k, c)]) for (k, c), n in sorted(count.items())]


def country_coverage(entries, catalog: dict) -> dict:
    """Coverage of the catalog's denominator, confirmed QSOs and receptions (rx_event
    has no country, so this is swl) apart; candidates count for neither."""
    from .countries import coverage
    es = [e.validated() for e in entries]
    return {
        "qso_operator_confirmed": coverage(
            [e.country for e in es if e.kind is Kind.QSO and e.country], catalog),
        "qsl_received": coverage(
            [e.country for e in es if e.kind is Kind.QSO and e.qsl_rcvd and e.country], catalog),
        "swl": coverage([e.country for e in es if e.kind is Kind.SWL and e.country], catalog),
    }
