# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Power ratings borg.rfmeter.rating v1 for RF meter modules (#191), stage A.

A rating document lists, per frequency range and operating mode, the highest power a
module is rated for: average power, optional PEP, the highest duty cycle over a period
and the ambient temperature range, with an optional linear derating above a knee.

allowed() is deny-by-default: an unknown frequency or mode, a malformed rating,
non-finite inputs, a temperature outside the range or not given, or a missing
duty cycle where the duty is limited all give ok False.
A rating with status "design" holds design targets, not measurements: allowed() can
say ok, but always with measured False and a reason saying so. A "measured" rating
needs an evidence string naming the bench measurement. This module checks form and
arithmetic, never physical truth; no result here is a physical acceptance.
"""
from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass

from .metrics import _finite

FORMAT = "borg.rfmeter.rating"
VERSION = "1"
MAX_BYTES = 256 * 1024
STATUSES = ("design", "measured")
MODES = ("CW", "SSB", "AM", "FM", "DATA")
_TOP = {"format", "version", "module", "status", "evidence", "note", "entries"}
_REQUIRED = {"format", "version", "module", "status", "entries"}
_ENTRY = {"f_min_hz", "f_max_hz", "modes", "max_w", "max_pep_w", "duty", "temp_c", "derating"}
_ENTRY_REQUIRED = {"f_min_hz", "f_max_hz", "modes", "max_w", "duty", "temp_c"}
_DUTY = {"max", "period_s"}
_TEMP = {"min", "max"}
_DERATING = {"knee_c", "w_per_c"}


@dataclass(frozen=True)
class Rating:
    entries: tuple = ()
    problems: tuple = ()
    source: str = ""
    module: str | None = None
    status: str | None = None
    evidence: str | None = None

    @property
    def ok(self) -> bool:
        return not self.problems and bool(self.entries)


def _fields(obj, name, allowed, required) -> list[str]:
    if not isinstance(obj, dict):
        return [f"{name}: not an object"]
    p = [f"{name}: unknown field {k!r}" for k in sorted(set(obj) - allowed, key=repr)]
    return p + [f"{name}: missing {k}" for k in sorted(required - set(obj))]


def _check_entry(e, n) -> list[str]:
    name = f"entry {n}"
    p = _fields(e, name, _ENTRY, _ENTRY_REQUIRED)
    if p:
        return p
    for k in ("f_min_hz", "f_max_hz", "max_w"):
        if not _finite(e[k]) or e[k] <= 0:
            p.append(f"{name}: {k} must be a positive number")
    if not p and e["f_min_hz"] >= e["f_max_hz"]:
        p.append(f"{name}: f_min_hz must be below f_max_hz")
    modes = e["modes"]
    if not isinstance(modes, list) or not modes:
        p.append(f"{name}: modes must be a non-empty list")
    else:
        bad = [m for m in modes if not isinstance(m, str) or m not in MODES]
        if bad:
            p.append(f"{name}: unknown mode(s) {bad!r}, allowed {', '.join(MODES)}")
        elif len(set(modes)) != len(modes):
            p.append(f"{name}: modes must be unique")
    if "max_pep_w" in e:
        pep = e["max_pep_w"]
        if not _finite(pep) or pep <= 0:
            p.append(f"{name}: max_pep_w must be a positive number")
        elif _finite(e["max_w"]) and pep < e["max_w"]:
            p.append(f"{name}: max_pep_w must not be below max_w")
    d = e["duty"]
    q = _fields(d, f"{name} duty", _DUTY, _DUTY)
    if not q:
        if not _finite(d["max"]) or not 0 < d["max"] <= 1:
            q.append(f"{name} duty: max must be a fraction 0 < max <= 1")
        if not _finite(d["period_s"]) or d["period_s"] <= 0:
            q.append(f"{name} duty: period_s must be a positive number")
    p += q
    t = e["temp_c"]
    q = _fields(t, f"{name} temp_c", _TEMP, _TEMP)
    if not q:
        if not (_finite(t["min"]) and _finite(t["max"])):
            q.append(f"{name} temp_c: min and max must be numbers")
        elif t["min"] >= t["max"]:
            q.append(f"{name} temp_c: min must be below max")
    p += q
    if "derating" in e:
        r = e["derating"]
        q = _fields(r, f"{name} derating", _DERATING, _DERATING)
        if not q:
            if not _finite(r["w_per_c"]) or r["w_per_c"] <= 0:
                q.append(f"{name} derating: w_per_c must be a positive number")
            if not _finite(r["knee_c"]):
                q.append(f"{name} derating: knee_c must be a number")
            elif not p and not t["min"] <= r["knee_c"] < t["max"]:
                q.append(f"{name} derating: knee_c must lie within temp_c, below max")
        p += q
    return p


def check(doc) -> list[str]:
    """Problems of a rating document; empty when it is well formed."""
    if not isinstance(doc, dict):
        return ["rating: not an object"]
    p = [f"rating: unknown field {k!r}" for k in sorted(set(doc) - _TOP, key=repr)]
    p += [f"rating: missing {k}" for k in sorted(_REQUIRED - set(doc))]
    if p:
        return p
    if doc["format"] != FORMAT:
        p.append(f"rating: format must be {FORMAT}")
    if doc["version"] != VERSION:
        p.append(f"rating: version must be the string {VERSION!r}")
    if not isinstance(doc["module"], str) or not doc["module"].strip():
        p.append("rating: module must be text")
    if doc["status"] not in STATUSES:
        p.append(f"rating: status must be one of {', '.join(STATUSES)}")
    if "evidence" in doc and (not isinstance(doc["evidence"], str) or not doc["evidence"].strip()):
        p.append("rating: evidence must be text")
    elif doc["status"] == "measured" and "evidence" not in doc:
        p.append("rating: status measured needs evidence (issue, PR, comment or link)")
    if "note" in doc and not isinstance(doc["note"], str):
        p.append("rating: note must be text")
    entries = doc["entries"]
    if not isinstance(entries, list) or not entries:
        return p + ["rating: entries must be a non-empty list"]
    q = []
    for i, e in enumerate(entries):
        q += _check_entry(e, i)
    if not q:
        for i, a in enumerate(entries):
            for j in range(i + 1, len(entries)):
                b = entries[j]
                if (a["f_min_hz"] <= b["f_max_hz"] and b["f_min_hz"] <= a["f_max_hz"]
                        and set(a["modes"]) & set(b["modes"])):
                    q.append(f"rating: entries {i} and {j} overlap in frequency and mode")
    return p + q


def parse(doc, source: str = "") -> Rating:
    """A Rating from a decoded document; no entries at all if anything is wrong."""
    problems = check(doc)
    if problems:
        return Rating(problems=tuple(problems), source=source)
    return Rating(entries=tuple(json.loads(json.dumps(e)) for e in doc["entries"]),
                  source=source, module=doc["module"], status=doc["status"],
                  evidence=doc.get("evidence"))


def load(path) -> Rating:
    """The rating file at path; a Rating without entries if it cannot be read cleanly."""
    if not path:
        return Rating(problems=("no rating file",))
    src = str(path)
    try:
        fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as e:
        return Rating(problems=(f"cannot open rating file: {type(e).__name__}",), source=src)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return Rating(problems=("rating file is not a regular file",), source=src)
        if st.st_size > MAX_BYTES:
            return Rating(problems=(f"rating file larger than {MAX_BYTES} bytes",), source=src)
        with os.fdopen(fd, "rb") as f:
            fd = None
            raw = f.read(MAX_BYTES + 1)
    except OSError as e:
        return Rating(problems=(f"cannot read rating file: {type(e).__name__}",), source=src)
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > MAX_BYTES:
        return Rating(problems=(f"rating file larger than {MAX_BYTES} bytes",), source=src)
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        return Rating(problems=(f"rating file is not valid JSON: {type(e).__name__}",), source=src)
    try:
        return parse(doc, source=src)
    except (OverflowError, RecursionError, TypeError, ValueError) as e:   # never raise out of load
        return Rating(problems=(f"rating file cannot be checked: {type(e).__name__}",), source=src)


def _no_constant(name):
    raise ValueError(f"{name} is not allowed")


def _deny(reasons, status=None, limit_w=None, pep_limit_w=None) -> dict:
    return {"ok": False, "reasons": reasons, "limit_w": limit_w, "pep_limit_w": pep_limit_w,
            "status": status, "measured": False}


def allowed(rating, *, freq_hz, mode, power_w, pep_w=None, duty=None, temp_c=None) -> dict:
    """Whether power_w (average) at freq_hz in mode lies within the rating; deny by default.

    rating is a Rating from parse()/load(), or a document dict that is parsed first.
    limit_w is the average-power limit after derating, once an entry and the temperature
    are known; it is None otherwise. pep_limit_w is the PEP limit after the same
    derating (max_pep_w, or max_w without one), known under the same condition. ok True never means the module is physically proven:
    with status "design" measured is False and a reason says so.
    """
    if isinstance(rating, dict):
        try:
            rating = parse(rating)
        except (OverflowError, RecursionError, TypeError, ValueError) as e:
            return _deny([f"rating cannot be checked: {type(e).__name__}"])
    if not isinstance(rating, Rating) or not rating.ok:
        why = list(rating.problems) if isinstance(rating, Rating) else []
        return _deny(["no valid rating"] + why)
    status = rating.status
    reasons = []
    if not _finite(freq_hz) or freq_hz <= 0:
        reasons.append("frequency must be a positive finite number")
    if not isinstance(mode, str) or mode not in MODES:
        reasons.append(f"unknown mode {mode!r}")
    if not _finite(power_w) or power_w < 0:
        reasons.append("power_w must be a finite number >= 0")
    if pep_w is not None:
        if not _finite(pep_w) or pep_w < 0:
            reasons.append("pep_w must be a finite number >= 0")
        elif _finite(power_w) and pep_w < power_w:
            reasons.append("pep_w must not be below power_w")
    if duty is not None and (not _finite(duty) or not 0 < duty <= 1):
        reasons.append("duty must be a fraction 0 < duty <= 1")
    if temp_c is not None and not _finite(temp_c):
        reasons.append("temp_c must be a finite number")
    if reasons:
        return _deny(reasons, status)
    hits = [e for e in rating.entries if e["f_min_hz"] <= freq_hz <= e["f_max_hz"]]
    if not hits:
        return _deny(["no rating entry covers this frequency"], status)
    hits = [e for e in hits if mode in e["modes"]]
    if not hits:
        return _deny([f"mode {mode} is not rated at this frequency"], status)
    e = hits[0]                                  # check() rules out overlaps
    t, d, r = e["temp_c"], e["duty"], e.get("derating")
    limit = float(e["max_w"])
    if temp_c is None:                           # deny by default: the range is part of the rating
        if r is not None:
            return _deny(["temperature required: the rating derates above "
                          f"{r['knee_c']} °C"], status)
        return _deny([f"temperature required: the rating holds only from {t['min']} "
                      f"to {t['max']} °C"], status)
    if not t["min"] <= temp_c <= t["max"]:
        return _deny([f"temperature {temp_c} °C outside the rated {t['min']} to {t['max']} °C"],
                     status)
    elif r is not None and temp_c > r["knee_c"]:
        limit = e["max_w"] - r["w_per_c"] * (temp_c - r["knee_c"])
        if limit <= 0:
            return _deny([f"derated to nothing at {temp_c} °C"], status, 0.0, 0.0)
        reasons.append(f"derated to {limit:.3g} W at {temp_c} °C")
    ok = True
    pep_limit = float(e.get("max_pep_w", e["max_w"])) * limit / e["max_w"]
    if power_w > limit:
        ok = False
        reasons.append(f"power {power_w} W above the limit {limit:.3g} W")
    if pep_w is not None:
        if pep_w > pep_limit:
            ok = False
            reasons.append(f"PEP {pep_w} W above the limit {pep_limit:.3g} W")
    if d["max"] < 1:
        if duty is None:
            ok = False
            reasons.append(f"duty cycle required: the rating allows at most {d['max']} "
                           f"over {d['period_s']} s")
        elif duty > d["max"]:
            ok = False
            reasons.append(f"duty {duty} above the rated {d['max']} over {d['period_s']} s")
    measured = status == "measured"
    if not measured:
        reasons.append("design rating, not measured: no physical validity")
    return {"ok": ok, "reasons": reasons, "limit_w": limit, "pep_limit_w": pep_limit,
            "status": status, "measured": measured and ok}
