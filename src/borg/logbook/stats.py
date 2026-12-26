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
