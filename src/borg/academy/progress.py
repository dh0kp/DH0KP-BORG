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
import json
import math
import os
import secrets
import stat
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


# Limits that the live API, save() and load() share, so a saved file always loads.
MAX_RECORDS = 10_000          # per list
MAX_FILE = 4 * 1024 * 1024    # bytes
MAX_TEXT = 200                # characters of scenario, catalog_id and entry ids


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


def _room(items: list, kind: str) -> None:
    if len(items) >= MAX_RECORDS:
        raise ProgressError(f"{kind} holds the maximum of {MAX_RECORDS} records")


def _text(v) -> bool:
    """A str that is valid Unicode text: JSON and Python accept a lone surrogate
    such as "\\ud800", but it cannot be encoded, stored or shown."""
    if not isinstance(v, str):
        return False
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _activity(kind: str, skill: str, score, on, details: dict) -> Activity:
    if skill not in SKILLS[kind]:
        raise ProgressError(f"unknown {kind} skill {skill!r}")
    # The range first: it is safe for any int, while isfinite() raises
    # OverflowError on an int beyond the float range (e.g. 10**400 from a file).
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 1 \
            or not math.isfinite(score):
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
                             or not 0 < v <= 200 or not math.isfinite(v)):
            raise ProgressError(f"{k} must be in (0, 200]")
    if "category" in details and details["category"] not in CATEGORIES:
        raise ProgressError(f"category must be one of {CATEGORIES}")
    if "catalog_class" in details and details["catalog_class"] not in CLASSES:
        raise ProgressError(f"catalog_class must be one of {CLASSES}")
    for k in ("scenario", "catalog_id"):
        if k in details and not (_text(details[k]) and details[k].strip()
                                 and len(details[k]) <= MAX_TEXT):
            raise ProgressError(f"{k} must be non-empty text of at most {MAX_TEXT} characters")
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
        _room(self._practice, "practice")
        self._practice.append(a)
        return a

    def record_simulation(self, skill: str, score, on, **details) -> Activity:
        a = _activity("simulation", skill, score, on, details)
        _room(self._simulation, "simulation")
        self._simulation.append(a)
        return a

    def link_real_qso(self, logbook, entry_id: str) -> RealRef:
        """Reference a confirmed QSO; the entry must exist in the logbook with kind `qso`."""
        if not _text(entry_id) or not entry_id or len(entry_id) > MAX_TEXT:
            raise ProgressError("entry_id must be a logbook entry id")
        try:
            e = logbook.get(entry_id)
        except LogbookError as ex:
            raise ProgressError(f"no logbook entry {entry_id!r}: {ex}") from None
        if e.kind is not Kind.QSO or not e.operator_confirmed_by:
            raise ProgressError(f"logbook entry {entry_id!r} is {e.kind.value}, not a confirmed qso")
        ref = RealRef(entry_id)
        if ref not in self._real:
            _room(self._real, "real_confirmed")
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


# -- persistence --------------------------------------------------------------
FORMAT = "borg.academy.progress"
VERSION = 1


def _record(a: Activity) -> dict:
    return {"skill": a.skill, "score": a.score, "on": a.on.isoformat(), "details": dict(a.details)}


def to_dict(progress: Progress) -> dict:
    """The three kinds as separate lists (A2); real contacts as logbook ids only (A3)."""
    return {"format": FORMAT, "version": VERSION,
            "practice": [_record(a) for a in progress.practice],
            "simulation": [_record(a) for a in progress.simulation],
            "real_confirmed": [r.entry_id for r in progress.real_confirmed]}


def from_dict(doc, logbook=None) -> tuple[Progress, list]:
    """Rebuild a Progress; every record is checked again like a new one.

    Real contacts come back only through `link_real_qso` against `logbook` (A3).
    Without a logbook, or for an entry that is no longer a confirmed qso, the id
    is left out and returned in the second value; it is never taken on trust."""
    if not (isinstance(doc, dict) and set(doc) == {"format", "version", "practice",
                                                    "simulation", "real_confirmed"}
            and doc["format"] == FORMAT and type(doc["version"]) is int):
        raise ProgressError(f"expected {FORMAT} with exactly the keys format, version, "
                            "practice, simulation, real_confirmed")
    if doc["version"] != VERSION:
        raise ProgressError(f"{FORMAT} version {doc['version']} is not supported")
    p = Progress()
    for kind, target in (("practice", p._practice), ("simulation", p._simulation)):
        items = doc[kind]
        if not isinstance(items, list) or len(items) > MAX_RECORDS:
            raise ProgressError(f"{kind} must be a list of at most {MAX_RECORDS} records")
        for i, r in enumerate(items):
            if not (isinstance(r, dict) and set(r) == {"skill", "score", "on", "details"}
                    and isinstance(r["skill"], str) and isinstance(r["on"], str)
                    and isinstance(r["details"], dict)):
                raise ProgressError(f"{kind}[{i}] needs exactly skill, score, on, details")
            try:
                on = _dt.date.fromisoformat(r["on"])
            except ValueError:
                raise ProgressError(f"{kind}[{i}]: on is not an ISO date") from None
            try:
                # The details go in as a dict, never as keywords: a detail named
                # "on" or "skill" must be refused by the check, not by Python.
                target.append(_activity(kind, r["skill"], r["score"], on, r["details"]))
            except ProgressError as e:
                raise ProgressError(f"{kind}[{i}]: {e}") from None
            except Exception as e:   # any other error in a stored record is a format error too
                raise ProgressError(f"{kind}[{i}]: invalid record ({type(e).__name__})") from None
    refs = doc["real_confirmed"]
    if not (isinstance(refs, list) and len(refs) <= MAX_RECORDS
            and all(_text(x) and x and len(x) <= MAX_TEXT for x in refs)):
        raise ProgressError("real_confirmed must be a list of logbook entry ids")
    skipped = []
    for eid in refs:
        if logbook is None:
            skipped.append(eid)
            continue
        try:
            p.link_real_qso(logbook, eid)
        except ProgressError:
            skipped.append(eid)
        except Exception as e:   # e.g. a logbook error that is not a LogbookError
            raise ProgressError(f"real_confirmed {eid!r}: cannot be checked ({type(e).__name__})") from None
    return p, skipped


def save(progress: Progress, path) -> None:
    """Write atomically with mode 0600: a temporary file in the same directory,
    then a rename. An existing file is replaced only by a complete new one.
    If the final directory fsync fails, the new file is already in place and
    the error is still raised: the save may not survive a power loss."""
    doc = to_dict(progress)
    data = json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True).encode()
    # Refuse before the old file is touched what load() would refuse afterwards.
    if len(data) > MAX_FILE:
        raise ProgressError(f"progress would be larger than {MAX_FILE} bytes; not saved")
    from_dict(json.loads(data))
    path = os.fspath(path)
    # A random suffix: a file left behind by a crash never blocks a later save.
    tmp = f"{path}.tmp-{secrets.token_hex(8)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _fsync_dir(os.path.dirname(os.path.abspath(path)))
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _fsync_dir(directory: str) -> None:
    """Make the rename durable (POSIX); a platform without directory fds skips it."""
    flags = getattr(os, "O_DIRECTORY", None)
    if flags is None:
        return
    fd = os.open(directory, os.O_RDONLY | flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load(path, logbook=None) -> tuple[Progress, list]:
    """Read a file written by `save`; see `from_dict` for real contacts."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):    # e.g. a FIFO would block
            raise ProgressError("progress file is not a regular file")
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE + 1)
    except OSError as e:
        raise ProgressError(f"cannot read progress file: {e.strerror or e}") from None
    if len(raw) > MAX_FILE:
        raise ProgressError(f"progress file larger than {MAX_FILE} bytes")

    def pairs(items):
        d = {}
        for k, v in items:
            if k in d:
                raise ValueError(f"duplicate key {k!r}")
            d[k] = v
        return d

    def no_constants(c):
        raise ValueError(f"non-finite number {c}")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=no_constants)
    except (ValueError, RecursionError) as e:
        raise ProgressError(f"progress file is not valid JSON: {e}") from None
    return from_dict(doc, logbook)
