# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ADIF (ADI text format) export/import for the logbook.

Export: only operator-confirmed QSOs and SWL reports. RX events and QSO
candidates are never exported, so no unconfirmed contact leaves the log.
Import: every record becomes a QSO_CANDIDATE (or SWL if SWL=Y); an imported
file is a claim, not an operator confirmation in this station's log.
ADI is ASCII; non-ASCII values are rejected on export instead of being mangled.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from .model import Entry, Kind, Path

ADIF_VERSION = "3.1.4"
PROGRAM_ID = "BORG-LOGBOOK"
# Fields mapped into Entry attributes on import; every other field (including
# QSL_RCVD of an unconfirmed candidate, or BAND without a frequency) is kept
# verbatim in Entry.extra and written back on export unless already emitted.
_IMPORTED = {"CALL", "STATION_CALLSIGN", "QSO_DATE", "TIME_ON", "QSO_DATE_OFF", "TIME_OFF",
             "FREQ", "FREQ_RX", "MODE", "RST_SENT", "RST_RCVD", "SWL"}


def _field(name: str, value) -> str:
    s = str(value)
    if not s.isascii():
        raise ValueError(f"ADIF field {name} must be ASCII")
    return f"<{name}:{len(s)}>{s}"


def _date_time(dt: datetime) -> tuple[str, str]:
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y%m%d"), dt.strftime("%H%M%S")


def export(entries) -> str:
    out = [f"BORG logbook export\n{_field('ADIF_VER', ADIF_VERSION)} "
           f"{_field('PROGRAMID', PROGRAM_ID)} <EOH>\n"]
    for e in entries:
        e = e.validated()
        if e.kind not in (Kind.QSO, Kind.SWL):
            continue
        f = [_field("CALL", e.call)]
        if e.own_call:
            f.append(_field("STATION_CALLSIGN", e.own_call.upper()))
        d, t = _date_time(e.start_utc)
        f += [_field("QSO_DATE", d), _field("TIME_ON", t)]
        if e.end_utc:
            d, t = _date_time(e.end_utc)
            f += [_field("QSO_DATE_OFF", d), _field("TIME_OFF", t)]
        # ADIF: FREQ is the transmit frequency, FREQ_RX the receive frequency (MHz).
        if e.kind is Kind.QSO and e.tx_mhz is not None:
            f.append(_field("FREQ", f"{e.tx_mhz:.6f}"))
        if e.rx_mhz is not None:
            f.append(_field("FREQ_RX" if e.kind is Kind.QSO else "FREQ", f"{e.rx_mhz:.6f}"))
        if e.band:
            f.append(_field("BAND", e.band))
        for name, val in (("MODE", e.mode), ("RST_SENT", e.rst_sent), ("RST_RCVD", e.rst_rcvd)):
            if val:
                f.append(_field(name, val))
        if e.kind is Kind.SWL:
            f.append(_field("SWL", "Y"))
        else:
            f.append(_field("QSL_RCVD", "Y" if e.qsl_rcvd else "N"))
        emitted = {x[1:x.index(":")] for x in f}
        for k, v in sorted(e.extra.items()):
            if k.upper() not in emitted:
                f.append(_field(k.upper(), v))
        out.append(" ".join(f) + " <EOR>\n")
    return "".join(out)


_TAG = re.compile(r"<([A-Za-z0-9_]+)(?::(\d+)(?::[A-Za-z])?)?>")


def parse(text: str) -> list[dict]:
    """Parse ADI text into a list of {FIELD: value} dicts (header skipped)."""
    pos, records, cur = 0, [], {}
    if not text.lstrip().startswith("<"):
        eoh = re.search(r"<eoh>", text, re.IGNORECASE)
        if not eoh:
            raise ValueError("ADI header without <EOH>")
        pos = eoh.end()
    while True:
        m = _TAG.search(text, pos)
        if not m:
            break
        name = m.group(1).upper()
        if name == "EOR":
            records.append(cur)
            cur, pos = {}, m.end()
            continue
        if name == "EOH":
            cur, pos = {}, m.end()
            continue
        if m.group(2) is None:
            raise ValueError(f"field {name} without length")
        n = int(m.group(2))
        value = text[m.end():m.end() + n]
        if len(value) != n:
            raise ValueError(f"field {name} truncated")
        cur[name] = value
        pos = m.end() + n
    if cur:
        raise ValueError("last record has no <EOR>")
    return records


def _dt(d: str | None, t: str | None):
    if not d:
        return None
    t = (t or "0000").ljust(6, "0")
    return datetime.strptime(d + t, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def record_to_entry(r: dict) -> Entry:
    swl = r.get("SWL", "").upper() == "Y"
    freq = float(r["FREQ"]) if r.get("FREQ") else None
    freq_rx = float(r["FREQ_RX"]) if r.get("FREQ_RX") else None
    return Entry(
        kind=Kind.SWL if swl else Kind.QSO_CANDIDATE,
        call_raw=r.get("CALL"),
        own_call=r.get("STATION_CALLSIGN") or None,
        start_utc=_dt(r.get("QSO_DATE"), r.get("TIME_ON")),
        end_utc=_dt(r.get("QSO_DATE_OFF"), r.get("TIME_OFF")),
        rx_mhz=freq if swl else freq_rx,
        tx_mhz=None if swl else freq,
        mode=r.get("MODE") or None,
        rst_sent=r.get("RST_SENT") or None,
        rst_rcvd=r.get("RST_RCVD") or None,
        path=Path.UNKNOWN,
        source="adif-import",
        extra={k: v for k, v in r.items() if k not in _IMPORTED},
    ).validated()


def import_into(logbook, text: str, by: str = "adif-import") -> dict:
    """Import ADI text; skip duplicates. Returns counts."""
    added = dup = 0
    for r in parse(text):
        e = record_to_entry(r)
        if logbook.find_duplicate(e):
            dup += 1
            continue
        logbook.add(e, by=by, reason="ADIF import")
        added += 1
    return {"added": added, "duplicates": dup}
