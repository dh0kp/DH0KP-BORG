# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign -> DXCC entity hint from a local CTY.DAT file (#31).

Source: the AD1C "Country Files" (https://www.country-files.com/, CTY.DAT
format). The file is NOT part of this repository; the operator or host keeps a
current copy locally and passes its path. Tests use a small synthetic file.

The result is a hint, never proof of where a station really is (#31): a prefix
says which administration issued the callsign, not where the operator stands.
Without a file, or when nothing matches, the entity stays unknown (None).

Format (one record per entity):
    Name: CQ: ITU: Continent: Lat: Lon: UTC offset: Primary prefix:
        alias,alias,=EXACTCALL,...;
Alias overrides in (cq) [itu] <lat/lon> {cont} ~tz~ are accepted and ignored
except the CQ/ITU zone. A primary prefix starting with '*' is not a DXCC entity
(e.g. WAE-only); such records are reported with dxcc=False.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
from dataclasses import dataclass

MAX_BYTES = 2_000_000
_OVERRIDE = re.compile(r"\((\d+)\)|\[(\d+)\]|<[^>]*>|\{[^}]*\}|~[^~]*~")
_SUFFIXES = {"P", "M", "QRP", "A", "B", "LH"}
_NO_ENTITY = {"MM", "AM"}    # maritime / aeronautical mobile: no DXCC entity
_VERSION = re.compile(r"^VER(\d{8})$")


class CtyError(ValueError):
    pass


@dataclass(frozen=True)
class Entity:
    name: str
    prefix: str          # primary prefix, without '*'
    continent: str
    cq_zone: int
    itu_zone: int
    dxcc: bool           # False for '*' records (not a DXCC entity)


@dataclass(frozen=True)
class Hint:
    entity: Entity
    matched: str         # the alias that matched
    exact: bool          # matched an =CALL entry
    cq_zone: int
    itu_zone: int
    source: str          # CTY.DAT version (=VERyyyymmdd) and sha256 of the file
    basis: str = "callsign prefix (CTY.DAT); a hint, not proof of location"


class CtyTable:
    def __init__(self, prefixes: dict, exact: dict, version: str | None = None,
                 sha256: str | None = None):
        self._prefixes, self._exact = prefixes, exact
        self._maxlen = max((len(p) for p in prefixes), default=0)
        self.version, self.sha256 = version, sha256

    @property
    def source(self) -> str:
        return (f"CTY.DAT version {self.version or 'unknown'}"
                + (f", sha256 {self.sha256}" if self.sha256 else ""))

    def _hint(self, v, matched, exact):
        e, cq, itu = v
        return Hint(e, matched, exact, cq, itu, self.source)

    def __len__(self):
        return len({id(v[0]) for v in self._prefixes.values()} | {id(v[0]) for v in self._exact.values()})

    @classmethod
    def parse(cls, text: str, sha256: str | None = None) -> "CtyTable":
        prefixes, exact, version = {}, {}, None
        for n, rec in enumerate(text.split(";")):
            rec = rec.strip()
            if not rec:
                continue
            head = rec.split(":")
            if len(head) < 9:
                raise CtyError(f"record {n + 1}: expected 8 header fields")
            name, cq, itu, cont, _lat, _lon, _tz, primary = (x.strip() for x in head[:8])
            if any(not ch.isprintable() for ch in name + cont + primary):
                raise CtyError(f"record {n + 1}: control character in name, continent or prefix")
            aliases = ":".join(head[8:])
            try:
                cq_i, itu_i = int(cq), int(itu)
            except ValueError:
                raise CtyError(f"record {n + 1}: CQ/ITU zone not a number") from None
            dxcc = not primary.startswith("*")
            ent = Entity(name, primary.lstrip("*").upper(), cont, cq_i, itu_i, dxcc)
            for raw in aliases.replace("\n", " ").split(","):
                a = raw.strip()
                if not a:
                    continue
                cqo = itu_o = None
                for m in _OVERRIDE.finditer(a):
                    if m.group(1):
                        cqo = int(m.group(1))
                    if m.group(2):
                        itu_o = int(m.group(2))
                core = _OVERRIDE.sub("", a).strip().upper()
                value = (ent, cqo or cq_i, itu_o or itu_i)
                if core.startswith("="):
                    m = _VERSION.match(core[1:])
                    if m:
                        version = m.group(1)
                    exact.setdefault(core[1:], value)
                elif core:
                    prefixes.setdefault(core, value)
        if not prefixes and not exact:
            raise CtyError("no entities found")
        return cls(prefixes, exact, version, sha256)

    @classmethod
    def load(cls, path) -> "CtyTable":
        p = pathlib.Path(path)
        if not p.is_file():
            raise CtyError(f"{p}: not a regular file")
        with p.open("rb") as f:
            data = f.read(MAX_BYTES + 1)      # bounded even if the file grows
        if len(data) > MAX_BYTES:
            raise CtyError(f"{p}: larger than {MAX_BYTES} bytes")
        return cls.parse(data.decode("latin-1"), hashlib.sha256(data).hexdigest())

    def lookup(self, call: str) -> Hint | None:
        """Hint for a callsign, or None. Exact entries win, then the longest prefix.
        Portable forms: a trailing /P, /M, /QRP... is ignored; a prefix part
        (DL/G4ABC, G4ABC/DL) decides when it is the shorter part. /MM and /AM
        (maritime/aeronautical mobile) belong to no DXCC entity: None. Two parts of
        equal length are ambiguous: None."""
        if not isinstance(call, str) or not call.strip():
            return None
        c = call.strip().upper()
        if c in self._exact:
            return self._hint(self._exact[c], c, True)
        parts = [x for x in c.split("/") if x]
        if not parts or any(x in _NO_ENTITY for x in parts[1:]):
            return None
        parts = [x for x in parts if x not in _SUFFIXES and not x.isdigit()] or parts
        if len(parts) > 2:
            return None
        if len(parts) == 2:
            if len(parts[0]) == len(parts[1]):
                return None
            base = min(parts, key=len)
        else:
            base = parts[0]
        if base in self._exact:
            return self._hint(self._exact[base], base, True)
        for n in range(min(len(base), self._maxlen), 0, -1):
            v = self._prefixes.get(base[:n])
            if v:
                return self._hint(v, base[:n], False)
        return None
