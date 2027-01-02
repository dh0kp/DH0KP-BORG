# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Operator corrections from the command line (#31, stage A).

`correct ENTRY_ID --set FIELD=VALUE ...` goes through `Logbook.correct()`, so the
previous state is kept in the append-only `revisions` table (who, when, why,
before, after) and every rule of that method applies: no kind, id, owner,
source or confirmation change, locked core fields on a confirmed QSO, a
corrected callsign removes the operator's callsign check of an SWL entry.

Only the fields in CORRECTABLE can be set here. They are what an operator types
or hears and may get wrong. Left out on purpose:
  band        derived from the frequency (Entry.band); correct rx_mhz/tx_mhz instead
  path, repeater_id
              the conservative path claim of an import (network-linked is never
              relabelled direct) should not be weakened by one typed word
  own_call    set when the operator confirms a QSO (confirm_qso)
  source, confidence
              describe where the entry came from, not what was heard
  owner_id, id, kind, operator_confirmed_*, call_checked_*, qsl_rcvd, extra
              identity, ownership and confirmation have their own flows or none
"""
from __future__ import annotations

import json
import math
from dataclasses import fields

from .model import Entry, Kind, band_for_mhz, parse_utc
from .store import Logbook

# CLI name -> Entry attribute.
CORRECTABLE = {
    "call": "call_raw",
    "start_utc": "start_utc",
    "end_utc": "end_utc",
    "rx_mhz": "rx_mhz",
    "tx_mhz": "tx_mhz",
    "mode": "mode",
    "rst_sent": "rst_sent",
    "rst_rcvd": "rst_rcvd",
    "locator": "locator",
    "own_locator": "own_locator",
    "my_rig": "my_rig",
    "my_antenna": "my_antenna",
    "tx_pwr_w": "tx_pwr_w",
    "country": "country",
    "notes": "notes",
}
# An empty value clears a field (None); these cannot be cleared.
NOT_CLEARABLE = frozenset({"call", "start_utc"})


def _value(name: str, raw: str):
    """Typed value of one --set, the same conversions as add-rx/add-swl."""
    if raw == "":
        if name in NOT_CLEARABLE:
            raise ValueError(f"{name} cannot be cleared")
        return None
    if name in ("start_utc", "end_utc"):
        try:
            return parse_utc(raw)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None
    if name in ("rx_mhz", "tx_mhz"):
        try:
            v = float(raw)
        except ValueError:
            raise ValueError(f"{name} must be a number in MHz, not {raw!r}") from None
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"{name} must be a positive finite number")
        return v
    if name == "tx_pwr_w":
        try:
            return float(raw)
        except ValueError:
            raise ValueError(f"tx_pwr_w must be a number in W, not {raw!r}") from None
    if name == "mode":
        return raw.upper()
    return raw


def parse_sets(items) -> dict:
    """{attribute: value} of the FIELD=VALUE strings; raises ValueError for a
    missing '=', an unknown or repeated field or a value of the wrong type."""
    changes, seen = {}, set()
    for item in items or ():
        name, sep, raw = item.partition("=")
        name = name.strip().lower()
        if not sep:
            raise ValueError(f"--set needs FIELD=VALUE, not {item!r}")
        if name not in CORRECTABLE:
            raise ValueError(f"field {name!r} cannot be corrected here; allowed: "
                             f"{', '.join(CORRECTABLE)}")
        if name in seen:
            raise ValueError(f"field {name!r} is given more than once")
        seen.add(name)
        changes[CORRECTABLE[name]] = _value(name, raw)
    if not changes:
        raise ValueError("nothing to correct: give at least one --set FIELD=VALUE")
    return changes


def check(old: Entry, changes: dict) -> None:
    """Rules of insert and import that `Entry.validated()` does not hold:
    an rx_event has no callsign (add-rx), and an imported BAND kept as fallback
    must agree with a frequency that now carries the band (import-adif)."""
    if old.kind is Kind.RX_EVENT and changes.get("call_raw"):
        raise ValueError("an rx_event has no callsign; an identified station is an swl entry")
    tx = changes.get("tx_mhz", old.tx_mhz)
    rx = changes.get("rx_mhz", old.rx_mhz)
    derived = band_for_mhz(tx if tx is not None else rx)
    b = old.extra.get("BAND") if isinstance(old.extra, dict) else None
    if isinstance(b, str) and b.strip() and derived is not None \
            and b.strip().lower() != derived:
        raise ValueError(f"the imported BAND {b!r} does not match the corrected frequency "
                         f"({derived})")


def _show(v) -> str:
    if hasattr(v, "isoformat"):
        v = v.isoformat()
    elif hasattr(v, "value"):
        v = v.value
    return json.dumps(v, ensure_ascii=False)   # one line, also for notes with newlines


def diff(old: Entry, new: Entry) -> list[tuple[str, str, str]]:
    """(field, old, new) for every attribute that differs; values as JSON."""
    out = []
    for f in fields(Entry):
        a, b = getattr(old, f.name), getattr(new, f.name)
        if a != b:
            out.append((f.name, _show(a), _show(b)))
    return out


def apply(lb: Logbook, entry_id: str, changes: dict, by: str, reason: str):
    """Check, then correct through Logbook.correct(). Returns (old, new, diff);
    nothing is written if no value changes (new is then old)."""
    old = lb.get(entry_id)
    check(old, changes)
    changes = {k: v for k, v in changes.items() if getattr(old, k) != v}
    if not changes:
        return old, old, []
    new = lb.correct(entry_id, by=by, reason=reason, **changes)
    return old, new, diff(old, new)
