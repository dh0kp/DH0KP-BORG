# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Repeater identification over time (#20): repetition and support from a series of
match results of `borg.ear.ident.match` (format `borg.repeater-id-match` v1).

Receive only, stdlib only, no side effects. It reads results, it does not decode,
it writes nothing to the logbook, and it derives nothing from a frequency.

`summarize(matches)` returns per expected id:

- `observed` and `candidate`: how many distinct events had that state for the id,
  the candidates split by basis (`suffix_after_uncertain_start`, ...);
- `first_utc` and `last_utc` of those events (the event's `utc_start`, ISO 8601 UTC);
- `support`: a rank, not a probability. `repeated` (observed in at least two events),
  `single` (observed once), `partial` (only candidates, at least two), `weak` (one
  candidate), `none`. Nothing is calibrated, so no number is given.

It also lists `conflicts`: callsign-like tokens that fit no expected id, with how
often each was heard. A conflict does not cancel an observation: a station may name
another call on the channel. `unknown` events are only counted. The same event id
twice is counted once; an event id with two different results is refused.
`confirmed` is never set here: only the operator confirms (#31).
"""
from __future__ import annotations

from datetime import datetime, timezone

from .ident import FORMAT as MATCH_FORMAT, STATES

FORMAT = "borg.repeater-id-history"
VERSION = "1"
MAX_MATCHES = 100_000
_KEYS = ("state", "matched_id", "observed_token", "basis", "utc_start", "expected")


def _support(observed: int, candidate: int) -> str:
    if observed >= 2:
        return "repeated"
    if observed == 1:
        return "single"
    if candidate >= 2:
        return "partial"
    if candidate == 1:
        return "weak"
    return "none"


def _checked(m) -> dict:
    if not isinstance(m, dict) or m.get("format") != MATCH_FORMAT or m.get("version") != "1":
        raise ValueError(f"needs {MATCH_FORMAT} v1 results")
    if m.get("state") not in STATES:
        raise ValueError(f"unknown state {m.get('state')!r}")
    if not isinstance(m.get("event_id"), str) or not m["event_id"]:
        raise ValueError("a match needs an event_id")
    t = m.get("utc_start")
    try:
        at = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise ValueError("utc_start must be an ISO 8601 UTC time") from None
    if at.utcoffset() is None:
        raise ValueError("utc_start must be an ISO 8601 UTC time")
    exp = m.get("expected")
    if not isinstance(exp, list) or not all(isinstance(i, str) and i for i in exp):
        raise ValueError("expected must be a list of ids")
    if m["state"] == "conflict" and not (isinstance(m.get("observed_token"), str)
                                         and m["observed_token"]):
        raise ValueError("a conflict needs the observed_token")
    if m["state"] in ("observed", "candidate") and m.get("matched_id") not in exp:
        raise ValueError("an observed or candidate match needs a matched_id out of expected")
    return dict(m, _at=at.astimezone(timezone.utc))


def summarize(matches) -> dict:
    """Repetition and support per expected id over a series of match results."""
    matches = list(matches)
    if len(matches) > MAX_MATCHES:
        raise ValueError(f"at most {MAX_MATCHES} matches")
    by_event = {}
    for m in map(_checked, matches):
        key = {k: m.get(k) for k in _KEYS}
        prev = by_event.get(m["event_id"])
        if prev is not None:
            if prev[0] != key:
                raise ValueError(f"event {m['event_id']} has two different results")
            continue
        by_event[m["event_id"]] = (key, m)

    ids, conflicts, unknown, sources = {}, {}, 0, set()
    for _key, m in sorted(by_event.values(), key=lambda x: (x[1]["_at"], x[1]["event_id"])):
        sources.add(m.get("expected_source"))
        for i in m.get("expected", []):
            ids.setdefault(i, {"observed": 0, "candidate": 0, "candidate_basis": {},
                               "first_utc": None, "last_utc": None})
        st = m["state"]
        if st in ("observed", "candidate"):
            rec = ids[m["matched_id"]]
            rec[st] += 1
            if st == "candidate":
                rec["candidate_basis"][m["basis"]] = rec["candidate_basis"].get(m["basis"], 0) + 1
            if rec["first_utc"] is None:
                rec["first_utc"] = m["utc_start"]
            rec["last_utc"] = m["utc_start"]
        elif st == "conflict":
            tok = m.get("observed_token")
            c = conflicts.setdefault(tok, {"token": tok, "events": 0, "first_utc": m["utc_start"]})
            c["events"] += 1
            c["last_utc"] = m["utc_start"]
        else:
            unknown += 1
    for rec in ids.values():
        rec["support"] = _support(rec["observed"], rec["candidate"])
    return {"format": FORMAT, "version": VERSION, "events": len(by_event),
            "ids": dict(sorted(ids.items())),
            "conflicts": sorted(conflicts.values(), key=lambda c: (-c["events"], c["token"])),
            "unknown": unknown,
            "expected_sources": sorted(s for s in sources if s),
            "note": "support is a rank, not a probability; only the operator confirms (#31)"}
