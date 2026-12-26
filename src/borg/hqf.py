# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware qualification reports (contract borg.hqf-report v1, #22).

A report says which tests a qualification firmware (HQF) or a simulation ran on a
board profile, with PASS / FAIL / SKIP / UNKNOWN per test. `validate(report)`
never raises and returns a list of problems; a report is valid if the list is
empty. The rules the operator set in #22:
- synthetic and real results are kept apart: the context `kind` is `simulation`,
  `ci` or `bench`, and only a complete `bench` report can be bench evidence;
- a bench report names hardware revision, setup and log, and every PASS or FAIL
  in it carries measurements (CONTRACTS.md rule E1);
- no MAC, MAC CRC, local device path, USB serial or raw dump: closed field sets,
  bounded strings and a scan for such patterns;
- device-specific calibration values sit apart from the generic part, and only in
  bench reports.
A valid report is never an acceptance by itself (AGENTS.md).
"""
from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

CONTRACT, VERSION = "borg.hqf-report", 1
RESULTS = {"PASS", "FAIL", "SKIP", "UNKNOWN"}
KINDS = {"simulation", "ci", "bench"}
TOP_KEYS = {"contract", "version", "board_profile", "module", "firmware", "context",
            "tests", "calibration"}
FIRMWARE_KEYS = {"version", "build_hash"}
CONTEXT_KEYS = {"kind", "date", "ref", "hardware_revision", "test_setup", "log_ref"}
TEST_KEYS = {"id", "result", "detail", "reason", "measurements"}
CALIBRATION_KEYS = {"adc_vref_mv"}
BENCH_CONTEXT = ("hardware_revision", "test_setup", "log_ref")
MAX_TEXT = 200
MAX_TESTS = 500
MAX_MEASUREMENTS = 32

TEST_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
MODULE_ID = re.compile(r"^BORG-[A-Z0-9-]+$")
SEMVER = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$")
BUILD_HASH = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
# Identifying or raw content that must never be in a report (#22).
FORBIDDEN = [
    # Only firmware.build_hash may hold a long hex run (it is not scanned); anywhere
    # else 33+ hex digits or 44+ base64 characters count as a raw dump, so a dump
    # cannot be split into hash-sized pieces either.
    (re.compile(r"[0-9A-Fa-f]{33,}|[A-Za-z0-9+/]{44,}={0,2}"
                r"|\b[0-9A-Fa-f]{2}([ :-][0-9A-Fa-f]{2}){7,}\b"), "a raw dump"),
    (re.compile(r"(?i)\b[0-9a-f]{2}([:-])[0-9a-f]{2}(\1[0-9a-f]{2}){4}\b"), "a MAC address"),
    (re.compile(r"(?i)\b[0-9a-f]{12}\b|\b[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}\b"
                r"|\b[0-9a-f]{2}( [0-9a-f]{2}){5}\b"), "a MAC address"),
    (re.compile(r"(?i)\bmac[_ ]?crc\b"), "a MAC CRC"),
    (re.compile(r"/dev/|\bCOM[0-9]+\b|\\\\\.\\"), "a local device path"),
    (re.compile(r"(?i)\busb-\S+-if[0-9]{2}|\busb-\S*_[0-9a-z]{4,}"
                r"|\bserial([ _-]?(number|no))?\s*[:=]"), "a USB serial number"),
]


def profile_ids(directory=None) -> set[str]:
    d = Path(directory) if directory else Path(__file__).resolve().parents[2] / "hardware" / "boards"
    ids = set()
    for f in sorted(d.glob("*.v1.json")):
        try:
            ids.add(json.loads(f.read_text(encoding="utf-8"))["id"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return ids


def _text(v) -> bool:
    return isinstance(v, str) and v.strip() != "" and len(v) <= MAX_TEXT


def _date(v) -> bool:
    if not (isinstance(v, str) and DATE.fullmatch(v)):
        return False
    try:
        datetime.date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _unknown(obj, allowed, where, out):
    for k in sorted(set(obj) - allowed, key=str):
        out.append(f"{where}: unknown field {k!r}")


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():              # keys are closed sets, checked elsewhere
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def validate(report, profiles=None) -> list[str]:
    """Problems of an HQF report; empty means valid. Never raises."""
    try:
        return _validate(report, profile_ids() if profiles is None else set(profiles))
    except Exception as e:  # noqa: BLE001 - a malformed document must not crash the gate
        return [f"report could not be checked: {type(e).__name__}"]


def _validate(r, profiles) -> list[str]:
    out: list[str] = []
    if not isinstance(r, dict):
        return ["report must be an object"]
    _unknown(r, TOP_KEYS, "report", out)
    if r.get("contract") != CONTRACT or type(r.get("version")) is not int \
            or r["version"] != VERSION:
        out.append(f"contract must be {CONTRACT} version {VERSION}")
    if not (isinstance(r.get("board_profile"), str) and r["board_profile"] in profiles):
        out.append(f"board_profile must be one of {sorted(profiles)}")
    if "module" in r and not (isinstance(r["module"], str) and MODULE_ID.fullmatch(r["module"])):
        out.append("module must be a registry id like BORG-01")

    fw = r.get("firmware")
    if not isinstance(fw, dict):
        out.append("firmware must be an object")
    else:
        _unknown(fw, FIRMWARE_KEYS, "firmware", out)
        if not (isinstance(fw.get("version"), str) and SEMVER.fullmatch(fw["version"])):
            out.append("firmware.version must be a semantic version")
        if not (isinstance(fw.get("build_hash"), str) and BUILD_HASH.fullmatch(fw["build_hash"])):
            out.append("firmware.build_hash must be 40 or 64 lowercase hex digits")

    ctx = r.get("context")
    kind = None
    if not isinstance(ctx, dict):
        out.append("context must be an object")
    else:
        _unknown(ctx, CONTEXT_KEYS, "context", out)
        kind = ctx.get("kind") if isinstance(ctx.get("kind"), str) else None
        if kind not in KINDS:
            out.append(f"context.kind must be one of {sorted(KINDS)}")
            kind = None
        if not _date(ctx.get("date")):
            out.append("context.date must be a valid YYYY-MM-DD date")
        if not _text(ctx.get("ref")):
            out.append("context.ref must be a short non-empty text")
        for k in BENCH_CONTEXT:
            if kind == "bench" and not _text(ctx.get(k)):
                out.append(f"context.{k} is required for a bench report")
            elif kind != "bench" and k in ctx:
                out.append(f"context.{k} belongs to bench reports only")

    tests = r.get("tests")
    if not isinstance(tests, list) or not tests or len(tests) > MAX_TESTS:
        out.append(f"tests must be a list of 1..{MAX_TESTS} entries")
        tests = []
    seen = set()
    for n, t in enumerate(tests):
        where = f"tests[{n}]"
        if not isinstance(t, dict):
            out.append(f"{where} must be an object")
            continue
        _unknown(t, TEST_KEYS, where, out)
        tid = t.get("id")
        if not (isinstance(tid, str) and TEST_ID.fullmatch(tid) and len(tid) <= 64):
            out.append(f"{where}.id must look like chip.detect")
        elif tid in seen:
            out.append(f"{where}.id {tid} appears twice")
        else:
            seen.add(tid)
        res = t.get("result")
        if not (isinstance(res, str) and res in RESULTS):
            out.append(f"{where}.result must be one of {sorted(RESULTS)}")
        if res in ("SKIP", "UNKNOWN") and not _text(t.get("reason")):
            out.append(f"{where}: a {res} needs a reason")
        for k in ("detail", "reason"):
            if k in t and not _text(t[k]):
                out.append(f"{where}.{k} must be a short non-empty text")
        ms = t.get("measurements")
        if ms is not None and not (isinstance(ms, list) and len(ms) <= MAX_MEASUREMENTS
                                   and all(_text(m) for m in ms)):
            out.append(f"{where}.measurements must be a list of at most "
                       f"{MAX_MEASUREMENTS} short texts")
        if kind == "bench" and res in ("PASS", "FAIL") and not (isinstance(ms, list) and ms):
            out.append(f"{where}: a bench {res} needs measurements")

    if "calibration" in r:
        cal = r["calibration"]
        if kind != "bench":
            out.append("calibration belongs to bench reports only")
        if not isinstance(cal, dict):
            out.append("calibration must be an object")
        else:
            _unknown(cal, CALIBRATION_KEYS, "calibration", out)
            v = cal.get("adc_vref_mv")
            if "adc_vref_mv" in cal and not (isinstance(v, int) and not isinstance(v, bool)
                                             and 1000 <= v <= 1200):
                out.append("calibration.adc_vref_mv must be an integer 1000..1200")

    scanned = dict(r)
    if isinstance(fw, dict):
        scanned["firmware"] = {k: v for k, v in fw.items() if k != "build_hash"}
    for s in _strings(scanned):
        for pattern, what in FORBIDDEN:
            if pattern.search(s):
                out.append(f"report contains {what}; remove it")
                break
    return out


def summary(report) -> dict:
    """Counts per result, and whether the report can serve as bench evidence.
    Only for valid reports; a valid report is never an acceptance by itself."""
    counts = {k: 0 for k in sorted(RESULTS)}
    for t in report["tests"]:
        counts[t["result"]] += 1
    bench = report["context"]["kind"] == "bench"
    return {"counts": counts, "all_pass": counts["PASS"] == len(report["tests"]),
            "bench_evidence": bench, "acceptance": False}
