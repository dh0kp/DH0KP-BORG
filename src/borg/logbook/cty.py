# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign -> DXCC entity hint from a local CTY.DAT or CTY.CSV file (#31).

Source: the AD1C "Country Files" (https://www.country-files.com/, CTY.DAT
format). The operator or host may keep a current copy locally and pass its path.
One CTY.CSV is bundled in data/cty/ (MIT, see data/cty/LICENSE.CTY and
data/cty/SOURCE.md; operator decision 2027-01-02, #31): pass the word
"bundled" instead of a path. Its sha256 is pinned, a changed file is refused.

The result is a hint, never proof of where a station really is (#31): a prefix
says which administration issued the callsign, not where the operator stands.
Without a file, or when nothing matches, the entity stays unknown (None).

Format (one record per entity):
    Name: CQ: ITU: Continent: Lat: Lon: UTC offset: Primary prefix:
        alias,alias,=EXACTCALL,...;
Alias overrides in (cq) [itu] <lat/lon> {cont} ~tz~ are accepted and ignored
except the CQ/ITU zone. A primary prefix starting with '*' is not a DXCC entity
(e.g. WAE-only); such records are reported with dxcc=False.

CTY.CSV (the same data with the DXCC entity number; operator decision
2027-01-02, #31), one record per line, read strictly because its format page
could not be read from here:
    primary,name,dxcc,continent,cq,itu,lat,lon,utc offset,alias alias =CALL ...;
The DXCC number must be a whole number from 1 to 999, the continent one of
AF AN AS EU NA OC SA, the zones whole numbers from 1 to 40 (CQ) and 1 to 90
(ITU). Any line that does not fit refuses the whole file: no guessed numbers.
A '*' record keeps dxcc=False and gets no number. The primary prefix is
upper-case letters and digits, optionally followed by '/' and a short part that
may be lower-case: the real file names sub-entities so, e.g. 3D2/c (Conway Reef)
or FO/m (Marquesas).
"""
from __future__ import annotations

import hashlib
import pathlib
import re
from dataclasses import dataclass

MAX_BYTES = 2_000_000
BUNDLED = "bundled"
BUNDLED_PATH = pathlib.Path(__file__).resolve().parents[3] / "data" / "cty" / "cty.csv"
BUNDLED_SHA256 = "5a5f13a673a2d42ffcd1d9eb298e6aa773463a3a224a6e67ad1f924bc7cf32bc"
BUNDLED_VERSION = "20261114"
BUNDLED_DXCC_ENTITIES = 340   # DXCC entities (not '*') in the bundled table; checked by a test
_OVERRIDE = re.compile(r"\((\d+)\)|\[(\d+)\]|<[^>]*>|\{[^}]*\}|~[^~]*~")
_SUFFIXES = {"P", "M", "QRP", "A", "B", "LH"}
_NO_ENTITY = {"MM", "AM"}    # maritime / aeronautical mobile: no DXCC entity
_VERSION = re.compile(r"^VER(\d{8})$")


_CONTINENTS = {"AF", "AN", "AS", "EU", "NA", "OC", "SA"}
_CSV_PRIMARY = re.compile(r"\*?[A-Z0-9]{1,8}(?:/[A-Za-z0-9]{1,4})?")
_CSV_FIRST = re.compile(r"^\*?[A-Z0-9]{1,8}(?:/[A-Za-z0-9]{1,4})?,[^,:]*,\d+,")


class CtyError(ValueError):
    pass


def _add_aliases(aliases, ent, prefixes, exact):
    """Enter the aliases of one entity; returns the =VERyyyymmdd version if one is among them."""
    version = None
    for raw in aliases:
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
        value = (ent, cqo or ent.cq_zone, itu_o or ent.itu_zone)
        if core.startswith("="):
            m = _VERSION.match(core[1:])
            if m:
                version = m.group(1)
            exact.setdefault(core[1:], value)
        elif core:
            prefixes.setdefault(core, value)
    return version


@dataclass(frozen=True)
class Entity:
    name: str
    prefix: str          # primary prefix, without '*'
    continent: str
    cq_zone: int
    itu_zone: int
    dxcc: bool           # False for '*' records (not a DXCC entity)
    dxcc_number: int | None = None   # only from CTY.CSV; CTY.DAT carries none


@dataclass(frozen=True)
class Hint:
    entity: Entity
    matched: str         # the alias that matched
    exact: bool          # matched an =CALL entry
    cq_zone: int
    itu_zone: int
    source: str          # CTY version (=VERyyyymmdd) and sha256 of the file
    basis: str = "callsign prefix (CTY data); a hint, not proof of location"

    @property
    def dxcc_number(self) -> int | None:
        return self.entity.dxcc_number


def dxcc_key(entity):
    """Counting key of a DXCC entity: its number (CTY.CSV), else its name (CTY.DAT has no
    numbers). None for a '*' record, which is no DXCC entity."""
    if not entity.dxcc:
        return None
    return entity.dxcc_number if entity.dxcc_number is not None else entity.name


class CtyTable:
    def __init__(self, prefixes: dict, exact: dict, version: str | None = None,
                 sha256: str | None = None, fmt: str = "CTY.DAT"):
        self._prefixes, self._exact = prefixes, exact
        self._maxlen = max((len(p) for p in prefixes), default=0)
        self.version, self.sha256, self.format = version, sha256, fmt

    @property
    def source(self) -> str:
        return (f"{self.format} version {self.version or 'unknown'}"
                + (f", sha256 {self.sha256}" if self.sha256 else ""))

    def _hint(self, v, matched, exact):
        e, cq, itu = v
        return Hint(e, matched, exact, cq, itu, self.source)

    def __len__(self):
        return len({id(v[0]) for v in self._prefixes.values()} | {id(v[0]) for v in self._exact.values()})

    def entities(self) -> list:
        """Each entity of the table once, '*' records included, ordered by name."""
        seen = {}
        for v in list(self._prefixes.values()) + list(self._exact.values()):
            seen.setdefault(id(v[0]), v[0])
        return sorted(seen.values(), key=lambda e: (e.name, e.prefix))

    def dxcc_keys(self) -> set:
        """The DXCC entities of the table as counting keys (see dxcc_key); '*' records are none."""
        return {dxcc_key(e) for e in self.entities() if e.dxcc}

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
            version = _add_aliases(aliases.replace("\n", " ").split(","), ent, prefixes, exact) or version
        if not prefixes and not exact:
            raise CtyError("no entities found")
        return cls(prefixes, exact, version, sha256)

    @classmethod
    def parse_csv(cls, text: str, sha256: str | None = None) -> "CtyTable":
        """CTY.CSV: one entity per line with its DXCC number (see the module doc). Strict."""
        prefixes, exact, version = {}, {}, None
        for n, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            if any(not ch.isprintable() for ch in line):
                raise CtyError(f"line {n}: control character")
            f = line.split(",")
            if len(f) != 10 or not f[9].endswith(";"):
                raise CtyError(f"line {n}: expected 10 comma-separated fields ending with ';'")
            primary, name, num, cont, cq, itu, lat, lon, tz = (x.strip() for x in f[:9])
            if not _CSV_PRIMARY.fullmatch(primary) or not name:
                raise CtyError(f"line {n}: bad primary prefix or empty name")
            if cont not in _CONTINENTS:
                raise CtyError(f"line {n}: continent {cont!r} is not one of {sorted(_CONTINENTS)}")
            try:
                num_i, cq_i, itu_i = int(num), int(cq), int(itu)
                float(lat), float(lon), float(tz)
            except ValueError:
                raise CtyError(f"line {n}: DXCC number, zone or position not a number") from None
            if not (num.isdigit() and 1 <= num_i <= 999 and 1 <= cq_i <= 40 and 1 <= itu_i <= 90):
                raise CtyError(f"line {n}: DXCC number or zone out of range")
            dxcc = not primary.startswith("*")
            ent = Entity(name, primary.lstrip("*").upper(), cont, cq_i, itu_i, dxcc,
                         num_i if dxcc else None)
            version = _add_aliases(f[9][:-1].split(), ent, prefixes, exact) or version
        if not prefixes and not exact:
            raise CtyError("no entities found")
        return cls(prefixes, exact, version, sha256, "CTY.CSV")

    @classmethod
    def load(cls, path) -> "CtyTable":
        """Read a local CTY.DAT or CTY.CSV; the word BUNDLED reads the pinned copy in data/cty/."""
        bundled = isinstance(path, str) and path == BUNDLED
        p = BUNDLED_PATH if bundled else pathlib.Path(path)
        if not p.is_file():
            raise CtyError(f"{p}: not a regular file")
        with p.open("rb") as f:
            data = f.read(MAX_BYTES + 1)      # bounded even if the file grows
        if len(data) > MAX_BYTES:
            raise CtyError(f"{p}: larger than {MAX_BYTES} bytes")
        text, digest = data.decode("latin-1"), hashlib.sha256(data).hexdigest()
        if bundled and digest != BUNDLED_SHA256:
            raise CtyError(f"{p}: sha256 {digest} is not the pinned {BUNDLED_SHA256}")
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        if _CSV_FIRST.match(first):        # CTY.CSV: third field is the DXCC number
            return cls.parse_csv(text, digest)
        return cls.parse(text, digest)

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
