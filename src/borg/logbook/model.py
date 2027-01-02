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


# ADIF fields the exporter writes from Entry attributes. Copies of them in
# `extra` are never exported, so `extra` cannot override what the entry says.
ADIF_ATTRIBUTE_FIELDS = frozenset({
    "CALL", "STATION_CALLSIGN", "QSO_DATE", "TIME_ON", "QSO_DATE_OFF", "TIME_OFF",
    "FREQ", "FREQ_RX", "BAND", "MODE", "RST_SENT", "RST_RCVD", "SWL", "PROP_MODE", "QSL_RCVD",
    "APP_BORG_PATH", "APP_BORG_REPEATER_ID"})
# Fields that describe what the operator confirmed. On a confirmed QSO they
# cannot be changed, neither as attributes nor inside `extra`. SUBMODE,
# OPERATOR and BAND_RX have no attribute; they live in `extra` and are exported
# from there, but are locked like the others.
ADIF_CORE_FIELDS = ADIF_ATTRIBUTE_FIELDS | {"SUBMODE", "OPERATOR", "BAND_RX"}


# Fields that can carry their own source and confidence (#31, Entry.field_sources).
SOURCED_FIELDS = frozenset({
    "call_raw", "own_call", "start_utc", "end_utc", "rx_mhz", "tx_mhz", "mode", "rst_sent",
    "rst_rcvd", "path", "repeater_id", "locator", "own_locator", "my_rig", "my_antenna",
    "tx_pwr_w", "country"})
MAX_SOURCE_TEXT = 32


def field_source(e, name: str) -> dict:
    """{"source", "confidence", "per_field"} of one attribute: its own entry in
    `field_sources`, else the entry's `source` and `confidence` (per_field False)."""
    if name not in SOURCED_FIELDS:
        raise ValueError(f"{name} has no per-field source")
    fs = (e.field_sources or {}).get(name)
    if fs is not None:
        return {"source": fs["source"], "confidence": fs.get("confidence"), "per_field": True}
    return {"source": e.source, "confidence": e.confidence, "per_field": False}


# Own station profile per entry (#31): short logged text, not a device inventory.
MAX_STATION_TEXT = 64
MAX_TX_PWR_W = 10_000       # a plausibility bound for a logged value, not a licence limit
MIN_TX_PWR_W = 0.000001     # 1 uW: the smallest value ADIF gets without an exponent

_OWNER = re.compile(r"station|u-[a-z0-9-]{1,64}")
STATION_OWNER = "station"


def is_valid_owner(value) -> bool:
    """'station' or a pseudonymous user id u-… (the rule of Entry.owner_id)."""
    return isinstance(value, str) and _OWNER.fullmatch(value) is not None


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
# Control characters (tab, newline, NUL, ...), refused in short identifier fields.
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def normalize_call(raw) -> str:
    """Uppercase, strip whitespace; raise ValueError if it is not callsign-shaped."""
    if not isinstance(raw, str):
        raise ValueError("callsign must be a string")
    call = re.sub(r"\s+", "", raw).upper()
    if not _CALL.fullmatch(call) or not re.search(r"[0-9]", call) or not re.search(r"[A-Z]", call):
        raise ValueError(f"not a callsign: {raw!r}")
    return call


# ADIF 3.1.4 Band enumeration (adif.org/314, "Band"), lower/upper edge in MHz.
_BANDS = (
    ("2190m", 0.1357, 0.1378),
    ("630m", 0.472, 0.479),
    ("560m", 0.501, 0.504),
    ("160m", 1.8, 2.0),
    ("80m", 3.5, 4.0),
    ("60m", 5.06, 5.45),
    ("40m", 7.0, 7.3),
    ("30m", 10.1, 10.15),
    ("20m", 14.0, 14.35),
    ("17m", 18.068, 18.168),
    ("15m", 21.0, 21.45),
    ("12m", 24.89, 24.99),
    ("10m", 28.0, 29.7),
    ("8m", 40, 45),
    ("6m", 50, 54),
    ("5m", 54.000001, 69.9),
    ("4m", 70, 71),
    ("2m", 144, 148),
    ("1.25m", 222, 225),
    ("70cm", 420, 450),
    ("33cm", 902, 928),
    ("23cm", 1240, 1300),
    ("13cm", 2300, 2450),
    ("9cm", 3300, 3500),
    ("6cm", 5650, 5925),
    ("3cm", 10000, 10500),
    ("1.25cm", 24000, 24250),
    ("6mm", 47000, 47200),
    ("4mm", 75500, 81000),
    ("2.5mm", 119980, 123000),
    ("2mm", 134000, 149000),
    ("1mm", 241000, 250000),
    ("submm", 300000, 7500000),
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


def _checked_country(v) -> str:
    """An ISO code of the country catalog, counted or listed as an edge case."""
    from .countries import known_codes          # late: the catalog module reads a file
    if not isinstance(v, str) or not v.strip():
        raise ValueError("country must be an ISO 3166-1 alpha-2 code")
    code = v.strip().upper()
    if code not in known_codes():
        raise ValueError(f"country {code!r} is not in the country catalog "
                         "(contracts/logbook-countries.v1.json)")
    return code


def _checked_sources(fs) -> dict:
    """Validated copy of Entry.field_sources (see SOURCED_FIELDS)."""
    if fs is None:
        return {}
    if not isinstance(fs, dict):
        raise ValueError("field_sources must be a mapping")
    out = {}
    for name, v in fs.items():
        if name not in SOURCED_FIELDS:
            raise ValueError(f"field_sources: {name!r} cannot carry a source")
        if not isinstance(v, dict) or set(v) - {"source", "confidence"}:
            raise ValueError(f"field_sources[{name}] must be {{source, confidence}}")
        src, conf = v.get("source"), v.get("confidence")
        if (not isinstance(src, str) or not src.strip() or len(src) > MAX_SOURCE_TEXT
                or not src.isascii() or _CTRL.search(src)):
            raise ValueError(f"field_sources[{name}].source must be short ASCII text")
        if conf is not None and (not isinstance(conf, (int, float)) or isinstance(conf, bool)
                                 or not 0.0 <= conf <= 1.0):
            raise ValueError(f"field_sources[{name}].confidence must be within 0..1")
        out[name] = {"source": src.strip(), "confidence": conf}
    return out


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
    locator: str | None = None           # other station, Maidenhead 4/6 (ADIF GRIDSQUARE)
    own_locator: str | None = None       # own station, Maidenhead 4/6 (ADIF MY_GRIDSQUARE)
    my_rig: str | None = None            # own radio as logged (ADIF MY_RIG), only if known
    my_antenna: str | None = None        # own antenna as logged (ADIF MY_ANTENNA), only if known
    tx_pwr_w: float | None = None        # own transmit power in W (ADIF TX_PWR); qso only
    # Country of the other station, ISO 3166-1 alpha-2 from the country catalog (#31),
    # recorded by the operator; never derived from a callsign prefix.
    country: str | None = None
    source: str = "manual"               # manual | adif-import | asr (#20) | ...
    confidence: float | None = None      # 0..1 for machine-derived fields
    operator_confirmed_by: str | None = None
    operator_confirmed_at: datetime | None = None
    # The operator checked the heard callsign of an SWL entry (`Logbook.confirm_swl`).
    # Not a QSO confirmation: an SWL entry stays an SWL entry (#31).
    call_checked_by: str | None = None
    call_checked_at: datetime | None = None
    qsl_rcvd: bool = False
    notes: str | None = None
    # Pseudonymous owner (borg.identity user id "u-…") or "station" for shared station
    # events. None (older data) counts as "station". Never exported to ADIF (#51, #56).
    owner_id: str | None = None
    id: str | None = None
    extra: dict = field(default_factory=dict)  # unknown ADIF fields, kept verbatim
    # Per-field origin (#31): {attribute: {"source": str, "confidence": float | None}}.
    # A field without an entry here has the entry's own source and confidence.
    field_sources: dict = field(default_factory=dict)

    @property
    def call(self) -> str | None:
        return normalize_call(self.call_raw) if self.call_raw else None

    @property
    def band(self) -> str | None:
        """ADIF semantics: BAND is the transmit band. Falls back to the RX
        frequency (SWL), then to an imported BAND field if no frequency maps to a band."""
        mhz = self.tx_mhz if self.tx_mhz is not None else self.rx_mhz
        band = band_for_mhz(mhz)
        if band is not None:
            return band
        b = self.extra.get("BAND") if isinstance(self.extra, dict) else None
        return b.lower() if isinstance(b, str) and b else None

    def validated(self) -> "Entry":
        """Return a normalized copy or raise ValueError on rule violations."""
        kind = Kind(self.kind)
        e = replace(self, kind=kind, path=Path(self.path), start_utc=parse_utc(self.start_utc),
                    end_utc=parse_utc(self.end_utc) if self.end_utc is not None else None,
                    operator_confirmed_at=(parse_utc(self.operator_confirmed_at)
                                           if self.operator_confirmed_at is not None else None),
                    call_checked_at=(parse_utc(self.call_checked_at)
                                     if self.call_checked_at is not None else None))
        if e.end_utc is not None and e.end_utc < e.start_utc:
            raise ValueError("end_utc before start_utc")
        if e.owner_id is not None and not is_valid_owner(e.owner_id):
            raise ValueError("owner_id must be 'station' or a pseudonymous user id u-…")
        if kind in (Kind.SWL, Kind.QSO_CANDIDATE, Kind.QSO) and not e.call_raw:
            raise ValueError(f"{kind.value} needs a callsign")
        if e.call_raw:
            e.call  # raises if malformed
        if e.own_call:
            e = replace(e, own_call=normalize_call(e.own_call))
        # Imported here: borg.contest imports borg.logbook (circular at module level).
        from borg.contest.locator import LocatorError, validate_locator
        for name in ("locator", "own_locator"):
            v = getattr(e, name)
            if v is not None:
                try:
                    e = replace(e, **{name: validate_locator(v)})
                except LocatorError as err:
                    raise ValueError(f"{name}: {err}") from None
        if kind is Kind.RX_EVENT and e.locator is not None:
            raise ValueError("an rx_event has no identified station, so no station locator")
        e = replace(e, field_sources=_checked_sources(e.field_sources))
        if e.country is not None:
            if kind is Kind.RX_EVENT:
                raise ValueError("an rx_event has no identified station, so no country")
            e = replace(e, country=_checked_country(e.country))
        for name in ("my_rig", "my_antenna"):
            v = getattr(e, name)
            if v is not None:
                if not isinstance(v, str) or not v.strip():
                    raise ValueError(f"{name} must be non-empty text")
                v = v.strip()
                if len(v) > MAX_STATION_TEXT or not v.isascii() or _CTRL.search(v):
                    raise ValueError(f"{name} must be ASCII text of at most "
                                     f"{MAX_STATION_TEXT} characters without control characters")
                e = replace(e, **{name: v})
        if e.tx_pwr_w is not None:
            v = e.tx_pwr_w
            if (not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v)
                    or not MIN_TX_PWR_W <= v <= MAX_TX_PWR_W):
                raise ValueError(f"tx_pwr_w must be a number from {MIN_TX_PWR_W} to {MAX_TX_PWR_W} W")
            if kind in (Kind.SWL, Kind.RX_EVENT):
                raise ValueError(f"{kind.value} has no transmission, so no transmit power")
        for name in ("rx_mhz", "tx_mhz"):
            v = getattr(e, name)
            if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool)
                                  or not math.isfinite(v) or v <= 0):
                raise ValueError(f"{name} must be a positive finite number")
        if kind in (Kind.SWL, Kind.RX_EVENT) and e.tx_mhz is not None:
            raise ValueError(f"{kind.value} has no transmit frequency")
        if e.operator_confirmed_at is not None and e.operator_confirmed_at < e.start_utc:
            raise ValueError("confirmation cannot precede the contact")
        if e.confidence is not None and (not isinstance(e.confidence, (int, float))
                                         or isinstance(e.confidence, bool)
                                         or not 0.0 <= e.confidence <= 1.0):
            raise ValueError("confidence must be within 0..1")
        confirmed = bool(e.operator_confirmed_by) and e.operator_confirmed_at is not None
        if kind is Kind.QSO and not confirmed:
            raise ValueError("a QSO requires operator confirmation (operator and time)")
        if kind is Kind.QSO and not e.own_call:
            raise ValueError("a QSO requires own_call")
        if kind is not Kind.QSO and (e.operator_confirmed_by or e.operator_confirmed_at):
            raise ValueError("operator confirmation is only meaningful for kind 'qso'")
        if (e.call_checked_by is None) != (e.call_checked_at is None):
            raise ValueError("call_checked_by and call_checked_at go together")
        if e.call_checked_by is not None:
            if kind is not Kind.SWL:
                raise ValueError("only an swl entry has a checked callsign")
            if not isinstance(e.call_checked_by, str) or not e.call_checked_by.strip():
                raise ValueError("call_checked_by must name the operator")
            if e.call_checked_at < e.start_utc:
                raise ValueError("a callsign cannot be checked before it was heard")
        if e.qsl_rcvd and kind is not Kind.QSO:
            raise ValueError("a QSL can only confirm a QSO")
        # Short identifier fields: no control characters (tab, newline, ...). They have
        # no meaning there and would break line-based output such as `list`/`stats`.
        for name in ("mode", "repeater_id", "source", "rst_sent", "rst_rcvd"):
            v = getattr(e, name)
            if v is not None and (not isinstance(v, str) or _CTRL.search(v)):
                raise ValueError(f"{name} must be text without control characters")
        return e
