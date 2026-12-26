# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Learning progress with strictly separated statistics and badges (#52).

Statistic kinds, never mixed:

  practice        drills (Morse copy, band plan, signal identification, question topics)
  simulation      simulated QSOs and exam simulations
  real_confirmed  references to logbook (#31) entry ids of kind `qso`; the
                  academy never creates one itself. `link_real_qso()` is the
                  only way in and checks the entry in the logbook.

Badges are an internal learning status. Their rules are in BADGES and
docs/ACADEMY.md. FIRST CONTACT is earned only from real_confirmed, and only
when the referenced entries are still confirmed QSOs in the given logbook;
simulation never counts. No badge counts transmissions: practice and
simulation records have no transmission fields (unknown detail fields are
rejected), and real contacts only count as logbook-confirmed QSOs.
LICENSE READY is an internal learning status, not an official statement of
exam readiness.

The progress holds no personal data: no names, ages, callsigns or contact
details, only skill, score, date and the detail fields listed in DETAILS.
"""
from __future__ import annotations

import datetime as _dt
import math
from dataclasses import dataclass

from borg.logbook.model import Kind
from borg.logbook.store import LogbookError
from borg.academy.questions import CATEGORIES, CLASSES

KINDS = ("practice", "simulation", "real_confirmed")
SKILLS = {
    "practice": ("morse", "phonetic", "band_plan", "signal_id", "exam_topic"),
    "simulation": ("qso_sim", "exam"),
}
# Allowed detail fields per skill. Anything else (e.g. "transmitted", "ptt") is rejected.
DETAILS = {
    "morse": {"wpm", "effective_wpm"},
    "phonetic": set(),
    "band_plan": set(),
    "signal_id": set(),
    "exam_topic": {"category"},
    "qso_sim": {"scenario"},
    "exam": {"catalog_id", "catalog_class"},
}
REQUIRED = {"morse": {"wpm"}, "exam_topic": {"category"}, "qso_sim": {"scenario"},
            "exam": {"catalog_id", "catalog_class"}}

LICENSE_READY_NOTE = "internal learning status, not an official statement of exam readiness"
BADGES = {
    "FIRST CONTACT": {"basis": "real_confirmed",
                      "rule": "at least 1 referenced logbook entry that is still a confirmed qso"},
    "WORLD EXPLORER": {"basis": "simulation",
                       "rule": "qso_sim with score >= 0.8 in at least 5 distinct scenarios"},
    "BAND MASTER": {"basis": "practice", "rule": "band_plan score >= 0.9 in at least 3 sessions"},
    "MORSE OPERATOR": {"basis": "practice",
                       "rule": "morse copy score >= 0.9 at an effective speed >= 12 WPM "
                               "in at least 3 sessions"},
    "SIGNAL HUNTER": {"basis": "practice", "rule": "signal_id score >= 0.8 in at least 10 sessions"},
    "ENGINEER": {"basis": "practice",
                 "rule": "exam_topic category technik score >= 0.8 in at least 3 sessions"},
    "LICENSE READY": {"basis": "simulation",
                      "rule": "the last 3 exam simulations for one class each scored >= 0.75",
                      "note": LICENSE_READY_NOTE},
}


class ProgressError(ValueError):
    """Invalid record, or a real contact that is not a confirmed logbook QSO."""


@dataclass(frozen=True)
class Activity:
    kind: str       # practice | simulation
    skill: str
    score: float    # 0..1
    on: _dt.date
    details: tuple  # sorted (key, value) pairs

    def get(self, key, default=None):
        return dict(self.details).get(key, default)


@dataclass(frozen=True)
class RealRef:
    """Reference to a confirmed QSO in the logbook (#31); the logbook stays the source."""
    entry_id: str


def _activity(kind: str, skill: str, score, on, details: dict) -> Activity:
    if skill not in SKILLS[kind]:
        raise ProgressError(f"unknown {kind} skill {skill!r}")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) \
            or not 0 <= score <= 1:
        raise ProgressError("score must be within 0..1")
    if not isinstance(on, _dt.date) or isinstance(on, _dt.datetime):
        raise ProgressError("on must be a date")
    extra = set(details) - DETAILS[skill]
    if extra:
        raise ProgressError(f"unknown detail fields for {skill}: {sorted(extra)}")
    missing = REQUIRED.get(skill, set()) - set(details)
    if missing:
        raise ProgressError(f"missing detail fields for {skill}: {sorted(missing)}")
    for k in ("wpm", "effective_wpm"):
        v = details.get(k)
        if k in details and (isinstance(v, bool) or not isinstance(v, (int, float))
                             or not math.isfinite(v) or not 0 < v <= 200):
            raise ProgressError(f"{k} must be in (0, 200]")
    if "category" in details and details["category"] not in CATEGORIES:
        raise ProgressError(f"category must be one of {CATEGORIES}")
    if "catalog_class" in details and details["catalog_class"] not in CLASSES:
        raise ProgressError(f"catalog_class must be one of {CLASSES}")
    for k in ("scenario", "catalog_id"):
        if k in details and not (isinstance(details[k], str) and details[k].strip()):
            raise ProgressError(f"{k} must be non-empty text")
    return Activity(kind, skill, float(score), on, tuple(sorted(details.items())))


class Progress:
    def __init__(self):
        self._practice: list[Activity] = []
        self._simulation: list[Activity] = []
        self._real: list[RealRef] = []

    practice = property(lambda self: tuple(self._practice))
    simulation = property(lambda self: tuple(self._simulation))
    real_confirmed = property(lambda self: tuple(self._real))

    def record_practice(self, skill: str, score, on, **details) -> Activity:
        a = _activity("practice", skill, score, on, details)
        self._practice.append(a)
        return a

    def record_simulation(self, skill: str, score, on, **details) -> Activity:
        a = _activity("simulation", skill, score, on, details)
        self._simulation.append(a)
        return a

    def link_real_qso(self, logbook, entry_id: str) -> RealRef:
        """Reference a confirmed QSO; the entry must exist in the logbook with kind `qso`."""
        if not isinstance(entry_id, str) or not entry_id:
            raise ProgressError("entry_id must be a logbook entry id")
        try:
            e = logbook.get(entry_id)
        except LogbookError as ex:
            raise ProgressError(f"no logbook entry {entry_id!r}: {ex}") from None
        if e.kind is not Kind.QSO or not e.operator_confirmed_by:
            raise ProgressError(f"logbook entry {entry_id!r} is {e.kind.value}, not a confirmed qso")
        ref = RealRef(entry_id)
        if ref not in self._real:
            self._real.append(ref)
        return ref

    def stats(self) -> dict:
        """Counts per kind; the three kinds are reported separately, never summed."""
        return {"practice": len(self._practice), "simulation": len(self._simulation),
                "real_confirmed": len(self._real)}


def _confirmed_now(logbook, ref: RealRef) -> bool:
    try:
        e = logbook.get(ref.entry_id)
    except LogbookError:
        return False
    return e.kind is Kind.QSO and bool(e.operator_confirmed_by)


def evaluate(progress: Progress, logbook=None) -> dict:
    """Badge status {name: {earned, basis, rule[, note][, classes]}}.

    Without a logbook, FIRST CONTACT is never earned (references cannot be checked)."""
    def n(items, pred):
        return sum(1 for a in items if pred(a))
    pr, sim = progress.practice, progress.simulation
    earned = {
        "FIRST CONTACT": logbook is not None and any(_confirmed_now(logbook, r)
                                                    for r in progress.real_confirmed),
        "WORLD EXPLORER": len({a.get("scenario") for a in sim
                               if a.skill == "qso_sim" and a.score >= 0.8}) >= 5,
        "BAND MASTER": n(pr, lambda a: a.skill == "band_plan" and a.score >= 0.9) >= 3,
        "MORSE OPERATOR": n(pr, lambda a: a.skill == "morse" and a.score >= 0.9 and
                            (a.get("effective_wpm") or a.get("wpm")) >= 12) >= 3,
        "SIGNAL HUNTER": n(pr, lambda a: a.skill == "signal_id" and a.score >= 0.8) >= 10,
        "ENGINEER": n(pr, lambda a: a.skill == "exam_topic" and a.get("category") == "technik"
                      and a.score >= 0.8) >= 3,
    }
    ready = []
    for cls in CLASSES:
        last = [a for a in sim if a.skill == "exam" and a.get("catalog_class") == cls][-3:]
        if len(last) == 3 and all(a.score >= 0.75 for a in last):
            ready.append(cls)
    earned["LICENSE READY"] = bool(ready)
    out = {}
    for name, rule in BADGES.items():
        out[name] = dict(rule, earned=earned[name])
    out["LICENSE READY"]["classes"] = ready
    return out
