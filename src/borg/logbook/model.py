# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Logbook data model. Pure, no I/O.

Kinds are strictly separated. Nothing heard is ever a QSO by itself:
  RX_EVENT       something was received (carrier, repeater ID, speech), no station identified
  SWL            a station was heard and identified (short-wave-listener report)
  QSO_CANDIDATE  a two-way contact may have happened; NOT counted as a QSO
  QSO            a two-way contact confirmed by the operator (operator + time required)
An external QSL confirmation is a separate field and never creates a QSO.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum


class Kind(str, Enum):
    RX_EVENT = "rx_event"
    SWL = "swl"
    QSO_CANDIDATE = "qso_candidate"
    QSO = "qso"


class Path(str, Enum):
    DIRECT = "direct"
    REPEATER = "repeater"
    NETWORK_LINKED = "network-linked"
    UNKNOWN = "unknown"


# Loose amateur callsign shape incl. portable prefixes/suffixes, e.g. PA/N0CALL/P.
# A shape check only: it says nothing about licence, country or location.
_CALL = re.compile(r"[A-Z0-9]{1,8}(/[A-Z0-9]{1,8}){0,2}")


def normalize_call(raw) -> str:
    """Uppercase, strip whitespace; raise ValueError if it is not callsign-shaped."""
    if not isinstance(raw, str):
        raise ValueError("callsign must be a string")
    call = re.sub(r"\s+", "", raw).upper()
    if not _CALL.fullmatch(call) or not re.search(r"[0-9]", call) or not re.search(r"[A-Z]", call):
        raise ValueError(f"not a callsign: {raw!r}")
    return call


# ADIF band table (subset: bands relevant to the current BORG hardware), MHz.
_BANDS = (
    ("10m", 28.0, 29.7),
    ("6m", 50.0, 54.0),
    ("2m", 144.0, 148.0),
    ("1.25m", 222.0, 225.0),
    ("70cm", 420.0, 450.0),
)


def band_for_mhz(mhz) -> str | None:
    if mhz is None:
        return None
    for name, lo, hi in _BANDS:
        if lo <= mhz <= hi:
            return name
    return None


def parse_utc(value) -> datetime:
    """Accept aware datetimes or ISO strings with explicit UTC offset; return UTC."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware (UTC)")
    return value.astimezone(timezone.utc).replace(microsecond=0)


@dataclass(frozen=True)
class Entry:
    kind: Kind
    start_utc: datetime
    call_raw: str | None = None          # as heard/typed
    own_call: str | None = None
    end_utc: datetime | None = None
    rx_mhz: float | None = None
    tx_mhz: float | None = None
    mode: str | None = None
    rst_sent: str | None = None
    rst_rcvd: str | None = None
    path: Path = Path.UNKNOWN
    repeater_id: str | None = None
    source: str = "manual"               # manual | adif-import | asr (#20) | ...
    confidence: float | None = None      # 0..1 for machine-derived fields
    operator_confirmed_by: str | None = None
    operator_confirmed_at: datetime | None = None
    qsl_rcvd: bool = False
    notes: str | None = None
    id: str | None = None
    extra: dict = field(default_factory=dict)  # unknown ADIF fields, kept verbatim

    @property
    def call(self) -> str | None:
        return normalize_call(self.call_raw) if self.call_raw else None

    @property
    def band(self) -> str | None:
        """ADIF semantics: BAND is the transmit band. Falls back to the RX
        frequency (SWL), then to an imported BAND field without frequency."""
        mhz = self.tx_mhz if self.tx_mhz is not None else self.rx_mhz
        if mhz is not None:
            return band_for_mhz(mhz)
        b = self.extra.get("BAND") if isinstance(self.extra, dict) else None
        return b.lower() if isinstance(b, str) and b else None

    def validated(self) -> "Entry":
        """Return a normalized copy or raise ValueError on rule violations."""
        kind = Kind(self.kind)
        e = replace(self, kind=kind, path=Path(self.path), start_utc=parse_utc(self.start_utc),
                    end_utc=parse_utc(self.end_utc) if self.end_utc is not None else None,
                    operator_confirmed_at=(parse_utc(self.operator_confirmed_at)
                                           if self.operator_confirmed_at is not None else None))
        if e.end_utc is not None and e.end_utc < e.start_utc:
            raise ValueError("end_utc before start_utc")
        if kind in (Kind.SWL, Kind.QSO_CANDIDATE, Kind.QSO) and not e.call_raw:
            raise ValueError(f"{kind.value} needs a callsign")
        if e.call_raw:
            e.call  # raises if malformed
        if e.own_call:
            e = replace(e, own_call=normalize_call(e.own_call))
        for name in ("rx_mhz", "tx_mhz"):
            v = getattr(e, name)
            if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool)
                                  or not math.isfinite(v) or v <= 0):
                raise ValueError(f"{name} must be a positive finite number")
        if kind in (Kind.SWL, Kind.RX_EVENT) and e.tx_mhz is not None:
            raise ValueError(f"{kind.value} has no transmit frequency")
        if e.operator_confirmed_at is not None and e.operator_confirmed_at < e.start_utc:
            raise ValueError("confirmation cannot precede the contact")
        if e.confidence is not None and not 0.0 <= e.confidence <= 1.0:
            raise ValueError("confidence must be within 0..1")
        confirmed = bool(e.operator_confirmed_by) and e.operator_confirmed_at is not None
        if kind is Kind.QSO and not confirmed:
            raise ValueError("a QSO requires operator confirmation (operator and time)")
        if kind is Kind.QSO and not e.own_call:
            raise ValueError("a QSO requires own_call")
        if kind is not Kind.QSO and (e.operator_confirmed_by or e.operator_confirmed_at):
            raise ValueError("operator confirmation is only meaningful for kind 'qso'")
        if e.qsl_rcvd and kind is not Kind.QSO:
            raise ValueError("a QSL can only confirm a QSO")
        return e
