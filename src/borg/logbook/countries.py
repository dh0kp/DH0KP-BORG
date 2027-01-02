# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Versioned country catalog for the mission count (#31).

`contracts/logbook-countries.v1.json` lists the 193 UN member states and the 2 UN
observer states (195, the denominator proposed in #31) by ISO 3166-1 alpha-2 code.
Edge cases (Kosovo, Taiwan, Western Sahara, Cook Islands, Niue) are listed under
`not_counted` with a reason, so it is clear what is left out and why.

The catalog is separate from DXCC: a DXCC entity is not a country of this catalog,
and nothing here maps one to the other. Which country a contact counts for is a
fact the operator records; a callsign prefix is a hint, not proof (#31).
"""
from __future__ import annotations

import functools
import json
import pathlib
import re

CONTRACT = "borg.logbook.countries"
VERSION = 1
STATUSES = ("un_member", "un_observer")
DEFAULT_PATH = pathlib.Path(__file__).resolve().parents[3] / "contracts" / "logbook-countries.v1.json"
_CODE = re.compile(r"^[A-Z]{2}$")


def check(doc: dict) -> list[str]:
    """Problems of a catalog document; an empty list means it is consistent."""
    p = []
    if not isinstance(doc, dict):
        return ["catalog must be a JSON object"]
    if doc.get("contract") != CONTRACT or doc.get("version") != VERSION:
        p.append(f"needs contract {CONTRACT} version {VERSION}")
    countries = doc.get("countries")
    if not isinstance(countries, list):
        return p + ["countries must be a list"]
    seen = set()
    for c in countries:
        code = c.get("code") if isinstance(c, dict) else None
        if not isinstance(code, str) or not _CODE.match(code):
            p.append(f"bad code {code!r}")
            continue
        if code in seen:
            p.append(f"duplicate code {code}")
        seen.add(code)
        if c.get("status") not in STATUSES:
            p.append(f"{code}: status must be one of {', '.join(STATUSES)}")
        if not isinstance(c.get("name"), str) or not c["name"].strip():
            p.append(f"{code}: name missing")
    if doc.get("denominator") != len(countries):
        p.append(f"denominator {doc.get('denominator')} != {len(countries)} countries")
    not_counted = doc.get("not_counted", [])
    if not isinstance(not_counted, list):
        return p + ["not_counted must be a list"]
    for e in not_counted:
        code = e.get("code") if isinstance(e, dict) else None
        if not isinstance(code, str) or not _CODE.match(code):
            p.append(f"not_counted: bad code {code!r}")
        elif code in seen:
            p.append(f"{code} is both counted and not counted")
        if not isinstance(e, dict) or not e.get("reason"):
            p.append(f"not_counted {code!r} needs a reason")
    return p


def load(path=DEFAULT_PATH) -> dict:
    """The catalog, checked. Raises ValueError if it is not consistent."""
    doc = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    problems = check(doc)
    if problems:
        raise ValueError("country catalog: " + "; ".join(problems))
    return doc


@functools.lru_cache(maxsize=1)
def known_codes() -> frozenset:
    """Codes of the shipped catalog that an entry may carry: counted or edge case."""
    cat = load()
    return frozenset([c["code"] for c in cat["countries"]]
                     + [e["code"] for e in cat.get("not_counted", [])])


def coverage(codes, catalog: dict) -> dict:
    """Coverage of the denominator by the given ISO codes (recorded by the operator).
    Codes that are edge cases or unknown are reported apart, never counted."""
    counted = {c["code"] for c in catalog["countries"]}
    edge = {e["code"] for e in catalog.get("not_counted", [])}
    got, edge_seen, unknown = set(), set(), set()
    for raw in codes:
        code = str(raw).strip().upper()
        if code in counted:
            got.add(code)
        elif code in edge:
            edge_seen.add(code)
        else:
            unknown.add(code)
    return {"catalog_version": catalog["version"], "denominator": catalog["denominator"],
            "counted": len(got), "countries": sorted(got),
            "not_counted_seen": sorted(edge_seen), "unknown_codes": sorted(unknown)}
