# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Licence check over an npm lockfile (ADR-0020 migration step 5, #25). Standard library only.

Reads the ``license`` field that ``package-lock.json`` (lockfileVersion 3) records
for every package and reports:

- a package without a licence;
- a licence expression outside ALLOWED (permissive licences), unless a
  DECISIONS entry names that package and that exact expression.

The lockfile field is npm metadata, copied from each package's package.json. It is
a hint, not a verified licence (ADR-0005): it never moves a registry entry up.
Nothing is downloaded, installed or run.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

# Permissive licences: usable in a build tool without any decision per package.
ALLOWED = frozenset({
    "MIT", "ISC", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "0BSD", "BlueOak-1.0.0",
    "CC0-1.0", "Unlicense", "Python-2.0", "CC-BY-4.0",
})


@dataclass(frozen=True)
class Decision:
    packages: str      # fnmatch pattern on the package name (the node_modules path without the prefix)
    licence: str       # the exact expression the decision covers; a change needs a new decision
    reason: str


DECISIONS = (
    Decision("@img/sharp-libvips-*", "LGPL-3.0-or-later",
             "Optional platform binaries of libvips for sharp, the image library Astro can use. The "
             "site uses no image pipeline (no astro:assets, ADR-0020), nothing of them is linked into or "
             "copied to the output, and BORG does not redistribute them: build-time use only."),
    Decision("@img/sharp-wasm32", "Apache-2.0 AND LGPL-3.0-or-later AND MIT",
             "Optional WebAssembly build of sharp with libvips; same reasoning as the libvips binaries."),
    Decision("@img/sharp-win32-*", "Apache-2.0 AND LGPL-3.0-or-later",
             "Optional Windows builds of sharp with libvips; never installed on the Linux build, same "
             "reasoning as the libvips binaries."),
    Decision("lightningcss", "MPL-2.0",
             "CSS parser and minifier that Vite loads at build time. MPL-2.0 is file-level copyleft and "
             "applies to modified lightningcss files; BORG neither modifies nor redistributes them, and "
             "the published style.css is BORG's own file (public/style.css)."),
    Decision("lightningcss-*", "MPL-2.0",
             "Optional platform binaries of lightningcss; same reasoning as lightningcss."),
)

_ID = re.compile(r"[A-Za-z0-9.+-]+")


@dataclass(frozen=True)
class Finding:
    package: str
    version: str
    licence: str | None
    problem: str


def expression_allowed(expr: str) -> bool:
    """True if a flat SPDX expression is permissive: with OR, one alternative whose ids are all in
    ALLOWED; with AND only, every id in ALLOWED. Parentheses or WITH are never allowed here."""
    if not isinstance(expr, str) or "(" in expr or ")" in expr or " WITH " in expr:
        return False
    for alt in expr.split(" OR "):
        ids = alt.split(" AND ")
        if all(_ID.fullmatch(i) and i in ALLOWED for i in ids):
            return True
    return False


def decision_for(name: str, licence: str, decisions=DECISIONS):
    for d in decisions:
        if fnmatch.fnmatchcase(name, d.packages) and d.licence == licence:
            return d
    return None


def package_name(path: str) -> str:
    """'node_modules/a/node_modules/@s/b' -> '@s/b'."""
    return path.rsplit("node_modules/", 1)[-1]


def check(lock: dict, decisions=DECISIONS) -> list[Finding]:
    """Findings for a parsed package-lock.json; empty means every package passes."""
    if not isinstance(lock, dict) or lock.get("lockfileVersion") != 3 or not isinstance(lock.get("packages"), dict):
        return [Finding("<lockfile>", "", None, "not a lockfileVersion 3 package-lock.json")]
    out = []
    for path, p in sorted(lock["packages"].items()):
        if not path:
            continue                      # the project itself
        name, version = package_name(path), str(p.get("version", "")) if isinstance(p, dict) else ""
        lic = p.get("license") if isinstance(p, dict) else None
        if not isinstance(lic, str) or not lic.strip():
            out.append(Finding(name, version, None, "no licence in the lockfile"))
        elif not expression_allowed(lic) and decision_for(name, lic, decisions) is None:
            out.append(Finding(name, version, lic, "licence outside the allowlist and no decision for it"))
    return out


def unused_decisions(lock: dict, decisions=DECISIONS) -> list[Decision]:
    """Decisions that no package of the lockfile needs any more (to be removed)."""
    pkgs = [(package_name(k), v.get("license")) for k, v in lock.get("packages", {}).items() if k]
    return [d for d in decisions
            if not any(fnmatch.fnmatchcase(n, d.packages) and lic == d.licence for n, lic in pkgs)]
