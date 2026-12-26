# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ICAO/NATO spelling alphabet and callsign spelling (#52).

Letters use the ICAO spelling (`Alfa`, `Juliett`, `X-ray`). Digits are spelled
`Zero` … `Nine` by default; `icao_digits=True` gives the ICAO pronunciation
forms (`Tree`, `Fower`, `Fife`, `Niner`). The callsign separator `/` is
spelled `Stroke`. Unknown characters raise PhoneticError.
"""
from __future__ import annotations

import re

LETTERS = {
    "A": "Alfa", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo", "F": "Foxtrot",
    "G": "Golf", "H": "Hotel", "I": "India", "J": "Juliett", "K": "Kilo", "L": "Lima",
    "M": "Mike", "N": "November", "O": "Oscar", "P": "Papa", "Q": "Quebec", "R": "Romeo",
    "S": "Sierra", "T": "Tango", "U": "Uniform", "V": "Victor", "W": "Whiskey",
    "X": "X-ray", "Y": "Yankee", "Z": "Zulu",
}
DIGITS = {"0": "Zero", "1": "One", "2": "Two", "3": "Three", "4": "Four", "5": "Five",
          "6": "Six", "7": "Seven", "8": "Eight", "9": "Nine"}
ICAO_DIGITS = dict(DIGITS, **{"3": "Tree", "4": "Fower", "5": "Fife", "9": "Niner"})
SEPARATORS = {"/": "Stroke"}
_CALL = re.compile(r"^[A-Z0-9]+(/[A-Z0-9]+)*$")


class PhoneticError(ValueError):
    """Unknown character or word, or malformed callsign."""


def spell(text: str, icao_digits: bool = False) -> list[str]:
    """Spell letters, digits and `/` word by word; whitespace is ignored."""
    if not isinstance(text, str):
        raise PhoneticError("text must be a string")
    table = {**LETTERS, **(ICAO_DIGITS if icao_digits else DIGITS), **SEPARATORS}
    out = []
    for c in "".join(text.upper().split()):
        if c not in table:
            raise PhoneticError(f"no spelling word for {c!r}")
        out.append(table[c])
    return out


def spell_callsign(call: str, icao_digits: bool = False) -> str:
    """`Q1TEST` -> `Quebec One Tango Echo Sierra Tango`. Checks the shape only
    (letters, digits, `/`-separated parts), never licence or country."""
    if not isinstance(call, str) or not _CALL.match(call.strip().upper()) \
            or not any(ch.isdigit() for ch in call):
        raise PhoneticError(f"not a callsign shape: {call!r}")
    return " ".join(spell(call.strip(), icao_digits))


def unspell(words) -> str:
    """Spelling words -> text (case-insensitive; accepts both digit forms, `Alpha`/`Juliet`/`Xray`)."""
    if isinstance(words, str):
        words = words.split()
    rev = {}
    for table in (LETTERS, DIGITS, ICAO_DIGITS, SEPARATORS):
        rev.update({w.upper(): c for c, w in table.items()})
    rev.update({"ALPHA": "A", "JULIET": "J", "XRAY": "X"})
    out = []
    for w in words:
        if not isinstance(w, str) or w.upper() not in rev:
            raise PhoneticError(f"unknown spelling word {w!r}")
        out.append(rev[w.upper()])
    return "".join(out)
