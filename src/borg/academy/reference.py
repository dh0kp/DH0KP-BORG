# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reference (model) action sets `borg.academy.reference` v1 for training scenarios (#52).

Document, one file per scenario, ``<scenario id>.actions.json`` in
``contracts/academy-scenarios/reference/``:

  {"contract": "borg.academy.reference", "version": 1,
   "scenario": "<scenario id>",
   "scenario_sha256": "<sha256 of the scenario file bytes it was written for>",
   "actions": [<trainee action>, ...]}

The actions are the trainee actions of `borg.academy.scenario` (``tune``,
``mode``, ``ptt`` with ``target: "sim"``, ``say``, ``log``) and nothing else.
The scenario format v1 stays unchanged: a reference is not part of what a
trainee gets, and a separate file can be checked against the exact scenario
bytes it was written for.

Strict: the same JSON rules as the scenario loader (UTF-8, no duplicate keys, no
NaN/Infinity, at most ``scenario.MAX_FILE`` bytes), unknown fields are errors,
the file name must be ``<scenario>.actions.json``, every action is checked with
the scenario action check, and callsign-like tokens in ``say`` texts must be
synthetic (Q series or ``N0CALL``). Before anything else the document and
each action are searched with ``scenario.refusals()``; a reference that names TX/PTT on real
hardware is refused (`scenario.ScenarioRefused`).

`demo_actions()` gives the actions only when ``scenario_sha256`` equals the
sha256 of the scenario file; otherwise the reference is stale (`Stale`) and is
not run. A reference run is a simulation replayed in memory by
``scenario.run()``; it is never recorded and is not a trainee result.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass

from borg.academy import qso_sim, scenario

CONTRACT = "borg.academy.reference"
VERSION = 1
REFERENCE_DIR = scenario.SCENARIO_DIR / "reference"
SUFFIX = ".actions.json"
MAX_FILES = 100
KEYS = {"contract", "version", "scenario", "scenario_sha256", "actions"}
_SHA = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# A token that looks like an amateur callsign: up to 3 prefix characters with at
# least one letter in the whole token, one digit, 1..4 letters.
_CALL_LIKE = re.compile(r"(?=.*[A-Z])[A-Z0-9]{1,3}[0-9][A-Z]{1,4}")
_SYNTHETIC = re.compile(r"Q[0-9][A-Z]{1,4}|N0CALL")


class Stale(scenario.ScenarioError):
    """The reference was written for other scenario bytes; it is not run."""


@dataclass(frozen=True)
class Reference:
    scenario_id: str
    scenario_sha256: str
    actions: tuple


@dataclass(frozen=True)
class Invalid:
    """A reference file that could not be used; ``reason`` is short and has no path."""
    reason: str


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _non_synthetic(text: str) -> list[str]:
    out = []
    for tok in qso_sim._tokens(text):
        for part in tok.upper().split("/"):
            if _CALL_LIKE.fullmatch(part) and not _SYNTHETIC.fullmatch(part):
                out.append(part)
    return out


def validate(doc) -> list[str]:
    """Problems of a reference document (empty if valid). Does not check refusals."""
    if not isinstance(doc, dict):
        return ["$: must be an object"]
    p = [f"$: missing {k!r}" for k in sorted(KEYS - set(doc))]
    p += [f"$: unknown field {k!r}" for k in sorted(set(doc) - KEYS)]
    if p:
        return p
    if doc["contract"] != CONTRACT or doc["version"] != VERSION:
        return [f"$: contract must be {CONTRACT!r} version {VERSION}"]
    if not isinstance(doc["scenario"], str) or not _ID.fullmatch(doc["scenario"]):
        p.append("scenario must be a scenario id")
    if not isinstance(doc["scenario_sha256"], str) or not _SHA.fullmatch(doc["scenario_sha256"]):
        p.append("scenario_sha256 must be 64 lower-case hex digits")
    acts = doc["actions"]
    if not isinstance(acts, list) or not 1 <= len(acts) <= scenario.MAX_STEPS:
        return p + [f"actions must be a list of 1..{scenario.MAX_STEPS} actions"]
    for i, a in enumerate(acts):
        kind = a.get("action") if isinstance(a, dict) else None
        try:
            scenario._action(a, kind)  # structure of the existing action kinds only
        except scenario.ScenarioError as e:
            p.append(f"actions[{i}]: {e}")
            continue
        if kind == "say" and _non_synthetic(a["text"]):
            p.append(f"actions[{i}].text: callsigns must be synthetic (Q series or N0CALL)")
    return p


def check(doc) -> Reference:
    """Refusal check first, then validation."""
    r = scenario.refusals(doc)
    acts = doc.get("actions") if isinstance(doc, dict) else None
    for i, a in enumerate(acts if isinstance(acts, list) else []):
        r += [f"actions[{i}]: {x}" for x in scenario.refusals(a)]
    if r:
        raise scenario.ScenarioRefused("refused, names TX/PTT on real hardware: " + "; ".join(r))
    problems = validate(doc)
    if problems:
        raise scenario.ScenarioError("; ".join(problems))
    return Reference(doc["scenario"], doc["scenario_sha256"], tuple(doc["actions"]))


def load(path) -> Reference:
    """Strict JSON, check(), and the file name must be ``<scenario>.actions.json``."""
    ref = check(scenario.parse_strict(scenario.read_limited(path, "reference"), "reference"))
    if os.path.basename(os.fspath(path)) != ref.scenario_id + SUFFIX:
        raise scenario.ScenarioError(f"file name must be {ref.scenario_id + SUFFIX!r}")
    return ref


def load_dir(directory=REFERENCE_DIR) -> dict:
    """scenario id -> Reference, or Invalid for a file that does not load. The id
    of an invalid file is taken from its name. A missing directory gives {}; an
    unreadable one raises OSError or ScenarioError."""
    path = os.fspath(directory)
    if not os.path.isdir(path):
        return {}
    with os.scandir(path) as it:
        names = sorted(e.name for e in it if e.name.endswith(SUFFIX))
    if len(names) > MAX_FILES:
        raise scenario.ScenarioError(f"more than {MAX_FILES} reference files")
    out = {}
    for name in names:
        sid = name[:-len(SUFFIX)]
        f = os.path.join(path, name)
        try:
            if os.path.islink(f) or not os.path.isfile(f):
                raise scenario.ScenarioError("not a regular file")
            out[sid] = load(f)
        except scenario.ScenarioRefused:
            out[sid] = Invalid("the reference actions are refused (they name real hardware)")
        except scenario.ScenarioError:
            out[sid] = Invalid("the reference actions are invalid")
    return out


def demo_actions(ref: Reference, scenario_bytes: bytes) -> list:
    """The reference actions when the reference was written for exactly these
    scenario bytes; raises Stale otherwise."""
    got = sha256(scenario_bytes)
    if got != ref.scenario_sha256:
        raise Stale(f"reference written for scenario sha256 {ref.scenario_sha256[:12]}..., "
                    f"scenario file is {got[:12]}...")
    return list(ref.actions)
