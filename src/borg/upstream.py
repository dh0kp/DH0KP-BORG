# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Upstream registry (#46, ADR-0005): validation and reuse gates.

Statuses are ordered; every step up needs more evidence:

  discovered            listed only
  evaluated             licence verified against the upstream licence file,
                        GPL-3.0 compatibility decided, integration path chosen
  rejected              evaluated and not used (reason required)
  approved-for-simulation  additionally a pinned version and an evidence entry
                        of kind "simulation"; may be used in hardware-free PoCs
  integrated            additionally an evidence entry of kind "ci"
  bench-verified        additionally an evidence entry of kind "bench"

`may_integrate()` is the reuse gate: True only from approved-for-simulation up.

From evaluated up, the verified licence must be a flat SPDX expression
(ids joined by AND/OR, optional WITH exception, no parentheses). GNU
licence ids must say -only or -or-later; the deprecated bare forms
(GPL-2.0, GPL-3.0+ ...) leave open whether "or later" applies. The
decision "compatible" is refused when every OR alternative contains a
licence that cannot be combined with GPL-3.0-or-later (GPL-1.0-only,
GPL-2.0-only); such a licence can at most be "process-boundary-only".
Nothing here downloads or runs upstream code.
"""
from __future__ import annotations

import json
import pathlib
import re

STATUSES = ("discovered", "evaluated", "rejected", "approved-for-simulation", "integrated",
            "bench-verified")
INTEGRATION = ("unassessed", "package", "api-cli", "plugin-library", "local-service", "fork")
COMPAT = ("unassessed", "compatible", "incompatible", "process-boundary-only")
EVIDENCE_KINDS = ("licence", "simulation", "ci", "bench")
DEFAULT_REGISTRY = pathlib.Path(__file__).resolve().parents[2] / "contracts" / "upstream-registry.v1.json"
_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")
_ORDER = {s: i for i, s in enumerate(STATUSES)}
_SPDX_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*")
_GNU_ID = re.compile(r"(?:A|L)?GPL-[0-9.]+(?P<suffix>-only|-or-later)?", re.IGNORECASE)
# Cannot be combined with GPL-3.0-or-later code (FSF licence list: GPLv2-only and GPLv1 are
# incompatible with GPLv3). Deliberately short; everything else is a per-entry decision.
GPL3_INCOMPATIBLE = frozenset({"gpl-1.0-only", "gpl-2.0-only"})   # compared case-insensitively


def _rank(status: str) -> int:
    return -1 if status == "rejected" else _ORDER[status]


def _kinds(entry: dict) -> set:
    return {e.get("kind") for e in entry.get("evidence") or [] if isinstance(e, dict) and e.get("ref")}


def spdx_alternatives(expr) -> list[list[str]] | None:
    """Parse a flat SPDX expression into OR alternatives of AND-ed licence ids.

    AND binds tighter than OR (SPDX precedence). Exceptions (`WITH x`) are dropped from the
    result. Returns None when the expression is not flat SPDX or uses an ambiguous GNU id."""
    if not isinstance(expr, str) or expr != expr.strip() or not expr:
        return None
    alternatives = []
    for alt in expr.split(" OR "):
        terms = []
        for term in alt.split(" AND "):
            lic, _, exc = term.partition(" WITH ")
            if not _SPDX_ID.fullmatch(lic) or (exc and not _SPDX_ID.fullmatch(exc)) \
                    or lic.upper() in ("AND", "OR", "WITH", "NOASSERTION", "NONE"):
                return None
            gnu = _GNU_ID.fullmatch(lic.removesuffix("+"))
            if gnu and (lic.endswith("+") or not gnu.group("suffix")):
                return None
            terms.append(lic)
        alternatives.append(terms)
    return alternatives


def _licence_problems(st: str, lic: dict) -> list[str]:
    alts = spdx_alternatives(lic.get("spdx_detected"))
    if alts is None:
        return [f"{st} needs a flat SPDX expression with -only/-or-later for GNU licences"]
    if lic.get("gpl3_compatible") == "compatible" and \
            all(any(t.lower() in GPL3_INCOMPATIBLE for t in alt) for alt in alts):
        return [f"{st}: {lic['spdx_detected']} cannot be combined with GPL-3.0-or-later; "
                "decide process-boundary-only or incompatible"]
    return []


def validate_entry(e: dict) -> list[str]:
    p = []
    if not isinstance(e, dict):
        return ["not an object"]
    if not isinstance(e.get("id"), str) or not _ID.fullmatch(e["id"]):
        p.append("id must be lower-case [a-z0-9._-]")
    st = e.get("status")
    if st not in STATUSES:
        return p + [f"unknown status {st!r}"]
    if not isinstance(e.get("issues"), list) or not e["issues"] or \
            not all(isinstance(i, int) and i > 0 for i in e["issues"]):
        p.append("issues must list at least one issue number")
    url = e.get("canonical_url")
    if url is not None and not (isinstance(url, str) and url.startswith("https://")):
        p.append("canonical_url must be https or null")
    lic = e.get("license") if isinstance(e.get("license"), dict) else {}
    if lic.get("gpl3_compatible", "unassessed") not in COMPAT:
        p.append("license.gpl3_compatible invalid")
    if e.get("integration", "unassessed") not in INTEGRATION:
        p.append("integration invalid")
    ev = e.get("evidence")
    if not isinstance(ev, list) or any(not isinstance(x, dict) or x.get("kind") not in EVIDENCE_KINDS
                                       or not isinstance(x.get("ref"), str) or not x["ref"].strip()
                                       for x in ev):
        p.append("evidence must be a list of {kind, ref}")
    kinds = _kinds(e)
    if st == "rejected" and not (isinstance(e.get("notes"), str) and e["notes"].strip()):
        p.append("rejected needs a reason in notes")
    if st in ("evaluated", "approved-for-simulation", "integrated", "bench-verified"):
        if url is None:
            p.append(f"{st} needs canonical_url")
        if lic.get("verified") is not True or not lic.get("spdx_detected") \
                or lic.get("spdx_detected") == "NOASSERTION" or "licence" not in kinds:
            p.append(f"{st} needs a verified SPDX licence with licence evidence")
        else:
            p += _licence_problems(st, lic)
        if lic.get("gpl3_compatible", "unassessed") == "unassessed":
            p.append(f"{st} needs a GPL-3.0 compatibility decision")
        if e.get("integration", "unassessed") == "unassessed":
            p.append(f"{st} needs an integration path")
    if _rank(st) >= _ORDER["approved-for-simulation"]:
        if lic.get("gpl3_compatible") == "incompatible":
            p.append(f"{st} not allowed for an incompatible licence")
        if not (isinstance(e.get("pinned_version"), str) and e["pinned_version"].strip()):
            p.append(f"{st} needs pinned_version")
        if "simulation" not in kinds:
            p.append(f"{st} needs simulation evidence")
    if _rank(st) >= _ORDER["integrated"] and "ci" not in kinds:
        p.append(f"{st} needs ci evidence")
    if st == "bench-verified" and "bench" not in kinds:
        p.append("bench-verified needs bench evidence (simulation never counts)")
    if e.get("integration") == "fork" and _rank(st) >= _ORDER["evaluated"] and \
            not (isinstance(e.get("notes"), str) and "update plan" in e["notes"].lower()):
        p.append("fork needs a justification with an upstream update plan in notes")
    return p


def validate(registry: dict) -> list[str]:
    if not isinstance(registry, dict) or registry.get("contract") != "borg.upstream-registry" \
            or registry.get("version") != 1 or not isinstance(registry.get("entries"), list):
        return ["not a borg.upstream-registry v1 document"]
    problems, seen = [], set()
    for i, e in enumerate(registry["entries"]):
        eid = e.get("id") if isinstance(e, dict) else None
        if eid in seen:
            problems.append(f"entry {i} ({eid}): duplicate id")
        seen.add(eid)
        problems += [f"entry {i} ({eid}): {m}" for m in validate_entry(e)]
    return problems


def load(path=DEFAULT_REGISTRY) -> dict:
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def may_integrate(entry: dict) -> bool:
    """Reuse gate: only a valid entry at approved-for-simulation or above."""
    return isinstance(entry, dict) and entry.get("status") in STATUSES and \
        _rank(entry["status"]) >= _ORDER["approved-for-simulation"] and not validate_entry(entry)


def by_issue(registry: dict, issue: int) -> list[dict]:
    return [e for e in registry["entries"] if issue in e.get("issues", [])]
