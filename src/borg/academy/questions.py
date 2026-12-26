# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Question catalogue format `borg.question-catalog` v1, exam simulation, Leitner plan (#52).

Document:

  {"contract": "borg.question-catalog", "version": 1,
   "catalog": {"id", "title", "source", "version", "licence", "rights_checked",
               "class", "synthetic"},
   "questions": [{"id", "category", "question",
                  "options": [{"id", "text", "correct"}, ...],
                  "explanation"?}]}

- `licence` is an SPDX licence expression or "unknown". A catalogue with
  "unknown" cannot have `rights_checked: true`.
- `rights_checked` says that the right to use the content was checked.
  `load()` refuses a catalogue with `rights_checked: false`; the only exception
  is the explicit synthetic mode (`allow_unchecked_synthetic=True`) for a
  catalogue that is itself marked `synthetic: true`.
- `class` is the licence class the catalogue is for: N, E or A.
- Categories: technik, betrieb, vorschriften (Technik, Betrieb, Vorschriften).
- Every question has 2..8 options with distinct ids and exactly one correct.

Exam simulation: `simulate_exam()` draws n questions per category with a seed
and `grade()` scores them against a pass ratio given by the caller. Neither
the selection nor the threshold claims to match the official exam.

Leitner plan: boxes 1..5 with review intervals of 1, 2, 4, 8 and 16 days
(a BORG choice, documented in docs/ACADEMY.md). A correct answer moves a card
one box up (at most 5), a wrong answer back to box 1. A card is due when
`today >= next_due`. Dates are passed in; nothing reads the clock.
"""
from __future__ import annotations

import datetime as _dt
import json
import pathlib
import random
import re
from dataclasses import dataclass, field

CONTRACT = "borg.question-catalog"
VERSION = 1
CATEGORIES = ("technik", "betrieb", "vorschriften")
CLASSES = ("N", "E", "A")
CATALOG_DIR = pathlib.Path(__file__).resolve().parents[3] / "contracts" / "question-catalogs"
NOT_OFFICIAL = ("simulation with a caller-chosen pass ratio; not an official exam result and "
                "no statement of exam readiness")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SPDX_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+-]*$")
LEITNER_INTERVALS = {1: 1, 2: 2, 3: 4, 4: 8, 5: 16}


class CatalogError(ValueError):
    """Invalid, unchecked or unusable question catalogue."""


def _is_spdx(expr) -> bool:
    """Shape check for an SPDX licence expression (ids joined by AND/OR/WITH, parentheses)."""
    if not isinstance(expr, str) or not expr.strip():
        return False
    toks = expr.replace("(", " ( ").replace(")", " ) ").split()
    depth, want_id = 0, True
    for t in toks:
        if t == "(" and want_id:
            depth += 1
        elif t == ")" and not want_id and depth:
            depth -= 1
        elif t in ("AND", "OR", "WITH") and not want_id:
            want_id = True
        elif want_id and _SPDX_ID.match(t) and t not in ("AND", "OR", "WITH"):
            want_id = False
        else:
            return False
    return not want_id and depth == 0


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def validate(doc) -> list[str]:
    """All problems of a catalogue document; empty list if valid."""
    if not isinstance(doc, dict) or doc.get("contract") != CONTRACT or doc.get("version") != VERSION:
        return [f"not a {CONTRACT} v{VERSION} document"]
    p = []
    meta = doc.get("catalog")
    if not isinstance(meta, dict):
        return ["catalog metadata missing"]
    for k in ("id", "title", "source", "version"):
        if not _text(meta.get(k)):
            p.append(f"catalog.{k} required")
    lic = meta.get("licence")
    if lic != "unknown" and not _is_spdx(lic):
        p.append("catalog.licence must be an SPDX expression or 'unknown'")
    if not isinstance(meta.get("rights_checked"), bool):
        p.append("catalog.rights_checked must be true or false")
    elif meta["rights_checked"] and lic == "unknown":
        p.append("catalog.rights_checked cannot be true with licence 'unknown'")
    if meta.get("class") not in CLASSES:
        p.append(f"catalog.class must be one of {CLASSES}")
    if not isinstance(meta.get("synthetic"), bool):
        p.append("catalog.synthetic must be true or false")
    qs = doc.get("questions")
    if not isinstance(qs, list) or not qs:
        return p + ["questions must be a non-empty list"]
    seen = set()
    for i, q in enumerate(qs):
        where = f"question {i}"
        if not isinstance(q, dict):
            p.append(f"{where}: not an object")
            continue
        qid = q.get("id")
        if not isinstance(qid, str) or not _ID.match(qid):
            p.append(f"{where}: id invalid")
        elif qid in seen:
            p.append(f"{where} ({qid}): duplicate id")
        seen.add(qid)
        where = f"question {i} ({qid})"
        if q.get("category") not in CATEGORIES:
            p.append(f"{where}: category must be one of {CATEGORIES}")
        if not _text(q.get("question")):
            p.append(f"{where}: question text required")
        if "explanation" in q and not _text(q["explanation"]):
            p.append(f"{where}: explanation must be non-empty text if given")
        unknown = set(q) - {"id", "category", "question", "options", "explanation"}
        if unknown:
            p.append(f"{where}: unknown fields {sorted(unknown)}")
        opts = q.get("options")
        if not isinstance(opts, list) or not 2 <= len(opts) <= 8:
            p.append(f"{where}: needs 2..8 options")
            continue
        oids, correct = set(), 0
        for o in opts:
            if not isinstance(o, dict) or not isinstance(o.get("id"), str) or not _ID.match(o["id"]) \
                    or not _text(o.get("text")) or not isinstance(o.get("correct"), bool) \
                    or set(o) - {"id", "text", "correct"}:
                p.append(f"{where}: option must be {{id, text, correct: bool}}")
                continue
            if o["id"] in oids:
                p.append(f"{where}: duplicate option id {o['id']!r}")
            oids.add(o["id"])
            correct += o["correct"]
        if correct != 1:
            p.append(f"{where}: exactly one correct option required, found {correct}")
    return p


def load(path, allow_unchecked_synthetic: bool = False) -> dict:
    """Load and validate a catalogue; refuses unchecked rights (see module docstring)."""
    try:
        doc = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise CatalogError(f"cannot read catalogue: {e}") from None
    return check(doc, allow_unchecked_synthetic)


def check(doc, allow_unchecked_synthetic: bool = False) -> dict:
    problems = validate(doc)
    if problems:
        raise CatalogError("; ".join(problems))
    meta = doc["catalog"]
    if not meta["rights_checked"]:
        if not (allow_unchecked_synthetic is True and meta["synthetic"] is True):
            raise CatalogError("usage rights not checked (rights_checked=false); refused outside "
                               "the explicit synthetic mode")
    return doc


@dataclass(frozen=True)
class Exam:
    catalog_id: str
    catalog_version: str
    seed: object
    questions: tuple          # question dicts, options in catalogue order
    pass_ratio: float
    note: str = NOT_OFFICIAL


def simulate_exam(doc: dict, seed, per_category, pass_ratio: float,
                  allow_unchecked_synthetic: bool = False) -> Exam:
    """Draw questions per category, deterministic for a given seed.

    per_category: int (same n for all categories) or {category: n}."""
    check(doc, allow_unchecked_synthetic)
    if isinstance(seed, bool) or not isinstance(seed, (int, str)):
        raise CatalogError("seed must be an int or str")
    if isinstance(pass_ratio, bool) or not isinstance(pass_ratio, (int, float)) \
            or not 0 < pass_ratio <= 1:
        raise CatalogError("pass_ratio must be in (0, 1]")
    if isinstance(per_category, int) and not isinstance(per_category, bool):
        per_category = {c: per_category for c in CATEGORIES}
    if not isinstance(per_category, dict) or set(per_category) - set(CATEGORIES) or not any(
            per_category.values()):
        raise CatalogError("per_category must be an int or a {category: n} mapping")
    rng = random.Random(seed)
    picked = []
    for cat in CATEGORIES:
        n = per_category.get(cat, 0)
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise CatalogError(f"per_category[{cat!r}] must be an integer >= 0")
        pool = sorted((q for q in doc["questions"] if q["category"] == cat), key=lambda q: q["id"])
        if n > len(pool):
            raise CatalogError(f"category {cat!r} has {len(pool)} questions, {n} requested")
        picked += rng.sample(pool, n)
    return Exam(doc["catalog"]["id"], doc["catalog"]["version"], seed, tuple(picked),
                float(pass_ratio))


def grade(exam: Exam, answers: dict) -> dict:
    """Score answers {question id: option id}; unanswered counts as wrong."""
    if not isinstance(answers, dict):
        raise CatalogError("answers must be a mapping")
    ids = {q["id"] for q in exam.questions}
    if set(answers) - ids:
        raise CatalogError(f"answers for questions not in this exam: {sorted(set(answers) - ids)}")
    per, wrong = {}, []
    for q in exam.questions:
        right = next(o["id"] for o in q["options"] if o["correct"])
        ok = answers.get(q["id"]) == right
        c = per.setdefault(q["category"], [0, 0])
        c[0] += ok
        c[1] += 1
        if not ok:
            wrong.append(q["id"])
    total = sum(c[0] for c in per.values()), sum(c[1] for c in per.values())
    ratio = total[0] / total[1]
    return {"correct": total[0], "total": total[1], "ratio": ratio,
            "per_category": {k: {"correct": v[0], "total": v[1]} for k, v in per.items()},
            "wrong": wrong, "passed": ratio >= exam.pass_ratio, "pass_ratio": exam.pass_ratio,
            "official": False, "note": exam.note}


@dataclass
class Card:
    question_id: str
    box: int = 1
    next_due: _dt.date | None = None   # None: new card, due immediately


@dataclass
class LeitnerPlan:
    cards: dict = field(default_factory=dict)

    @classmethod
    def for_catalog(cls, doc: dict) -> "LeitnerPlan":
        return cls({q["id"]: Card(q["id"]) for q in doc["questions"]})

    def review(self, question_id: str, correct: bool, today: _dt.date) -> Card:
        if not isinstance(today, _dt.date) or isinstance(today, _dt.datetime):
            raise CatalogError("today must be a date")
        if not isinstance(correct, bool):
            raise CatalogError("correct must be a bool")
        card = self.cards.get(question_id)
        if card is None:
            raise CatalogError(f"no card {question_id!r}")
        card.box = min(card.box + 1, 5) if correct else 1
        card.next_due = today + _dt.timedelta(days=LEITNER_INTERVALS[card.box])
        return card

    def due(self, today: _dt.date) -> list[str]:
        """Question ids due today, lowest box first, then by id."""
        return [c.question_id for c in sorted(self.cards.values(), key=lambda c: (c.box, c.question_id))
                if c.next_due is None or today >= c.next_due]
