# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exchange fields from a voice or CW transcript (#20): report, locator, serial.

`extract(transcript, mode=None)` reads a transcript string (ASR or CW decoder text,
German or English) and returns `ExchangeField`s in spoken order. Each field carries
the words it was read from (`evidence`: character offsets into the transcript and the
exact text), never a confidence. Nothing is stored, logged or confirmed here; whether
a field goes into a log entry is the operator's decision (#31). Stage A (ADR-0016).

Words. Digits are digit tokens (`59`, `001`) or digit words as in callsign.py
(English, ICAO `niner`, German `null` … `neun`, `zwo`); letters are ICAO/NATO spelling
words with the usual ASR variants (`alpha`, `juliet`). The German spelling alphabet
(`Anton`, `Berta`) is not in the repository and is not read. Number words for tens
(`fifty-nine`, `neunundfünfzig`) are not read either.

Groups. Digits next to each other, with no other word and no punctuation between
them, form one group (`five nine zero zero one`, `59 001`). `and`/`und` may join two
single spoken digits (`five and nine`). A token is never split (`59001` stays five
digits); spoken digits may be split anywhere. A run that holds a spelling letter is
never a report or serial; it may be a locator.

Report (RS/RST). The first 2 (RS) or 3 (RST) digits of a group, R 1-5, S 1-9, T 1-9.
`mode="phone"` allows only RS, `mode="cw"` only RST, `None` both. CW forms with N for
9 (`5NN`, `5N9`) are RST in every mode. `59+10` is read as 59; the plus part is not
kept. The digits after the report in the same group are the serial; the whole group
must be used: report alone, or report plus a serial of 1-4 digits greater than 0.
Otherwise the group gives nothing (phone numbers: `0171…` starts with 0, long runs
do not fit).

Serial. Either (a) a group right after a serial cue (`number`, `nummer`, `nr`,
`serial`, `seriennummer`, with fillers such as `is`/`ist`), the whole group, 1-4
digits, greater than 0, leading zeros kept (`001`); or (b) the rest of a report
group (`59 001`). A bare number without a cue and without a report before it is
never a serial.

Locator (Maidenhead, 4 or 6). A token (`JO40AB`, case-insensitive) or a run of
spelling words and digits that is exactly a locator (`Juliett Oscar four zero Alfa
Bravo`); every candidate goes through `borg.contest.locator.validate_locator`. A
locator inside a longer spelled run (a callsign spelled straight before it) is not
read: a word or punctuation must separate it.

Status, for each field:
- `read`: one reading, and something marks it: a report after a cue (`you are`,
  `report`, `rapport`, `RST`, `UR`, `du bist`, …) or in CW form (`5NN`); a serial
  after its own cue or after a `read` report in the same group; a 6-character
  locator, or a 4-character one after a cue (`locator`, `QTH`, `grid`, …).
- `uncued`: one reading, but nothing in the text says what it is; it may be
  another number (`145 500` is read as RST 145, serial 500) or another word.
- `ambiguous`: several readings of one group (`five nine nine`: RST 599, or RS 59
  and serial 9). Then `kind` is `report_serial`, `value` is None and `alternatives`
  lists each reading as `report=… serial=…`. A cue does not resolve this.

Never a field: a group right after `channel`/`Kanal`, `um`/`at`, `QRG`/`frequency`,
`phone`/`Telefon`, `plus`/`minus`, or right before a unit (`Uhr`, `UTC`, `MHz`,
`kHz`, `W`, `km`, `dB`, `minutes`, …) or next to `point`/`Komma`/a decimal or time
token (`145.500`, `14:30`); a `number`/`Nummer` cue after `phone`, `Telefon`,
`room`, `Kanal`, … is no serial cue. These lists are short and cannot know every
context: `uncued` stays the honest result for a bare number.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from borg.contest.locator import LocatorError, validate_locator
from borg.ear.callsign import _STRIP, _WORDS

KINDS = ("report", "serial", "locator", "report_serial")
STATUSES = ("read", "uncued", "ambiguous")
MODES = (None, "phone", "cw")

_BREAK = ",;:!?."                 # punctuation that ends a group
_CUE_CROSS = ":"                  # "Rapport: 59" - a cue may stand before a colon
_ABBREV = {"NR"}                  # "Nr." is no sentence end

_CW_REPORT = re.compile(r"[1-5][1-9N][1-9N]")
_PLUS_REPORT = re.compile(r"(\d{2,3})\+\d{1,2}(?:DB)?")
_NUM_OTHER = re.compile(r"\d+(?:[.,:/\-]\d+)+")        # 145.500, 14:30, 0171/123
_LOC_SHAPE = re.compile(r"[A-Z]{2}\d{2}(?:[A-Z]{2})?")  # validator decides the rest

_REPORT_SINGLE = {"REPORT", "RAPPORT", "RST", "UR", "RPRT", "SIGNAL", "SIGNALS", "SIGS",
                  "YOURE", "YOU'RE"}
_REPORT_PAIRS = {("YOU", "ARE"), ("DU", "BIST"), ("SIE", "SIND"), ("IHR", "SEID"),
                 ("DU", "KOMMST"), ("SIE", "KOMMEN"), ("IHR", "KOMMT")}
_REPORT_FILLERS = {"IS", "IST", "ARE", "SIND", "A", "AN", "EIN", "EINE", "EINEN", "MIT",
                   "WITH", "OF", "VON", "SOLID", "GLATTE", "GLATT", "FULL", "VOLLE", "ALSO",
                   "AUCH", "HIER", "HERE", "NOW", "JETZT", "BEI", "MIR", "ME"}
_SERIAL_SINGLE = {"NUMBER", "NUMMER", "NR", "SERIAL", "SERIENNUMMER", "LAUFENDE",
                  "LFD", "CONTESTNUMMER"}
_SERIAL_FILLERS = {"IS", "IST"}
_SERIAL_NOT_AFTER = {"PHONE", "TELEPHONE", "TELEFON", "HANDY", "FAX", "ROOM", "ZIMMER",
                     "HOUSE", "HAUS", "KANAL", "CHANNEL", "ACCOUNT", "KUNDEN", "KONTO"}
_LOC_SINGLE = {"LOCATOR", "LOKATOR", "LOC", "QTH", "QTH-LOCATOR", "QTH-LOKATOR", "GRID",
               "GRIDSQUARE", "SQUARE", "WWL", "MAIDENHEAD"}
_LOC_FILLERS = {"IS", "IST", "IN", "IM", "MY", "MEIN", "MEINE", "THE", "DER", "DAS", "VON",
                "OF", "HIER", "HERE", "ALSO", "AUCH", "SQUARE"}
_BLOCK_BEFORE = {"KANAL", "CHANNEL", "CH", "UM", "AT", "QRG", "FREQUENZ", "FREQUENCY",
                 "FREQ", "TELEFON", "TELEFONNUMMER", "RUFNUMMER", "HANDYNUMMER", "PHONE",
                 "TEL", "HANDY", "FAX", "PLUS", "MINUS", "POINT", "PUNKT", "KOMMA",
                 "DECIMAL", "DOT", "ZIMMER", "ROOM", "SEITE", "PAGE", "SEIT", "SINCE"}
_BLOCK_AFTER = {"UHR", "UTC", "O'CLOCK", "OCLOCK", "MHZ", "KHZ", "HZ", "MEGAHERTZ",
                "KILOHERTZ", "HERTZ", "WATT", "W", "KW", "KM", "KILOMETER", "KILOMETERS",
                "KILOMETRES", "METER", "METERS", "METRES", "MINUTEN", "MINUTES", "MIN",
                "SEKUNDEN", "SECONDS", "PROZENT", "PERCENT", "GRAD", "DEGREES", "EURO",
                "EUR", "DOLLAR", "JAHRE", "YEARS", "DB", "POINT", "PUNKT", "KOMMA",
                "DECIMAL", "DOT"}
_JOIN = {"AND", "UND"}
_MAX_LOOKBACK = 4


@dataclass(frozen=True)
class Evidence:
    start: int                     # character offsets into the transcript
    end: int
    text: str                      # == transcript[start:end]


@dataclass(frozen=True)
class ExchangeField:
    kind: str                      # see KINDS; report_serial only when ambiguous
    status: str                    # see STATUSES
    value: str | None              # None when ambiguous: then see `alternatives`
    evidence: Evidence             # the words the field was read from
    alternatives: tuple[str, ...] = ()
    cue: Evidence | None = None    # the cue word(s) that marked it, if any


@dataclass
class _Word:
    norm: str
    start: int
    end: int
    before: str                    # punctuation stripped in front
    after: str                     # punctuation stripped behind
    cls: str                       # digit, letter, loctoken, numother, other
    digits: str = ""
    spoken: bool = False           # a digit word (may be split), not a token
    cw: bool = False               # CW report form such as 5NN


def _classify(w: _Word) -> None:
    u = w.norm
    key = u.replace("-", "")
    if key in _WORDS:
        sym = _WORDS[key]
        if sym.isdigit():
            w.cls, w.digits, w.spoken = "digit", sym, True
        else:
            w.cls = "letter"
            w.digits = sym
    elif u.isdigit() and u.isascii():
        w.cls, w.digits = "digit", u
    elif _CW_REPORT.fullmatch(u) and "N" in u:
        w.cls, w.digits, w.cw = "digit", u.replace("N", "9"), True
    elif _PLUS_REPORT.fullmatch(u):
        w.cls, w.digits = "digit", _PLUS_REPORT.fullmatch(u).group(1)
    elif _NUM_OTHER.fullmatch(u):
        w.cls = "numother"
    elif _LOC_SHAPE.fullmatch(u):
        w.cls = "loctoken"
    else:
        w.cls = "other"


def _words(text: str) -> list[_Word]:
    out = []
    for m in re.finditer(r"\S+", text):
        raw = m.group()
        core = raw.strip(_STRIP)
        lead = len(raw) - len(raw.lstrip(_STRIP))
        if not core:
            if out:
                out[-1].after += raw
            continue
        start = m.start() + lead
        w = _Word(core.upper(), start, start + len(core), raw[:lead], raw[lead + len(core):], "")
        if w.norm in _ABBREV:
            w.after = w.after.replace(".", "", 1)
        _classify(w)
        out.append(w)
    return out


def _brk(a: _Word, b: _Word, allow: str = "") -> bool:
    """Punctuation between two neighbouring words ends a group."""
    s = (a.after + b.before)
    return any(c in _BREAK and c not in allow for c in s)


def _ev(text: str, ws: list[_Word], i: int, j: int) -> Evidence:
    return Evidence(ws[i].start, ws[j].end, text[ws[i].start:ws[j].end])


def _cue(text, ws, i, single, pairs, fillers):
    """Look back from word i (the first word of the group) for a cue, across fillers,
    at most _MAX_LOOKBACK words, not across punctuation other than a colon.
    -> (Evidence, index of the first cue word) or None."""
    j = i - 1
    for _ in range(_MAX_LOOKBACK):
        if j < 0 or _brk(ws[j], ws[j + 1], _CUE_CROSS):
            return None
        w = ws[j].norm
        if j > 0 and (ws[j - 1].norm, w) in pairs and not _brk(ws[j - 1], ws[j]):
            return _ev(text, ws, j - 1, j), j - 1
        if w in single:
            return _ev(text, ws, j, j), j
        if w not in fillers:
            return None
        j -= 1
    return None


def _valid_report(rep: str, mode, cw: bool) -> bool:
    if len(rep) == 2:
        ok = mode != "cw" and not cw
    elif len(rep) == 3:
        ok = mode != "phone" or cw
    else:
        return False
    return ok and "1" <= rep[0] <= "5" and all("1" <= c <= "9" for c in rep[1:])


def _valid_serial(s: str) -> bool:
    return 1 <= len(s) <= 4 and int(s) > 0


def extract(transcript, mode=None) -> list[ExchangeField]:
    """Transcript string -> exchange fields in spoken order (see the module doc)."""
    if not isinstance(transcript, str):
        raise ValueError("transcript must be a string")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    ws = _words(transcript)
    out: list[ExchangeField] = []
    i = 0
    while i < len(ws):
        w = ws[i]
        if w.cls == "loctoken":
            out.extend(_locator(transcript, ws, i, i, w.norm))
            i += 1
            continue
        if w.cls not in ("digit", "letter"):
            i += 1
            continue
        j, members = i, [i]                  # one run: symbols without break or other word
        while j + 1 < len(ws) and not _brk(ws[j], ws[j + 1]):
            nxt = ws[j + 1]
            if nxt.cls in ("digit", "letter"):
                j += 1
                members.append(j)
            elif (nxt.norm in _JOIN and len(members) == 1 and ws[i].spoken
                  and j + 2 < len(ws) and ws[j + 2].spoken and ws[j + 2].cls == "digit"
                  and not _brk(nxt, ws[j + 2])):
                members.append(j + 2)        # "five and nine"
                j += 2
            else:
                break
        if any(ws[k].cls == "letter" for k in members):
            if all(ws[k].cls == "letter" or len(ws[k].digits) <= 2 for k in members):
                out.extend(_locator(transcript, ws, i, j,
                                    "".join(ws[k].digits for k in members), spelled=True))
        else:
            out.extend(_digits(transcript, ws, i, j, members, mode))
        i = j + 1
    return out


def _locator(text, ws, i, j, raw, spelled=False) -> list[ExchangeField]:
    if not _LOC_SHAPE.fullmatch(raw):
        return []
    try:
        loc = validate_locator(raw)
    except LocatorError:
        return []
    cue = _cue(text, ws, i, _LOC_SINGLE, set(), _LOC_FILLERS)
    status = "read" if len(loc) == 6 or cue else "uncued"
    return [ExchangeField("locator", status, loc, _ev(text, ws, i, j), (),
                          cue[0] if cue else None)]


def _blocked(ws, i, j) -> bool:
    if i > 0 and not _brk(ws[i - 1], ws[i]) and \
            (ws[i - 1].norm in _BLOCK_BEFORE or ws[i - 1].cls == "numother"):
        return True
    if j + 1 < len(ws) and not _brk(ws[j], ws[j + 1]) and \
            (ws[j + 1].norm in _BLOCK_AFTER or ws[j + 1].cls == "numother"):
        return True
    return False


def _digits(text, ws, i, j, members, mode) -> list[ExchangeField]:
    if _blocked(ws, i, j):
        return []
    digits = "".join(ws[k].digits for k in members)
    scue = _cue(text, ws, i, _SERIAL_SINGLE, set(), _SERIAL_FILLERS)
    if scue:
        k = scue[1]
        if k > 0 and ws[k - 1].norm in _SERIAL_NOT_AFTER and not _brk(ws[k - 1], ws[k]):
            return []                        # "phone number ...": no serial, no report
        if not _valid_serial(digits):
            return []
        return [ExchangeField("serial", "read", digits, _ev(text, ws, i, j), (), scue[0])]
    readings = []                            # (items used for the report, report, serial)
    for n in (1, 2, 3):
        if n > len(members):
            break
        rep = "".join(ws[k].digits for k in members[:n])
        cw = any(ws[k].cw for k in members[:n])
        if not _valid_report(rep, mode, cw):
            continue
        rest = "".join(ws[k].digits for k in members[n:])
        if not rest or _valid_serial(rest):
            readings.append((n, rep, rest or None))
    if not readings:
        return []
    rcue = _cue(text, ws, i, _REPORT_SINGLE, _REPORT_PAIRS, _REPORT_FILLERS)
    cue_ev = rcue[0] if rcue else None
    if len(readings) > 1:
        alts = tuple(f"report={r}" + (f" serial={s}" if s else "") for _, r, s in readings)
        return [ExchangeField("report_serial", "ambiguous", None, _ev(text, ws, i, j),
                              alts, cue_ev)]
    n, rep, ser = readings[0]
    cw = any(ws[k].cw for k in members[:n])
    status = "read" if (rcue or cw) else "uncued"
    rep_end = members[n - 1]
    out = [ExchangeField("report", status, rep, _ev(text, ws, i, rep_end), (), cue_ev)]
    if ser:
        out.append(ExchangeField("serial", status, ser,
                                 _ev(text, ws, members[n], j), (), None))
    return out
