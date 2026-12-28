# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Repeater identification, first step (#20): compare one RX decode event v1 (#180)
with the repeater ids expected from a profile.

Receive only, stdlib only, no side effects. The result is evidence, not a decision:

- observed:  the decoded text holds an expected id exactly, every character known.
- candidate: the text fits an expected id but is incomplete, e.g. "B0SE" for DB0SE
  when the first character came right after a squelch crash (uncertain_start), or
  the id with exactly one unknown character ("D*0SE").
  Also a first word whose first character lost its leading element(s) under the
  crash: IB0SE for DB0SE (D is -.., I is ..: a suffix of the Morse code).
- conflict:  the text holds a callsign-like token that fits none of the expected ids.
- unknown:   nothing callsign-like (speech, noise, too little).

`confirmed` is never set here: only the operator confirms (#31). The expected id is
never written into the observed text, and nothing is derived from the frequency.
Other callsign-like words of the same event, also with a / part (DL1ABC/P), are always
listed (`other_tokens`), so a candidate never hides a second station. Words with an
unknown character that fit no expected id (DL*ABC) are listed in `uncertain_words`;
they are not judged.

Limits: only the first word of the event is read with the uncertain start in mind.
A later group that begins after a crash (quality.uncertain_start) gets no such
allowance; its suffix counts as a conflict. CW reports such as 5NN are not
callsign-like.
"""
from __future__ import annotations

import json
import re

from borg.academy.morse import MorseError, encode
from borg.ear.events import validate

FORMAT = "borg.repeater-id-match"
VERSION = "1"
STATES = ("observed", "candidate", "conflict", "unknown")
# callsign-like: 3..8 letters and digits with at least one of each
_CALL = re.compile(r"^(?=.*\d)(?=.*[A-Z])[A-Z0-9]{3,8}$")
_REPORT = re.compile(r"^[1-5][1-9N][1-9N]$")      # RST such as 599 or 5NN: no callsign
MIN_SUFFIX = 3                       # "0SE" may still say something, "SE" does not


def expected_from_profile(path) -> list[str]:
    """Repeater ids of a repeaters.v1 file (contracts/station/repeaters.v1.json)."""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if doc.get("contract") != "borg.station.repeaters":
        raise ValueError("not a borg.station.repeaters file")
    return [r["id"] for r in doc["repeaters"]]


def _one_unknown(token: str, ident: str) -> bool:
    return (len(token) == len(ident) and token.count("*") == 1
            and all(a == b or a == "*" for a, b in zip(token, ident)))


def _lost_elements(read: str, ident_first: str) -> bool:
    """The Morse code of `read` is a proper suffix of that of `ident_first`: leading
    elements were lost (D -.. read as I ..)."""
    try:
        a, b = encode(read), encode(ident_first)
    except MorseError:
        return False
    return len(a) < len(b) and b.endswith(a)


def _callsign_like(tok: str) -> bool:
    """Callsign-like, also with a / part (DL1ABC/P, PA/DL1ABC): some part between the
    slashes is callsign-like."""
    if "*" in tok or _REPORT.match(tok):
        return False
    return any(_CALL.match(part) for part in tok.split("/"))


def _uncertain_words(tokens, ids) -> list[str]:
    """Words with an unknown character that fit no expected id: reported, not judged."""
    return [t for t in tokens if "*" in t and not any(_one_unknown(t, i) for i in ids)]


def match(event: dict, expected: list[str], expected_source: str) -> dict:
    """Compare a decode event with the expected ids. expected_source names where
    the ids come from (a profile file); it is reported, never used as evidence."""
    if not expected_source:
        raise ValueError("expected_source is required")
    problems = validate(event)
    if problems:
        raise ValueError("needs a valid RX decode event v1: " + "; ".join(problems))
    ids = [str(i).upper() for i in expected]
    chars = event["result"]["chars"]
    tokens = event["result"]["text"].split()
    first_uncertain = bool(chars) and chars[0]["uncertain_start"]
    state, matched, token_seen, basis = "unknown", None, None, None
    def others(used):
        return [t for t in tokens if t != used and _callsign_like(t) and t not in ids]

    for tok in tokens:
        for ident in ids:
            if tok == ident and "*" not in tok:
                return _result(event, ids, expected_source, "observed", ident, tok, "exact", others(tok))
    for k, tok in enumerate(tokens):
        for ident in ids:
            if (k == 0 and first_uncertain and len(tok) >= MIN_SUFFIX and len(tok) < len(ident)
                    and ident.endswith(tok) and state != "candidate"):
                state, matched, token_seen, basis = "candidate", ident, tok, "suffix_after_uncertain_start"
            elif (k == 0 and first_uncertain and len(tok) == len(ident) and len(tok) >= 2
                    and tok[1:] == ident[1:] and _lost_elements(tok[0], ident[0])
                    and state != "candidate"):
                state, matched, token_seen, basis = "candidate", ident, tok, "element_lost_after_uncertain_start"
            elif _one_unknown(tok, ident) and state != "candidate":
                state, matched, token_seen, basis = "candidate", ident, tok, "one_unknown_char"
    if state == "candidate":
        return _result(event, ids, expected_source, state, matched, token_seen, basis, others(token_seen))
    calls = [t for t in tokens if _callsign_like(t)]
    if calls:
        return _result(event, ids, expected_source, "conflict", None, calls[0], "other_callsign_like",
                       others(calls[0]))
    return _result(event, ids, expected_source, "unknown", None, None, None, [])


def _result(event, ids, source, state, matched, token, basis, other):
    tokens = event["result"]["text"].split()
    return {"format": FORMAT, "version": VERSION, "event_id": event["event_id"],
            "utc_start": event["utc_start"], "state": state, "expected": ids,
            "expected_source": source, "matched_id": matched, "observed_token": token,
            "basis": basis, "other_tokens": other,
            "uncertain_words": _uncertain_words(tokens, ids)}
