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
from dataclasses import replace
from datetime import datetime, timezone

from .model import ADIF_ATTRIBUTE_FIELDS, Entry, Kind, Path, band_for_mhz, is_valid_owner

ADIF_VERSION = "3.1.4"
PROGRAM_ID = "BORG"
# Fields mapped into Entry attributes on import. Every other field is kept
# verbatim in Entry.extra and written back on export, except copies of fields
# the exporter writes from attributes (model.ADIF_ATTRIBUTE_FIELDS, e.g. BAND
# without a frequency) and foreign QSL claims.
_IMPORTED = {"CALL", "STATION_CALLSIGN", "QSO_DATE", "TIME_ON", "QSO_DATE_OFF", "TIME_OFF",
             "MODE", "RST_SENT", "RST_RCVD", "SWL", "APP_BORG_PATH",
             "APP_BORG_REPEATER_ID"}  # FREQ/FREQ_RX per record kind; PROP_MODE kept in extra
# GRIDSQUARE / MY_GRIDSQUARE become locator / own_locator only as a valid 4- or
# 6-character locator; anything else (ADIF also allows 2 and 8, or a malformed
# value) stays verbatim in extra and does not reject the record.
_GRID = {"GRIDSQUARE": "locator", "MY_GRIDSQUARE": "own_locator"}
# Own station profile (#31): MY_RIG / MY_ANTENNA / TX_PWR become attributes only if the
# entry accepts the value (Entry.validated); otherwise the field stays verbatim in extra.
_STATION_TEXT = {"MY_RIG": "my_rig", "MY_ANTENNA": "my_antenna"}


def _valid_locator(v: str) -> bool:
    from borg.contest.locator import LocatorError, validate_locator  # borg.contest imports borg.logbook
    try:
        validate_locator(v)
        return True
    except LocatorError:
        return False


_FIELD_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
# Path -> ADIF PROP_MODE. DIRECT/UNKNOWN set none: no propagation is claimed.
_PROP_MODE = {Path.REPEATER: "RPT", Path.NETWORK_LINKED: "INTERNET"}
# ADIF PROP_MODE values that mean a network link (EchoLink, IRLP, Internet).
_PROP_TO_PATH = {"RPT": Path.REPEATER, "INTERNET": Path.NETWORK_LINKED,
                 "ECH": Path.NETWORK_LINKED, "IRL": Path.NETWORK_LINKED}
# Conflicting path signals: the most conservative claim wins, i.e. the one that
# claims the least direct RF reach.
_PATH_RANK = {Path.DIRECT: 0, Path.UNKNOWN: 1, Path.REPEATER: 2, Path.NETWORK_LINKED: 3}
_RESERVED = {"EOR", "EOH"}

_QSL_CLAIMS = {"QSL_RCVD", "QSLRDATE", "LOTW_QSL_RCVD", "LOTW_QSLRDATE", "EQSL_QSL_RCVD",
               "EQSL_QSLRDATE", "QRZCOM_QSO_DOWNLOAD_STATUS", "CREDIT_GRANTED",
               "CREDIT_SUBMITTED"}


def _is_qsl_claim(name: str) -> bool:
    """Foreign confirmation fields (QSL received, LoTW/eQSL received, award credit).
    QSL_VIA, QSLMSG etc. are routing/messages, not confirmations, and are kept."""
    n = name.upper()
    return n in _QSL_CLAIMS or n.endswith("_QSL_RCVD") or n.endswith("_QSLRDATE")


def _path_from_record(r: dict) -> Path:
    signals = []
    if r.get("APP_BORG_PATH"):
        try:
            signals.append(Path(r["APP_BORG_PATH"]))
        except ValueError:
            signals.append(Path.UNKNOWN)
    pm = r.get("PROP_MODE", "").upper()
    if pm:
        signals.append(_PROP_TO_PATH.get(pm, Path.UNKNOWN))
    return max(signals, key=_PATH_RANK.__getitem__) if signals else Path.UNKNOWN


def _prop_mode_for(e) -> str | None:
    """Keep an imported PROP_MODE if it is consistent with the stored path;
    otherwise derive it from the path."""
    orig = str(e.extra.get("PROP_MODE", "")).upper()
    if orig:
        mapped = _PROP_TO_PATH.get(orig)
        if mapped is e.path or (mapped is None and e.path in (Path.DIRECT, Path.UNKNOWN)):
            return orig
    return _PROP_MODE.get(e.path)


def _field(name: str, value) -> str:
    if not _FIELD_NAME.fullmatch(name) or name in _RESERVED:
        raise ValueError(f"invalid ADIF field name {name!r}")
    s = str(value)
    if not s.isascii():
        raise ValueError(f"ADIF field {name} must be ASCII")
    return f"<{name}:{len(s)}>{s}"


def _date_time(dt: datetime) -> tuple[str, str]:
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y%m%d"), dt.strftime("%H%M%S")


MACHINE_SOURCES = frozenset({"asr", "cw"})


def unconfirmed_machine(e) -> bool:
    """An SWL entry derived by a machine (e.g. from a transcript, #20) that no
    operator has confirmed yet; it is not exported by default."""
    return e.kind is Kind.SWL and e.source in MACHINE_SOURCES and not e.call_checked_by


# Written from a stored DXCC hint (#31), never from `extra`: a copy that came in
# with an imported file is kept in the database but not re-exported.
HINT_FIELDS = frozenset({"APP_BORG_DXCC_HINT", "APP_BORG_DXCC_HINT_PREFIX",
                         "APP_BORG_DXCC_HINT_SOURCE", "APP_BORG_DXCC_CHECK"})


def _hint_fields(h) -> list[str]:
    """APP fields for a stored hint. The hint is left out if its entity name or
    prefix is not ASCII (ADI); the comparison result is a closed list and always
    written when the entry has DXCC/COUNTRY."""
    f = []
    if h.entity is not None and h.entity.isascii() and (h.prefix or "").isascii():
        f.append(_field("APP_BORG_DXCC_HINT", h.entity))
        f.append(_field("APP_BORG_DXCC_HINT_PREFIX", h.prefix))
        f.append(_field("APP_BORG_DXCC_HINT_SOURCE",
                        f"CTY {h.cty_version or 'unknown'}"))
    if h.adif_check is not None:
        f.append(_field("APP_BORG_DXCC_CHECK", h.adif_check))
    return f


def export(entries, include_unconfirmed_machine: bool = False, hints=None) -> str:
    """ADIF text for QSO and SWL entries. Unconfirmed machine-derived SWL entries
    are left out unless `include_unconfirmed_machine` is set. `hints` (entry id ->
    stored DXCC hint, `Logbook.dxcc_hints()`) adds the APP_BORG_DXCC_* fields; the
    file's own DXCC/COUNTRY are exported unchanged from `extra`."""
    out = [f"BORG logbook export\n{_field('ADIF_VER', ADIF_VERSION)} "
           f"{_field('PROGRAMID', PROGRAM_ID)} <EOH>\n"]
    for e in entries:
        e = e.validated()
        if e.kind not in (Kind.QSO, Kind.SWL):
            continue
        if not include_unconfirmed_machine and unconfirmed_machine(e):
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
        pm = _prop_mode_for(e)
        if pm:
            f.append(_field("PROP_MODE", pm))
        f.append(_field("APP_BORG_PATH", e.path.value))  # never pass network-linked off as RF
        if e.repeater_id:
            f.append(_field("APP_BORG_REPEATER_ID", e.repeater_id))
        for name, attr in _GRID.items():
            if getattr(e, attr):
                f.append(_field(name, getattr(e, attr)))
        for name, attr in _STATION_TEXT.items():
            if getattr(e, attr):
                f.append(_field(name, getattr(e, attr)))
        if e.tx_pwr_w is not None:
            f.append(_field("TX_PWR", _adif_number(e.tx_pwr_w)))
        if e.kind is Kind.SWL:
            f.append(_field("SWL", "Y"))
        else:
            f.append(_field("QSL_RCVD", "Y" if e.qsl_rcvd else "N"))
        if hints and e.id in hints:
            f += _hint_fields(hints[e.id])
        emitted = {x[1:x.index(":")] for x in f}
        for k, v in sorted(e.extra.items()):
            # Foreign QSL claims stay in the database but are not re-exported:
            # only this log's own qsl_rcvd is written.
            if (k.upper() not in emitted and k.upper() not in ADIF_ATTRIBUTE_FIELDS
                    and k.upper() not in HINT_FIELDS and not _is_qsl_claim(k)):
                f.append(_field(k.upper(), v))
        out.append(" ".join(f) + " <EOR>\n")
    return "".join(out)


_TAG = re.compile(r"<([A-Za-z0-9_]+)(?::(\d+)(?::[A-Za-z])?)?>")


def parse(text: str) -> list[dict]:
    """Parse ADI text into a list of {FIELD: value} dicts (header skipped)."""
    if not text.isascii():
        raise ValueError("ADI must be ASCII (lengths are byte counts); use ADX for non-ASCII")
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


def _adif_number(v: float) -> str:
    """ADIF Number: digits with an optional decimal point, never an exponent (1e-05)."""
    s = format(v, ".6f").rstrip("0").rstrip(".")
    if s in ("", "0", "-0"):
        raise ValueError(f"{v!r} rounds to 0 at 6 decimals")
    return s


def _number(v):
    try:
        return float(v) if v is not None and str(v).strip() else None
    except ValueError:
        return None


def _accepted(kind: Kind, **field) -> bool:
    """Would Entry.validated accept this one station field for this kind? Checked on
    a bare entry, so an unusable value stays in extra instead of rejecting the record."""
    probe = Entry(kind=kind,
                  start_utc=datetime(2000, 1, 1, tzinfo=timezone.utc),
                  call_raw=None if kind is Kind.RX_EVENT else "DL1ABC", **field)
    try:
        probe.validated()
    except ValueError:
        return False
    return True


def _dt(d: str | None, t: str | None):
    if not d:
        return None
    t = (t or "0000").ljust(6, "0")
    return datetime.strptime(d + t, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def record_to_entry(r: dict) -> Entry:
    swl = r.get("SWL", "").upper() == "Y"
    freq = float(r["FREQ"]) if r.get("FREQ") else None
    freq_rx = float(r["FREQ_RX"]) if r.get("FREQ_RX") else None
    used = set(_IMPORTED)
    if swl:  # an SWL report only has a receive frequency
        rx, tx = (freq_rx, None) if freq_rx is not None else (freq, None)
        used.add("FREQ_RX" if freq_rx is not None else "FREQ")
    else:
        rx, tx = freq_rx, freq
        used |= {"FREQ", "FREQ_RX"}
    # BAND: consumed if it agrees with the band of the frequency that carries it
    # (TX for a QSO, RX for an SWL report); a contradiction rejects the record. Without
    # a usable frequency BAND stays in extra as the fallback that Entry.band reads.
    band_mhz = rx if swl else (tx if tx is not None else rx)
    derived = band_for_mhz(band_mhz)
    if r.get("BAND") and derived is not None:
        if r["BAND"].strip().lower() != derived:
            raise ValueError(f"BAND {r['BAND']!r} does not match frequency {band_mhz} MHz "
                             f"({derived})")
        used.add("BAND")
    path = _path_from_record(r)
    grids = {}
    for name, attr in _GRID.items():
        v = r.get(name) or ""
        if len(v) in (4, 6) and _valid_locator(v):
            grids[attr] = v
            used.add(name)
    kind = Kind.SWL if swl else Kind.QSO_CANDIDATE
    station = {}
    for name, attr in _STATION_TEXT.items():
        v = (r.get(name) or "").strip()
        if v and _accepted(kind, **{attr: v}):
            station[attr] = v
            used.add(name)
    pwr = _number(r.get("TX_PWR"))
    if pwr is not None and _accepted(kind, tx_pwr_w=pwr):
        station["tx_pwr_w"] = pwr
        used.add("TX_PWR")
    return Entry(
        **grids, **station,
        kind=kind,
        call_raw=r.get("CALL"),
        own_call=r.get("STATION_CALLSIGN") or None,
        start_utc=_dt(r.get("QSO_DATE"), r.get("TIME_ON")),
        end_utc=_dt(r.get("QSO_DATE_OFF"), r.get("TIME_OFF")),
        rx_mhz=rx,
        tx_mhz=tx,
        mode=r.get("MODE") or None,
        rst_sent=r.get("RST_SENT") or None,
        rst_rcvd=r.get("RST_RCVD") or None,
        path=path,
        repeater_id=r.get("APP_BORG_REPEATER_ID") or None,
        source="adif-import",
        extra={k: v for k, v in r.items() if k not in used},
    ).validated()


def plan(logbook, text: str, owner_id: str | None = None) -> list[tuple]:
    """What an import of `text` would do, record by record, without writing:
    (record number from 1, status, entry or None, reason or None) with status
    "new", "duplicate" (same call, band, mode and start minute as an entry in
    the log or an earlier record of the file) or "rejected" (reason given).
    `owner_id` ('station' or u-…) is set on every entry; None leaves it unset,
    which counts as the station. A file that cannot be parsed raises ValueError."""
    if owner_id is not None and not is_valid_owner(owner_id):
        raise ValueError("owner_id must be 'station' or a pseudonymous user id u-…")
    out, seen = [], set()
    for i, r in enumerate(parse(text)):
        try:
            e = record_to_entry(r)
            if owner_id is not None:
                e = replace(e, owner_id=owner_id).validated()
        except (ValueError, KeyError) as exc:
            out.append((i + 1, "rejected", None, str(exc)))
            continue
        key = (e.call, e.start_utc.isoformat()[:16], e.band, (e.mode or "").upper())
        if key in seen or logbook.find_duplicate(e):
            out.append((i + 1, "duplicate", e, None))
            continue
        seen.add(key)
        out.append((i + 1, "new", e, None))
    return out


def import_into(logbook, text: str, by: str = "adif-import",
               owner_id: str | None = None, skip_rejected: bool = False) -> dict:
    """Import ADI text. Duplicates (also within the file) are skipped.
    Default: atomic, any invalid record aborts the whole import before anything
    is written. `skip_rejected=True` (the `import-adif` CLI, operator decision
    31.12.2026): invalid records are skipped and every new record is written in
    one transaction; the result then also counts `rejected`. A file that does not
    parse as a whole always raises. `owner_id` as in `plan`."""
    steps = plan(logbook, text, owner_id)
    rejected = [(n, reason) for n, status, _e, reason in steps if status == "rejected"]
    if rejected and not skip_rejected:
        n, reason = rejected[0]
        raise ValueError(f"ADIF record {n}: {reason}")
    new = [e for _n, status, e, _r in steps if status == "new"]
    logbook.add_many(new, by=by, reason="ADIF import")
    result = {"added": len(new), "duplicates": len(steps) - len(new) - len(rejected)}
    if skip_rejected:
        result["rejected"] = len(rejected)
    return result
