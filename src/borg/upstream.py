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
Vendored code (third-party source kept in this repo) is checked by
`check_vendored()`: every vendored directory must be listed in exactly one
entry's `vendored_paths`, that entry must pass `may_integrate()`, and the
entry's licence must cover the directory's LICENSE/COPYING text, the
`license:` of its idf_component.yml and every SPDX-License-Identifier in it.
The check only reads file names and text; it never builds or runs them.
The optional `ci_package` {runner, package, version, source} records the exact
distribution package the hosted CI installs (runner a fixed `ubuntu-NN.NN`
image, never `-latest`); its version must equal `pinned_version`.
Nothing here downloads or runs upstream code.
"""
from __future__ import annotations

import json
import pathlib
import re
import subprocess

STATUSES = ("discovered", "evaluated", "rejected", "approved-for-simulation", "integrated",
            "bench-verified")
INTEGRATION = ("unassessed", "package", "api-cli", "plugin-library", "local-service", "fork")
COMPAT = ("unassessed", "compatible", "incompatible", "process-boundary-only")
EVIDENCE_KINDS = ("licence", "simulation", "ci", "bench")
DEFAULT_REGISTRY = pathlib.Path(__file__).resolve().parents[2] / "contracts" / "upstream-registry.v1.json"
_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")
_ORDER = {s: i for i, s in enumerate(STATUSES)}
_REL_PATH = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")
_RUNNER = re.compile(r"ubuntu-[0-9]{2}\.[0-9]{2}")
_DEB_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]+")
_DEB_VERSION = re.compile(r"(?:[0-9]+:)?[0-9][A-Za-z0-9.+~-]*")
CI_PACKAGE_KEYS = ("runner", "package", "version", "source")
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
    if "ci_package" in e:
        p += _ci_package_problems(e)
    vp = e.get("vendored_paths", [])
    if not isinstance(vp, list) or not all(isinstance(x, str) and _REL_PATH.fullmatch(x)
                                           and not set(x.split("/")) & {".", ".."} for x in vp) \
            or len(set(vp)) != len(vp):
        p.append("vendored_paths must be distinct repo-relative directory paths")
    if e.get("integration") == "fork" and _rank(st) >= _ORDER["evaluated"] and \
            not (isinstance(e.get("notes"), str) and "update plan" in e["notes"].lower()):
        p.append("fork needs a justification with an upstream update plan in notes")
    return p


def _ci_package_problems(e: dict) -> list[str]:
    c = e["ci_package"]
    if not isinstance(c, dict) or set(c) != set(CI_PACKAGE_KEYS) or \
            not all(isinstance(c[k], str) and c[k].strip() for k in CI_PACKAGE_KEYS):
        return ["ci_package must be {runner, package, version, source} strings"]
    p = []
    if not _RUNNER.fullmatch(c["runner"]):
        p.append("ci_package.runner must be a fixed ubuntu-NN.NN image")
    if not _DEB_PACKAGE.fullmatch(c["package"]):
        p.append("ci_package.package must be a Debian package name")
    if not _DEB_VERSION.fullmatch(c["version"]):
        p.append("ci_package.version must be an exact Debian version")
    if e.get("pinned_version") != c["version"]:
        p.append("ci_package.version must equal pinned_version")
    return p


def validate(registry: dict) -> list[str]:
    if not isinstance(registry, dict) or registry.get("contract") != "borg.upstream-registry" \
            or registry.get("version") != 1 or not isinstance(registry.get("entries"), list):
        return ["not a borg.upstream-registry v1 document"]
    problems, seen, claimed = [], set(), {}
    for i, e in enumerate(registry["entries"]):
        eid = e.get("id") if isinstance(e, dict) else None
        if eid in seen:
            problems.append(f"entry {i} ({eid}): duplicate id")
        seen.add(eid)
        vp = e.get("vendored_paths") if isinstance(e, dict) else None
        for path in vp if isinstance(vp, list) else []:
            if not isinstance(path, str):
                continue                                   # reported by validate_entry
            if path in claimed:
                problems.append(f"entry {i} ({eid}): vendored path {path} already claimed by {claimed[path]}")
            claimed.setdefault(path, eid)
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


# --- vendored code -------------------------------------------------------------------------
# A directory counts as vendored when it sits directly under a directory named "components"
# (ESP-IDF component layout), ships its own licence file or an ESP-IDF component manifest, or
# is a git submodule. The repository root and LICENSES/ hold BORG's own licence texts.
_LICENCE_FILE = re.compile(r"(?:LICEN[CS]E|COPYING)(?:[._-][A-Za-z0-9._-]*)?", re.IGNORECASE)
_NOTICE_FILE = re.compile(r"NOTICE(?:[._-][A-Za-z0-9._-]*)?", re.IGNORECASE)
_MANIFEST = ("idf_component.yml", "idf_component.yaml")
_OWN_LICENCE_DIRS = ("", "LICENSES")
_SPDX_HEADER = re.compile(r"SPDX-License-Identifier:\s*(.*?)\s*(?:\*/|-->|--)?\s*\Z")
_MANIFEST_LICENCE = re.compile(r"license:\s*(['\"]?)([^'\"#]*?)\1\s*(?:#.*)?\Z")
# Licence texts recognised by fixed phrases (whitespace-normalised, case-sensitive). Each maps to
# the SPDX ids the text is consistent with: a GNU text alone does not say -only or -or-later.
LICENCE_TEXTS = (
    (("Apache License Version 2.0, January 2004",
      "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION"), frozenset({"Apache-2.0"})),
    (("Permission is hereby granted, free of charge, to any person obtaining a copy",
      "THE SOFTWARE IS PROVIDED \"AS IS\""), frozenset({"MIT"})),
    (("Redistribution and use in source and binary forms", "Neither the name of"),
     frozenset({"BSD-3-Clause"})),
    (("GNU GENERAL PUBLIC LICENSE Version 2, June 1991",), frozenset({"GPL-2.0-only", "GPL-2.0-or-later"})),
    (("GNU GENERAL PUBLIC LICENSE Version 3, 29 June 2007",), frozenset({"GPL-3.0-only", "GPL-3.0-or-later"})),
    (("GNU LESSER GENERAL PUBLIC LICENSE Version 2.1, February 1999",),
     frozenset({"LGPL-2.1-only", "LGPL-2.1-or-later"})),
)


def tracked_files(root) -> list[str]:
    """git-tracked files below root (posix, relative). Raises when git fails: fail closed."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True,
                         check=True, timeout=60).stdout
    return [f for f in out.decode("utf-8", "surrogateescape").split("\0") if f]


def _submodules(root) -> set[str]:
    gm = pathlib.Path(root) / ".gitmodules"
    if not gm.is_file():
        return set()
    found = set()
    for line in gm.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.fullmatch(r"\s*path\s*=\s*(\S+)\s*", line)
        if m:
            found.add(m.group(1).rstrip("/"))
    return found


def vendored_dirs(files, submodules=()) -> list[str]:
    """Directories that hold vendored code, derived from file paths only."""
    found = set(submodules)
    for f in files:
        parts = f.split("/")
        for i, part in enumerate(parts[:-2]):
            if part == "components":
                found.add("/".join(parts[:i + 2]))
        name, parent = parts[-1], "/".join(parts[:-1])
        if (_LICENCE_FILE.fullmatch(name) or _NOTICE_FILE.fullmatch(name) or name in _MANIFEST) \
                and parent not in _OWN_LICENCE_DIRS and not parent.startswith("LICENSES/"):
            found.add(parent)
    return sorted(found)


def licence_text_ids(text: str) -> list[frozenset]:
    """Candidate SPDX id sets for each licence recognised in a licence file's text."""
    flat = " ".join(text.split())
    return [ids for phrases, ids in LICENCE_TEXTS if all(ph in flat for ph in phrases)]


def _expr_ids(expr) -> set[str] | None:
    alts = spdx_alternatives(expr)
    return None if alts is None else {t for alt in alts for t in alt}


def _vendored_licence_problems(root, d: str, files: list[str], entry: dict) -> list[str]:
    ids = _expr_ids(entry.get("license", {}).get("spdx_detected"))
    if ids is None:                                       # may_integrate() already refused it
        return []
    p, matched = [], False
    for f in files:
        name = f.rsplit("/", 1)[-1]
        path = pathlib.Path(root) / f
        is_top = f.rsplit("/", 1)[0] == d
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            p.append(f"{f}: cannot read ({type(exc).__name__})")
            continue
        if is_top and _LICENCE_FILE.fullmatch(name):
            found = licence_text_ids(text)
            if not found:
                p.append(f"{f}: licence text not recognised; extend LICENCE_TEXTS")
            for cand in found:
                if not cand & ids:
                    p.append(f"{f}: licence text is {'/'.join(sorted(cand))}, "
                             f"entry says {entry['license']['spdx_detected']}")
            matched = True
        elif is_top and name in _MANIFEST:
            for line in text.splitlines():
                m = _MANIFEST_LICENCE.fullmatch(line)
                if m:
                    got = _expr_ids(m.group(2))
                    if got is None or not got <= ids:
                        p.append(f"{f}: manifest licence {m.group(2)!r} not covered by "
                                 f"{entry['license']['spdx_detected']}")
                    matched = True
        for line in text.splitlines():
            m = _SPDX_HEADER.search(line) if "SPDX-License-Identifier:" in line else None
            if m:
                got = _expr_ids(m.group(1))
                if got is None or not got <= ids:
                    p.append(f"{f}: SPDX-License-Identifier {m.group(1)!r} not covered by "
                             f"{entry['license']['spdx_detected']}")
    if not matched:
        p.append(f"{d}: no LICENSE/COPYING file or manifest licence to check the entry against")
    return p


def check_vendored(registry: dict, root, files=None) -> list[str]:
    """Problems with vendored code; [] means every vendored directory is covered.

    `files` defaults to the git-tracked files below root. Only names and text are read."""
    root = pathlib.Path(root)
    files = tracked_files(root) if files is None else list(files)
    dirs = vendored_dirs(files, _submodules(root))
    owners = {}
    for e in registry.get("entries", []):
        vp = e.get("vendored_paths") if isinstance(e, dict) else None
        for path in vp if isinstance(vp, list) else []:
            if isinstance(path, str):
                owners.setdefault(path, []).append(e)
    problems = []
    for d in dirs:
        claim = owners.get(d, [])
        if len(claim) != 1:
            problems.append(f"{d}: vendored, but {'no' if not claim else len(claim)} registry "
                            "entries list it in vendored_paths")
            continue
        e = claim[0]
        if not may_integrate(e):
            problems.append(f"{d}: entry {e.get('id')} ({e.get('status')}) does not pass may_integrate()")
            continue
        nested = [x for x in dirs if x.startswith(d + "/")]      # checked against their own entry
        inside = [f for f in files if f.startswith(d + "/")
                  and not any(f.startswith(x + "/") for x in nested)]
        problems += [f"{d}: {m}" for m in _vendored_licence_problems(root, d, inside, e)]
    for path, claim in sorted(owners.items()):
        if path not in dirs:
            problems.append(f"{path}: listed in vendored_paths of {claim[0].get('id')}, "
                            "but no vendored directory there")
    return problems
