# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated QSO scenarios with an identification check (#52). Simulation only.

A scenario is a synthetic contact: the trainee's own callsign, the partner's
callsign, the emission (voice or cw), whether the trainee operates under
supervision, and the partner's scripted lines. `grade()` checks the trainee's
typed turns:

  opening_identification  the first turn carries the trainee's identifier
  partner_called          the first turn carries the partner's callsign
  report_given            some turn carries a signal report (voice `59`,
                          cw `599` or with cut numbers, e.g. `5NN`)
  closing_identification  the last turn carries the trainee's identifier
  no_wrong_identifier     no turn carries the own callsign in another form
                          (bare callsign, the other suffix, another case,
                          an extra part)

The identifier of a supervised trainee is the callsign plus
`borg.identity.session.suffix_for(emission)` (`/Trainee` for voice, `/T` for
CW); this module has no suffix rule of its own. As in
`TrainingSession.check_identity()`, the identifier must match exactly,
including case. Without supervision the identifier is the bare callsign.

Score: the share of passed checks, but 0 if any of the three identification
checks fails (IDENT_CHECKS). `passed` is true only if every check holds.

Callsigns must be synthetic: `Q` plus a digit plus 1..4 letters (the ITU Q
series is not issued as callsigns) or `N0CALL`. No real callsign, name or
location goes into a scenario (A8).

Nothing here transmits, keys PTT, opens an audio device or touches hardware
(A1). A result always carries `simulated: True`, `real_operation: False` and
`transmitted: False`; it is never a logbook entry and never counts as a real
contact (A3). `record()` stores the score as a `qso_sim` simulation record.
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass

from borg.identity.session import suffix_for

EMISSIONS = ("voice", "cw")
CHECKS = ("opening_identification", "partner_called", "report_given",
          "closing_identification", "no_wrong_identifier")
# Mandatory: if any of these fails, the score is 0, so a wrongly identified
# contact never counts towards WORLD EXPLORER (score >= 0.8).
IDENT_CHECKS = ("opening_identification", "closing_identification", "no_wrong_identifier")
SIM_NOTE = ("simulated QSO: nothing was transmitted, not a real contact, not a logbook entry "
            "and no TX permission")
MAX_TURNS = 50
MAX_TURN_LEN = 500
_SYNTHETIC_CALL = re.compile(r"Q[0-9][A-Z]{1,4}|N0CALL")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_REPORT = {"voice": re.compile(r"[1-5][1-9]"), "cw": re.compile(r"[1-5][1-9N][1-9N]")}
_PUNCT = ",.;:!?"


class SimulationError(ValueError):
    """Invalid scenario, transcript or result."""


def _text(v, limit=MAX_TURN_LEN) -> bool:
    return isinstance(v, str) and bool(v.strip()) and len(v) <= limit


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    emission: str
    own_call: str
    partner_call: str
    trainee: bool
    partner_turns: tuple = ()

    def __post_init__(self):
        if not isinstance(self.id, str) or not _ID.fullmatch(self.id):
            raise SimulationError("id must be lower-case letters, digits and '-'")
        if not _text(self.title, 200):
            raise SimulationError("title required")
        if self.emission not in EMISSIONS:
            raise SimulationError(f"emission must be one of {EMISSIONS}")
        for k in ("own_call", "partner_call"):
            v = getattr(self, k)
            if not isinstance(v, str) or not _SYNTHETIC_CALL.fullmatch(v):
                raise SimulationError(f"{k} must be a synthetic callsign (Q<digit><letters> "
                                      "or N0CALL)")
        if self.own_call == self.partner_call:
            raise SimulationError("own_call and partner_call must differ")
        if not isinstance(self.trainee, bool):
            raise SimulationError("trainee must be true or false")
        if not isinstance(self.partner_turns, tuple) or len(self.partner_turns) > MAX_TURNS \
                or not all(_text(t) for t in self.partner_turns):
            raise SimulationError(f"partner_turns must be a tuple of at most {MAX_TURNS} "
                                  "non-empty lines")

    @property
    def own_identifier(self) -> str:
        """What the trainee has to send, e.g. 'Q0TEST/Trainee' (voice, supervised)."""
        return self.own_call + suffix_for(self.emission) if self.trainee else self.own_call


SCENARIOS = {s.id: s for s in (
    Scenario("simplex-voice-trainee", "Simplex voice contact under supervision", "voice",
             "Q0TEST", "Q1TEST", True,
             ("Q0TEST/Trainee this is Q1TEST, you are 59, over",
              "Q0TEST/Trainee this is Q1TEST, thanks, seventy-three, out")),
    Scenario("cw-trainee", "Short CW contact under supervision", "cw", "Q0TEST", "Q1TEST", True,
             ("Q0TEST/T DE Q1TEST UR 5NN K", "Q0TEST/T DE Q1TEST TU 73 SK")),
    Scenario("simplex-voice", "Simplex voice contact, licensed", "voice", "Q2TEST", "N0CALL", False,
             ("Q2TEST this is N0CALL, you are 57, over",)),
)}


def _tokens(turn: str) -> list[str]:
    return [t.strip(_PUNCT) for t in turn.split() if t.strip(_PUNCT)]


def grade(scenario: Scenario, turns) -> dict:
    """Score the trainee's turns against the scenario; see the module docstring."""
    if not isinstance(scenario, Scenario):
        raise SimulationError("scenario must be a Scenario")
    if not isinstance(turns, (list, tuple)) or not 1 <= len(turns) <= MAX_TURNS \
            or not all(_text(t) for t in turns):
        raise SimulationError(f"turns must be a list of 1..{MAX_TURNS} non-empty strings of at "
                              f"most {MAX_TURN_LEN} characters")
    ident, own = scenario.own_identifier, scenario.own_call.upper()
    toks = [_tokens(t) for t in turns]
    first, last = toks[0], toks[-1]
    wrong = sorted({t for ts in toks for t in ts
                    if t != ident and own in t.upper().split("/")})
    report = _REPORT[scenario.emission]
    checks = {
        "opening_identification": ident in first,
        "partner_called": scenario.partner_call in first,
        "report_given": any(report.fullmatch(t) for ts in toks for t in ts),
        "closing_identification": ident in last,
        "no_wrong_identifier": not wrong,
    }
    faults = [f"{name}: failed" for name in CHECKS if not checks[name]]
    faults += [f"wrong identifier {t!r}, expected {ident!r}" for t in wrong]
    return {"scenario": scenario.id, "emission": scenario.emission, "identifier": ident,
            "checks": checks, "faults": faults, "passed": all(checks.values()),
            "score": sum(checks.values()) / len(CHECKS) if all(checks[k] for k in IDENT_CHECKS)
            else 0.0,
            "simulated": True, "real_operation": False, "transmitted": False, "note": SIM_NOTE}


def record(progress, result: dict, on: _dt.date):
    """Store a graded result as a `qso_sim` simulation record, never as a real contact."""
    if not (isinstance(result, dict) and result.get("simulated") is True
            and result.get("real_operation") is False and result.get("transmitted") is False
            and isinstance(result.get("scenario"), str) and _ID.fullmatch(result["scenario"])):
        raise SimulationError("not a simulated QSO result")
    return progress.record_simulation("qso_sim", result["score"], on, scenario=result["scenario"])
