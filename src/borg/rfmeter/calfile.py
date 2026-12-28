# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Calibration file borg.rf-calibration v1 for the RF meter (#191), stage A.

A file holds one or more calibration records in the form metrics.check_calibration
accepts, one per frequency range. Fail-safe: a file that cannot be read cleanly, or any
record in it that is malformed, yields no calibration at all, and metrics.measure then
reports invalid. select() returns a record only when exactly one covers the frequency;
overlapping ranges are never resolved by guessing. Values in a file are only as good as
the measurement behind it: this module checks form, never physical truth.
"""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import date
from dataclasses import dataclass, field

from .metrics import check_calibration

FORMAT = "borg.rf-calibration"
VERSION = "1"
MAX_BYTES = 256 * 1024
_TOP = {"format", "version", "device", "created_on", "evidence", "note", "records"}
_REQUIRED = {"format", "version", "device", "created_on", "evidence", "records"}
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@dataclass(frozen=True)
class CalFile:
    records: tuple = ()
    problems: tuple = ()
    source: str = ""
    device: str | None = None
    evidence: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems and bool(self.records)


def check(doc) -> list[str]:
    """Problems of a calibration file document; empty when it is well formed."""
    if not isinstance(doc, dict):
        return ["calibration file: not an object"]
    p = [f"calibration file: unknown field {k!r}" for k in sorted(set(doc) - _TOP, key=repr)]
    p += [f"calibration file: missing {k}" for k in sorted(_REQUIRED - set(doc))]
    if p:
        return p
    if doc["format"] != FORMAT:
        p.append(f"calibration file: format must be {FORMAT}")
    if doc["version"] != VERSION:
        p.append(f"calibration file: version must be the string {VERSION!r}")
    for k in ("device", "evidence"):
        if not isinstance(doc[k], str) or not doc[k].strip():
            p.append(f"calibration file: {k} must be text")
    try:
        if not (isinstance(doc["created_on"], str) and _DATE.fullmatch(doc["created_on"])):
            raise ValueError
        date.fromisoformat(doc["created_on"])
    except ValueError:
        p.append("calibration file: created_on must be a real date YYYY-MM-DD")
    if "note" in doc and not isinstance(doc["note"], str):
        p.append("calibration file: note must be text")
    recs = doc["records"]
    if not isinstance(recs, list) or not recs:
        return p + ["calibration file: records must be a non-empty list"]
    ids = [r.get("id") for r in recs if isinstance(r, dict)]
    for i, r in enumerate(recs):
        p += [f"record {i}: {x}" for x in check_calibration(r)]
    if not p and len(set(ids)) != len(ids):
        p.append("calibration file: record ids must be unique")
    return p


def parse(doc, source: str = "") -> CalFile:
    """A CalFile from a decoded document; no records at all if anything is wrong."""
    problems = check(doc)
    if problems:
        return CalFile(problems=tuple(problems), source=source)
    return CalFile(records=tuple(dict(r) for r in doc["records"]), source=source,
                   device=doc["device"], evidence=doc["evidence"])


def load(path) -> CalFile:
    """The calibration file at path; a CalFile without records if it cannot be read cleanly."""
    if not path:
        return CalFile(problems=("no calibration file",))
    src = str(path)
    try:
        fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as e:
        return CalFile(problems=(f"cannot open calibration file: {type(e).__name__}",), source=src)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return CalFile(problems=("calibration file is not a regular file",), source=src)
        if st.st_size > MAX_BYTES:
            return CalFile(problems=(f"calibration file larger than {MAX_BYTES} bytes",), source=src)
        with os.fdopen(fd, "rb") as f:
            fd = None
            raw = f.read(MAX_BYTES + 1)
    except OSError as e:
        return CalFile(problems=(f"cannot read calibration file: {type(e).__name__}",), source=src)
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > MAX_BYTES:
        return CalFile(problems=(f"calibration file larger than {MAX_BYTES} bytes",), source=src)
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        return CalFile(problems=(f"calibration file is not valid JSON: {type(e).__name__}",), source=src)
    try:
        return parse(doc, source=src)
    except (OverflowError, RecursionError, TypeError, ValueError) as e:   # never raise out of load
        return CalFile(problems=(f"calibration file cannot be checked: {type(e).__name__}",), source=src)


def _no_constant(name):
    raise ValueError(f"{name} is not allowed")


def select(calfile: CalFile, freq_hz) -> tuple[dict | None, str | None]:
    """(record, None) when exactly one record covers freq_hz, else (None, reason)."""
    if not isinstance(calfile, CalFile) or not calfile.ok:
        return None, "no valid calibration file"
    if isinstance(freq_hz, bool) or not isinstance(freq_hz, (int, float)) or freq_hz != freq_hz:
        return None, "frequency must be a number"
    hits = [r for r in calfile.records if r["f_min_hz"] <= freq_hz <= r["f_max_hz"]]
    if not hits:
        return None, "no calibration record covers this frequency"
    if len(hits) > 1:
        return None, "overlapping calibration records: " + ", ".join(r["id"] for r in hits)
    return dict(hits[0]), None
