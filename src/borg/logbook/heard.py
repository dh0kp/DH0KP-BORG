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

`entries_from_segments` / `plan_segments` / `record_segments` do the same for ASR
transcript segments (`borg.ear.asr`, ADR-0021): candidates are read per segment,
`heard_at` is the audio start plus the segment's `t0_s`, and the note names engine,
model and segment. The entries are the same unconfirmed `source: asr` entries: export
waits for `confirm-swl`. The transcript text itself is not stored.

With `own_calls` and/or `repeater_ids` (e.g. `borg.ear.ident.expected_from_profile`)
each note also names the candidate's role from `borg.ear.roles` (`role repeater`,
`own`, `station` or `unclear`). The role is a lookup in those lists, not an
observation: it changes neither the kind of entry nor its callsign, and it sets no
`repeater_id`. Without lists no role is written.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from borg.ear import asr, candidates, roles

from .model import Entry, Kind, Path, normalize_call, parse_utc
from .store import dedup_key

SOURCE = "asr"
MAX_NOTE = 200


def _cut(text: str) -> str:
    return text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1] + "…"


def _note(c, lists=None) -> str:
    words = f"transcript words {c.first_word}..{c.last_word}"
    role = "" if lists is None else f"role {roles.role(c, *lists)}; "
    if c.call is not None and not c.ambiguous:
        return role + words
    alts = ", ".join(c.alternatives) if c.alternatives else "none"
    # the role comes first: a long list of readings is cut at MAX_NOTE, the role is not
    return _cut(f"callsign unknown (ambiguous); {role}readings for the operator: {alts}; {words}")


def _lists(own_calls, repeater_ids):
    own, rep = tuple(own_calls or ()), tuple(repeater_ids or ())
    return (own, rep) if own or rep else None


def entries_from_transcript(transcript, heard_at, *, rx_mhz=None, mode=None,
                            path=Path.UNKNOWN, owner_id=None, own_calls=(),
                            repeater_ids=()) -> list[Entry]:
    """One unsaved, validated entry per callsign candidate, in spoken order."""
    lists = _lists(own_calls, repeater_ids)
    out = []
    for c in candidates(transcript):
        call = None
        if c.call is not None and not c.ambiguous:
            try:
                call = normalize_call(c.call)
            except ValueError:
                call = None          # a shape the logbook refuses stays unknown
        # the callsign is the machine's reading; frequency and mode come from the caller
        given = {k: {"source": "manual", "confidence": None}
                 for k, v in (("rx_mhz", rx_mhz), ("mode", mode)) if v is not None}
        e = Entry(kind=Kind.SWL if call else Kind.RX_EVENT, start_utc=heard_at,
                  call_raw=call, rx_mhz=rx_mhz, mode=mode, path=path, source=SOURCE,
                  confidence=c.confidence, notes=_note(c, lists), owner_id=owner_id,
                  field_sources=given)
        out.append(e.validated())
    return out


def entries_from_segments(segments, audio_start_utc, *, rx_mhz=None, mode=None,
                          path=Path.UNKNOWN, owner_id=None, own_calls=(),
                          repeater_ids=()) -> list[Entry]:
    """One unsaved entry per callsign candidate of each ASR segment (`borg.ear.asr`),
    in segment order. A callsign is never read across two segments. `audio_start_utc`
    is when the audio the segments were read from started; each entry's start is that
    plus the segment's `t0_s`. Raises ValueError on an invalid segment."""
    if not isinstance(segments, (list, tuple)) or len(segments) > asr.MAX_SEGMENTS:
        raise ValueError(f"segments must be a list of at most {asr.MAX_SEGMENTS}")
    start = parse_utc(audio_start_utc)
    out = []
    for n, seg in enumerate(segments):
        words = asr.pairs(seg)             # validates the segment
        heard_at = start + timedelta(seconds=seg["t0_s"])
        tag = (f"asr {seg['engine']['id']} {seg['engine']['version']}, model "
               f"{seg['model']['id']} sha256 {seg['model']['sha256'][:12]}, segment {n}: ")
        for e in entries_from_transcript(words, heard_at, rx_mhz=rx_mhz, mode=mode,
                                         path=path, owner_id=owner_id, own_calls=own_calls,
                                         repeater_ids=repeater_ids):
            out.append(replace(e, notes=_cut(tag + (e.notes or ""))))
    return out


NEW, DUPLICATE = "new", "duplicate"


def plan(logbook, transcript, heard_at, *, skip_duplicates: bool = True, **kw) -> list:
    """(entry, "new" | "duplicate") per candidate, in spoken order; writes nothing.
    The single duplicate rule for `record` and the CLI dry run (see `record`)."""
    return _plan(logbook, entries_from_transcript(transcript, heard_at, **kw), skip_duplicates)


def plan_segments(logbook, segments, audio_start_utc, *, skip_duplicates: bool = True,
                  **kw) -> list:
    """`plan` for ASR segments (`entries_from_segments`); writes nothing."""
    return _plan(logbook, entries_from_segments(segments, audio_start_utc, **kw),
                 skip_duplicates)


def _plan(logbook, entries, skip_duplicates) -> list:
    out, seen = [], set()
    for e in entries:
        status = NEW
        if skip_duplicates and e.kind is Kind.SWL:
            key = dedup_key(e)
            if key in seen or logbook.find_duplicate(e) is not None:
                status = DUPLICATE
            seen.add(key)
        out.append((e, status))
    return out


def record(logbook, transcript, heard_at, *, skip_duplicates: bool = True, **kw) -> list[str]:
    """Add the entries of `entries_from_transcript` in one transaction, written by
    `asr`; returns the ids of the new entries.

    With `skip_duplicates` an SWL entry is left out if the logbook, or an earlier
    candidate of the same transcript, already has the same call, band, mode and
    start minute (`dedup_key`, `Logbook.find_duplicate`). In the logbook that is an
    entry of any kind: an SWL, a QSO candidate or a QSO. RX events without a callsign are
    never merged: nothing shows that they were the same station."""
    return _record(logbook, plan(logbook, transcript, heard_at,
                                 skip_duplicates=skip_duplicates, **kw))


def record_segments(logbook, segments, audio_start_utc, *, skip_duplicates: bool = True,
                    **kw) -> list[str]:
    """`record` for ASR segments: adds the entries of `entries_from_segments` in one
    transaction, written by `asr`, with the same duplicate rule. The entries are
    unconfirmed SWL entries or RX events, never a QSO."""
    return _record(logbook, plan_segments(logbook, segments, audio_start_utc,
                                          skip_duplicates=skip_duplicates, **kw))


def _record(logbook, planned) -> list[str]:
    entries = [e for e, status in planned if status == NEW]
    if not entries:
        return []
    for e in entries:          # last line of defence: this path never writes a QSO
        if e.kind not in (Kind.SWL, Kind.RX_EVENT):
            raise ValueError(f"heard entries must be SWL or RX events, not {e.kind.value}")
    return logbook.add_many(entries, by=SOURCE, reason="callsign candidate from transcript (#20)")
