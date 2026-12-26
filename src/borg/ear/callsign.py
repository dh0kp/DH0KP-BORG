# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign candidates from a voice transcript (#20, #31).

`candidates(transcript)` finds callsigns spoken as ICAO/NATO spelling words,
English or German digit words, bare letters/digits or whole tokens (`DL1ABC`),
with `stroke`/`slash`/`portable`/`mobile`. It returns candidates with a confidence;
it never guesses. A run of symbols is read as callsigns and digit fillers (a
report or serial number) that together cover it; a letter is never left out. If
exactly one such reading exists, its callsigns are certain. Otherwise the
candidate is `ambiguous`, lists every reading in `alternatives` (callsigns spoken
back to back are joined by a space) and has `call = None`, so a caller cannot take
a reading by accident. Examples: `five nine Delta Lima one …` -> `9DL1ABC` or
`DL1ABC`; `Nine Alfa one Alfa Alfa` -> `9A1AA` or `A1AA` (the leading digit could
be a number); two callsigns without a word between them -> each split. If some
letter fits no callsign at all (`Mike Nine Alfa one Alfa Alfa`), the readings that
leave the fewest letters out are listed, and the candidate is always ambiguous.
A run of more than 48 symbols with no other word or punctuation in it (ASR
repetitions), or with more than 256 readings (counted before the fewest-left-out
filter), is not read; it gives no candidate.
Punctuation ends a run. The English words `I` and `a` as bare letters at the edge
of a run may be words: the run is read with and without them, and if that changes
the result, all readings are listed (`… Charlie I copy` -> `DL1ABC` or
`DL1ABCI`); with edge words at both ends, every combination is read. Different
readings of one run are merged into one ambiguous candidate whose alternatives
are readings of the whole run (an ambiguous part shown as `(a | b)`). If only a
reading that keeps the edge word gives a callsign (`I four Kilo Lima Mike` ->
`I4KLM`), that is ambiguous too: the word may be just a word. Spell them `India`/`Alfa` to avoid this. It writes
nothing anywhere; whether a candidate becomes a log entry is the operator's
decision (#31).

Confidence = lowest word confidence x a factor for how it was spoken (spelling
word 1.0, digit word 1.0, whole token 0.9, bare letter 0.7), divided by the number
of readings when ambiguous, and halved when letters had to be left out. It is a ranking aid, not a calibrated probability.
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
    first_word: int                # index of the first and last word used, counted after
                                   # splitting the transcript (and list items) at spaces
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
    if w == "/":                                  # a written slash, like "stroke"
        return "/", "word"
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
    if not isinstance(transcript, (list, tuple)):
        raise ValueError("transcript must be a string or a list of words")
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
        if run and len(run) <= _MAX_RUN:
            lead = bool(edges) and edges[0] == 0                 # "I"/"a" may be words
            trail = bool(edges) and edges[-1] == len(run) - 1 and len(run) > 1
            out.extend(_with_edge_words(run, lead, trail))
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


_MAX_CALL = 14            # longest shape: 3 + 1 + 4 + "/" + 4 = 13, with margin
_MAX_PARSES = 256
# A spoken callsign with report and serial is a few dozen symbols at most. Longer
# runs without a word or punctuation between them (ASR can repeat a word hundreds
# of times) are not read at all: no candidate, no exception, bounded time.
_MAX_RUN = 48


def _with_edge_words(run, lead: bool, trail: bool) -> list[Candidate]:
    """Read the run with every combination of its edge words I/a kept or left out
    (at most four). Without them is the base reading; a combination that keeps one
    counts only if the letter then fits a full reading.
    - one result, from the base reading: that result;
    - one result, but only with an edge word kept (`I four Kilo Lima Mike`): it is
      ambiguous, since the word may also be just a word;
    - several results: one ambiguous candidate over the run whose alternatives are
      the readings of the whole run, one per result."""
    variants = [(lo, len(run) - hi) for lo in ((1, 0) if lead else (0,))
                for hi in ((1, 0) if trail else (0,))]
    results, base = [], None
    for n, (lo, hi) in enumerate(variants):          # first: both left out
        part = run[lo:hi]
        res = _scan(part, guess=(n == 0)) if part else []
        if n == 0:
            base = res
        if res and res not in results:
            results.append(res)
    if not results:
        return []
    if len(results) == 1 and results[0] == base:
        return base
    readings = tuple(dict.fromkeys(_reading(res) for res in results))
    every = [c for res in results for c in res]
    # confidence before any division by readings, then divided once for this merge
    conf = min(c.confidence * (len(c.alternatives) or 1) for c in every)
    if len(readings) == 1 and len(results[0]) == 1 and not results[0][0].ambiguous:
        readings = (results[0][0].call,)
    return [Candidate(None, min(c.first_word for c in every), max(c.last_word for c in every),
                      round(conf / (len(readings) + (1 if base == [] else 0)), 3),
                      True, readings)]


def _reading(res: list[Candidate]) -> str:
    """Callsigns of one reading of a run, in order; an ambiguous one as (a | b)."""
    return " ".join(c.call if c.call else "(" + " | ".join(c.alternatives) + ")"
                    for c in res)


def _ends(text: str, k: int) -> list[int]:
    return [j for j in range(k + 1, min(len(text), k + _MAX_CALL) + 1)
            if _SHAPE.fullmatch(text, k, j)]


def _parses(text: str, drop_letters: bool):
    """Every way to cover the run with callsigns and digit fillers (a report or a
    serial number); with drop_letters, letters may also be left over (counted).
    -> list of (callsign spans, letters dropped), or None if there are more than
    _MAX_PARSES: an incomplete list of readings would itself be a guess."""
    # Built from the back, without recursion: a long run (ASR output can repeat a
    # word hundreds of times) must neither hit the recursion limit nor take long.
    tail: list[list] = [[] for _ in range(len(text))] + [[((), 0)]]
    for i in range(len(text) - 1, -1, -1):
        res = []
        for j in _ends(text, i):
            if tail[j] is None:
                return None
            res.extend((((i, j),) + segs, d) for segs, d in tail[j])
        if text[i].isdigit() or text[i] == "/" or drop_letters:
            if tail[i + 1] is None:
                return None
            extra = 0 if text[i].isdigit() or text[i] == "/" else 1
            res.extend((segs, d + extra) for segs, d in tail[i + 1])
        if len(res) > _MAX_PARSES:
            return None
        tail[i] = res
    return tail[0]


def _scan(run, guess: bool = True) -> list[Candidate]:
    text = "".join(s for s, _, _ in run)
    if len(text) > _MAX_RUN:
        return []
    parses = _parses(text, drop_letters=False)
    if parses is None:             # too many readings to list them all: not read
        return []
    guessed = not parses
    if guessed and not guess:
        return []
    if guessed:                    # some letter fits no callsign: every reading that
        parses = _parses(text, drop_letters=True)   # leaves fewest letters out
        if not parses:
            return []
        fewest = min(d for _, d in parses)
        parses = [p for p in parses if p[1] == fewest]
    # Group the spans of all parses into clusters of overlapping spans.
    spans = sorted({sp for segs, _ in parses for sp in segs})
    clusters: list[list[int]] = []
    for k, j in spans:
        if clusters and k < clusters[-1][1]:
            clusters[-1][1] = max(clusters[-1][1], j)
        else:
            clusters.append([k, j])
    found = []
    for lo, hi in clusters:
        readings = tuple(dict.fromkeys(
            r for r in (" ".join(text[k:j] for k, j in segs if lo <= k < hi)
                        for segs, _ in parses) if r))
        first = min(k for k, j in spans if lo <= k < hi)
        last = max(j for k, j in spans if lo <= k < hi)
        conf = min(c for _, _, c in run[first:last])
        amb = guessed or len(readings) > 1 or " " in readings[0]
        found.append(Candidate(None if amb else readings[0], run[first][1], run[last - 1][1],
                               round(conf / len(readings) * (0.5 if guessed else 1.0), 3),
                               amb, readings if amb else ()))
    return found
