# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Repeater identification, first step (#20): compare one RX decode event v1 (#180)
with the repeater ids expected from a profile.

Receive only, stdlib only, no side effects. The result is evidence, not a decision:

- observed:  the decoded text holds an expected id exactly, every character known.
- candidate: the text fits an expected id but is incomplete, e.g. "B0SE" for DB0SE
  when the first character came right after a squelch crash (uncertain_start), or
  the id with exactly one unknown character ("D*0SE").
- conflict:  the text holds a callsign-like token that fits none of the expected ids.
- unknown:   nothing callsign-like (speech, noise, too little).

`confirmed` is never set here: only the operator confirms (#31). The expected id is
never written into the observed text, and nothing is derived from the frequency.
"""
from __future__ import annotations

import json
import re

FORMAT = "borg.repeater-id-match"
VERSION = "1"
STATES = ("observed", "candidate", "conflict", "unknown")
# amateur callsign shape: letters/digits with at least one digit and ending in a letter
_CALL = re.compile(r"^(?=.*\d)(?=.*[A-Z])[A-Z0-9]{3,8}$")
MIN_SUFFIX = 3                       # "0SE" may still say something, "SE" does not


def expected_from_profile(path) -> list[str]:
    """Repeater ids of a repeaters.v1 file (contracts/station/repeaters.v1.json)."""
    doc = json.loads(open(path, encoding="utf-8").read())
    if doc.get("contract") != "borg.station.repeaters":
        raise ValueError("not a borg.station.repeaters file")
    return [r["id"] for r in doc["repeaters"]]


def _one_unknown(token: str, ident: str) -> bool:
    return (len(token) == len(ident) and token.count("*") == 1
            and all(a == b or a == "*" for a, b in zip(token, ident)))


def match(event: dict, expected: list[str], expected_source: str) -> dict:
    """Compare a decode event with the expected ids. expected_source names where
    the ids come from (a profile file); it is reported, never used as evidence."""
    if not expected_source:
        raise ValueError("expected_source is required")
    if event.get("format") != "borg.rx-decode-event" or event.get("status") != "candidate":
        raise ValueError("needs an RX decode event v1 (status candidate)")
    ids = [str(i).upper() for i in expected]
    chars = event["result"]["chars"]
    tokens = event["result"]["text"].split()
    first_uncertain = bool(chars) and chars[0]["uncertain_start"]
    state, matched, token_seen, basis = "unknown", None, None, None
    for tok in tokens:
        for ident in ids:
            if tok == ident and "*" not in tok:
                return _result(event, ids, expected_source, "observed", ident, tok, "exact")
    for k, tok in enumerate(tokens):
        for ident in ids:
            if (k == 0 and first_uncertain and len(tok) >= MIN_SUFFIX and len(tok) < len(ident)
                    and ident.endswith(tok)):
                state, matched, token_seen, basis = "candidate", ident, tok, "suffix_after_uncertain_start"
            elif _one_unknown(tok, ident) and state != "candidate":
                state, matched, token_seen, basis = "candidate", ident, tok, "one_unknown_char"
    if state == "candidate":
        return _result(event, ids, expected_source, state, matched, token_seen, basis)
    calls = [t for t in tokens if "*" not in t and _CALL.match(t)]
    if calls:
        return _result(event, ids, expected_source, "conflict", None, calls[0], "other_callsign_like")
    return _result(event, ids, expected_source, "unknown", None, None, None)


def _result(event, ids, source, state, matched, token, basis):
    return {"format": FORMAT, "version": VERSION, "event_id": event["event_id"],
            "utc_start": event["utc_start"], "state": state, "expected": ids,
            "expected_source": source, "matched_id": matched, "observed_token": token,
            "basis": basis}
