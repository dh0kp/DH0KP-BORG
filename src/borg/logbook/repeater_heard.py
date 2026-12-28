# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A repeater id match (#20, borg.ear.ident) as a logbook entry (#31).

`entry_from_match(match)` turns one match into at most one unsaved entry, and stores
nothing itself. The identification is an event of its own, kept apart from an SWL
entry of another station and from a QSO:

- observed:  an rx_event with repeater_id and path "repeater": the id was decoded
  exactly. Still not operator-confirmed; that stays with the operator.
- candidate: an rx_event without repeater_id. The note says which id it may be, the
  word that was read and why; the expected id is never entered as observed.
- conflict:  an rx_event without repeater_id; the note gives the word that was read.
- unknown:   no entry.

Data-sparing: start time, path, the observed id and the source `cw`. The receive
frequency only if the caller gives it from a named configuration, never from the
repeater profile; never a transmit frequency, never a confidence that would read
as a probability. Other callsign-like words are named in the note for the operator,
not logged as SWL entries. `record` adds one entry in one transaction; the entry id
is derived from the decode event id, so the same event is recorded only once.
"""
from __future__ import annotations

import uuid

from .model import Entry, Kind, Path
from .store import LogbookError

SOURCE = "cw"
MAX_NOTE = 200
STATES = ("observed", "candidate", "conflict", "unknown")
_NEEDED = ("state", "event_id", "utc_start", "observed_token", "matched_id", "basis")
_NS = uuid.UUID("0b6f3c1e-2d0a-5a8e-9c41-7d2f6b1e0a20")   # fixed namespace for entry ids


def entry_id_for(event_id: str) -> str:
    """The logbook entry id of a decode event: the same event, the same id."""
    return str(uuid.uuid5(_NS, "repeater-id|" + str(event_id)))


def _clip(text: str) -> str:
    return text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1] + "…"


def entry_from_match(match: dict, *, rx_mhz=None, rx_mhz_source=None, mode=None,
                     owner_id=None) -> Entry | None:
    """One unsaved, validated rx_event for an observed, candidate or conflict match;
    None for unknown. rx_mhz needs rx_mhz_source (where the value comes from)."""
    if not isinstance(match, dict) or match.get("format") != "borg.repeater-id-match" \
            or match.get("version") != "1":
        raise ValueError("needs a repeater id match v1 (borg.ear.ident)")
    missing = [k for k in _NEEDED if k not in match]
    if missing:
        raise ValueError("incomplete repeater id match: missing " + ", ".join(missing))
    if not isinstance(match["event_id"], str) or not match["event_id"]:
        raise ValueError("event_id must be a non-empty string")
    state = match.get("state")
    if state not in STATES:
        raise ValueError(f"unknown state {state!r}")
    if rx_mhz is not None and not rx_mhz_source:
        raise ValueError("rx_mhz needs rx_mhz_source (a named configuration)")
    if rx_mhz_source is not None:
        if rx_mhz is None:
            raise ValueError("rx_mhz_source without rx_mhz")
        if not isinstance(rx_mhz_source, str) or not rx_mhz_source.isprintable():
            raise ValueError("rx_mhz_source must be printable text")
    if state == "unknown":
        return None
    tok, ident, basis = match["observed_token"], match["matched_id"], match["basis"]
    event = str(match["event_id"])[:8]
    if state == "observed":
        note = f"repeater id {ident} decoded in CW ({basis}), not operator-confirmed"
    elif state == "candidate":
        note = f"repeater id candidate {ident}, not observed: read {tok} ({basis})"
    else:
        note = f"CW word {tok} fits no expected repeater id (conflict)"
    others = match.get("other_tokens") or []
    if others:
        note += "; other callsign-like words: " + ", ".join(others)
    if rx_mhz is not None:
        note += f"; rx from {rx_mhz_source}"
    note += f"; event {event}"
    e = Entry(kind=Kind.RX_EVENT, start_utc=match["utc_start"],
              repeater_id=ident if state == "observed" else None,
              path=Path.REPEATER if state == "observed" else Path.UNKNOWN,
              rx_mhz=rx_mhz, mode=mode, source=SOURCE, confidence=None,
              notes=_clip(note), owner_id=owner_id, id=entry_id_for(match["event_id"]))
    return e.validated()


def record(logbook, match: dict, **kw) -> list[str]:
    """Add the entry of `entry_from_match`, written by `cw`; returns the new id, if any.
    Idempotent per decode event: an event already in the logbook adds nothing. Different
    events are never merged (nothing shows two were the same transmission)."""
    e = entry_from_match(match, **kw)
    if e is None:
        return []
    try:
        logbook.get(e.id)
        return []                            # this event is already recorded
    except LogbookError:
        pass
    if e.kind is not Kind.RX_EVENT:          # last line of defence: never SWL or QSO
        raise ValueError("a repeater identification is an rx_event")
    return logbook.add_many([e], by=SOURCE, reason="repeater id from CW (#20)")
