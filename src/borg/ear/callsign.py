# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign candidates from a voice transcript (#20, #31).

`candidates(transcript)` finds callsigns spoken as ICAO/NATO spelling words,
English or German digit words, bare letters/digits or whole tokens (`DL1ABC`),
with `stroke`/`slash`/`portable`/`mobile`. It returns candidates with a confidence;
it never guesses. Wherever a callsign boundary is not determined by the transcript,
the candidate is `ambiguous`, lists every reading in `alternatives` and has
`call = None`, so a caller cannot take a reading by accident:
- digits right before it (`five nine Delta Lima one …` -> `9DL1ABC` or `DL1ABC`);
  a callsign that starts right at the start of a run keeps its digit (`9A1AA`);
- letters right after it (`… Alfa Bravo Charlie Delta Lima two …`: two callsigns
  without a word between them, or a suffix longer than four letters);
- letters right before it that cannot start a callsign (`Kilo Delta Lima one …`).
Punctuation ends a run. The English words `I` and `a` as bare letters at the edge
of a run are taken as words, not letters (spell them `India`/`Alfa`). It writes
nothing anywhere; whether a candidate becomes a log entry is the operator's
decision (#31).

Confidence = lowest word confidence x a factor for how it was spoken (spelling
word 1.0, digit word 1.0, whole token 0.9, bare letter 0.7), divided by the number
of readings when ambiguous. It is a ranking aid, not a calibrated probability.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from borg.academy.phonetic import DIGITS, ICAO_DIGITS, LETTERS

_WORDS: dict[str, str] = {w.upper(): c for c, w in LETTERS.items()}
_WORDS.update({"ALPHA": "A", "JULIET": "J", "XRAY": "X", "WHISKY": "W"})
for _t in (DIGITS, ICAO_DIGITS):
    _WORDS.update({w.upper(): c for c, w in _t.items()})
_WORDS.update({"NULL": "0", "EINS": "1", "ZWEI": "2", "ZWO": "2", "DREI": "3", "VIER": "4",
               "FÜNF": "5", "FUENF": "5", "SECHS": "6", "SIEBEN": "7", "ACHT": "8",
               "NEUN": "9"})
_SEPARATORS = {"STROKE": "/", "SLASH": "/", "PORTABLE": "/P", "MOBILE": "/M"}
_FACTOR = {"word": 1.0, "token": 0.9, "letter": 0.7}
# ITU-like shape: prefix (letter first, or digit + 1-2 letters), one digit, 1-4
# letter suffix, optional /suffix. Shape only, never licence or country.
_SHAPE = re.compile(r"(?:[0-9][A-Z]{1,2}|[A-Z][A-Z0-9]?)[0-9][A-Z]{1,4}(?:/[A-Z0-9]{1,4})?")
_TOKEN = re.compile(r"[A-Z0-9]+(?:/[A-Z0-9]+)?")
_STRIP = ".,;:!?\"'()"


@dataclass(frozen=True)
class Candidate:
    call: str | None               # None when ambiguous: then see `alternatives`
    first_word: int                # index of the first and last transcript word used
    last_word: int
    confidence: float
    ambiguous: bool = False
    alternatives: tuple[str, ...] = ()


def _symbols(word: str):
    """-> (symbols, kind) or None if the word cannot be part of a callsign."""
    w = word.strip(_STRIP).upper()
    if not w:
        return None
    if w.replace("-", "") in _WORDS:
        return _WORDS[w.replace("-", "")], "word"
    if w in _SEPARATORS:
        return _SEPARATORS[w], "word"
    if len(w) == 1 and w.isalnum() and w.isascii():
        return w, ("word" if w.isdigit() else "letter")
    if len(w) > 2 and _TOKEN.fullmatch(w) and _SHAPE.fullmatch(w):
        return w, "token"
    return None


_EDGE_WORDS = {"I", "A"}           # English words, not letters, at the edge of a run
_ENDS_RUN = ".,;:!?"


def _norm(transcript) -> list[tuple[str, float]]:
    if isinstance(transcript, str):
        return [(w, 1.0) for w in transcript.split()]
    out = []
    for item in transcript:
        w, c = item if isinstance(item, tuple) else (item, 1.0)
        if not isinstance(w, str) or isinstance(c, bool) or not isinstance(c, (int, float)) \
                or not 0.0 <= c <= 1.0:
            raise ValueError("transcript items must be word or (word, confidence 0..1)")
        out.extend((p, float(c)) for p in w.split())
    return out


def candidates(transcript) -> list[Candidate]:
    """Transcript (string, or words / (word, confidence) pairs) -> callsign candidates
    in spoken order."""
    words = _norm(transcript)
    out: list[Candidate] = []
    run: list[tuple[str, int, float]] = []      # (symbol, word index, confidence)

    edges: list[int] = []                         # run indices of bare I/A words

    def flush():
        if run and edges and edges[-1] == len(run) - 1:
            run.pop()                             # trailing "I"/"a" is a word
        if run and edges and edges[0] == 0:
            run.pop(0)                            # leading "I"/"a" is a word
        if run:
            out.extend(_scan(run))
        run.clear()
        edges.clear()

    for i, (w, conf) in enumerate(words):
        if w[:1] in _ENDS_RUN:
            flush()
        s = _symbols(w)
        if s is None:
            flush()
            continue
        sym, kind = s
        if kind == "token":                     # a whole callsign token stands alone
            flush()
            out.append(Candidate(sym, i, i, round(conf * _FACTOR["token"], 3)))
            continue
        if sym.startswith("/") and run and run[-1][0] == "/":
            sym = sym[1:]                       # "stroke portable" -> /P, not //P
        if kind == "letter" and sym in _EDGE_WORDS:
            edges.append(len(run))
        for ch in sym:
            run.append((ch, i, conf * _FACTOR[kind]))
        if w.rstrip()[-1:] in _ENDS_RUN:
            flush()
    flush()
    return out


def _ends(text: str, k: int) -> list[int]:
    """Possible end positions of a callsign starting at k. When the longest one is
    followed by a letter, the boundary is not determined and all are possible."""
    ends = [j for j in range(k + 1, len(text) + 1) if _SHAPE.fullmatch(text, k, j)]
    if not ends:
        return []
    last = ends[-1]
    if last == len(text) or not text[last].isalpha():
        return [last]
    return ends


def _scan(run) -> list[Candidate]:
    text = "".join(s for s, _, _ in run)
    found: list[Candidate] = []
    froms = {0}                                   # where the next callsign may begin
    while froms:
        p = min(froms)
        if p >= len(text):
            break
        readings = set()
        for f in froms:
            here = {(f, j) for j in _ends(text, f)}
            if here:                              # a callsign starts right here: no
                readings |= here                  # digit of it is dropped
                continue
            k = f                                 # otherwise leading digits may be a
            while k < len(text) and text[k].isdigit():   # report: each start is a reading
                k += 1
                readings |= {(k, j) for j in _ends(text, k)}
        readings = sorted(readings)
        if not readings:
            # Nothing starts here: skip ahead to the next position where a callsign
            # can start; every start between here and the next digit is a reading.
            nxt = next((q for q in range(p + 1, len(text)) if _ends(text, q)), None)
            if nxt is None:
                break
            digit = next((d for d in range(nxt, len(text)) if text[d].isdigit()), nxt + 1)
            froms = set(range(nxt, digit))
            readings = sorted({(k, j) for k in froms for j in _ends(text, k)})
            if not readings:
                break
        first = min(k for k, _ in readings)
        end = max(j for _, j in readings)
        conf = min(c for _, _, c in run[first:end])
        calls = tuple(dict.fromkeys(text[k:j] for k, j in readings))
        amb = len(calls) > 1
        found.append(Candidate(None if amb else calls[0], run[first][1], run[end - 1][1],
                               round(conf / len(calls), 3), amb, calls if amb else ()))
        froms = {j for _, j in readings if j < len(text)}
    return found
