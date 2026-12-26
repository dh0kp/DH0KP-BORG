# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign candidates from a transcript (#20) as logbook entries (#31).

`entries_from_transcript(transcript, heard_at, ...)` turns each candidate of
`borg.ear.candidates` into one entry, and stores nothing itself:
- an unambiguous callsign becomes an SWL entry (`source: asr`, its confidence);
- an ambiguous candidate, or one without a callsign, becomes an RX event
  without a callsign; its readings go only into `notes`, as operator text;
- never a QSO or a QSO candidate, never a transmit frequency, never an
  operator confirmation. A QSO is still made only by `Logbook.confirm_qso`.
Text only: no ASR, no audio. `record` adds the entries in one transaction.
"""
from __future__ import annotations

from borg.ear import candidates

from .model import Entry, Kind, Path, normalize_call

SOURCE = "asr"
MAX_NOTE = 200


def _note(c) -> str:
    words = f"transcript words {c.first_word}..{c.last_word}"
    if c.call is not None and not c.ambiguous:
        return words
    alts = ", ".join(c.alternatives) if c.alternatives else "none"
    text = f"callsign unknown (ambiguous); readings for the operator: {alts}; {words}"
    return text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1] + "…"


def entries_from_transcript(transcript, heard_at, *, rx_mhz=None, mode=None,
                            path=Path.UNKNOWN, owner_id=None) -> list[Entry]:
    """One unsaved, validated entry per callsign candidate, in spoken order."""
    out = []
    for c in candidates(transcript):
        call = None
        if c.call is not None and not c.ambiguous:
            try:
                call = normalize_call(c.call)
            except ValueError:
                call = None          # a shape the logbook refuses stays unknown
        e = Entry(kind=Kind.SWL if call else Kind.RX_EVENT, start_utc=heard_at,
                  call_raw=call, rx_mhz=rx_mhz, mode=mode, path=path, source=SOURCE,
                  confidence=c.confidence, notes=_note(c), owner_id=owner_id)
        out.append(e.validated())
    return out


def record(logbook, transcript, heard_at, **kw) -> list[str]:
    """Add the entries of `entries_from_transcript` in one transaction, written by
    `asr`; returns ids."""
    entries = entries_from_transcript(transcript, heard_at, **kw)
    if not entries:
        return []
    for e in entries:          # last line of defence: this path never writes a QSO
        if e.kind not in (Kind.SWL, Kind.RX_EVENT):
            raise ValueError(f"heard entries must be SWL or RX events, not {e.kind.value}")
    return logbook.add_many(entries, by=SOURCE, reason="callsign candidate from transcript (#20)")
