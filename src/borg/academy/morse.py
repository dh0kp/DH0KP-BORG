# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Morse trainer building blocks (#52): code table, timing, keying plan, tone, Koch drills.

Code table: letters, digits and the punctuation of the international Morse
code (ITU-R M.1677-1), plus common prosigns. A prosign is written `<AR>` and
sent as one character, without the inter-character gap.

Text format of encoded Morse: elements `.` and `-`, one space between
characters, ` / ` between words, e.g. `encode("CQ DE")` -> `-.-. --.- / -.. .`.
Unknown characters, unknown prosigns and unknown codes raise MorseError.

Some prosigns share their code with a character: <AR> = `+`, <BT> = `=`,
<KN> = `(`. `decode()` returns the character by default and the prosign with
`prefer_prosigns=True`. Codes that only exist as a prosign (<SK>, <AS>, ...)
always decode to the prosign.

Timing (PARIS standard): one unit = 1200 / WPM ms. Dot 1 unit, dash 3, gap
inside a character 1, between characters 3, between words 7. The word
"PARIS" plus its word gap is exactly 50 units, so WPM words take one minute.

Farnsworth: characters are sent at the character speed `wpm`, and only the
gaps between characters and words are stretched so that the overall speed
is `effective_wpm`. Derivation: of the 50 PARIS units, 31 belong to the
characters themselves (elements and the gaps inside characters) and 19 are
spacing (4 inter-character gaps of 3 units + 1 word gap of 7 units). With
u_c = 1200 / wpm (character unit) and u_f the stretched spacing unit, one
PARIS word must take 60000 / effective_wpm ms:

    31 * u_c + 19 * u_f = 60000 / effective_wpm
    u_f = (60000 / effective_wpm - 37200 / wpm) / 19     [ms]

The inter-character gap is 3 * u_f, the word gap 7 * u_f. For
effective_wpm == wpm this gives u_f == u_c. This is the same relation as the
commonly cited ARRL/KE3Z formula t_a = (60 c - 37.2 s) / (s c) seconds of
total spacing per PARIS word (19 * u_f = t_a).

Audio: `tone_pcm16()` returns PCM16 little-endian mono bytes (the format of
borg.audio.packet, 8 or 16 kHz). It never opens an audio device.
"""
from __future__ import annotations

import math
import random
import sys
from array import array
from dataclasses import dataclass

CHARS = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.",
    "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.",
    "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.", "S": "...", "T": "-", "U": "..-",
    "V": "...-", "W": ".--", "X": "-..-", "Y": "-.--", "Z": "--..",
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-", "5": ".....",
    "6": "-....", "7": "--...", "8": "---..", "9": "----.",
    ".": ".-.-.-", ",": "--..--", ":": "---...", "?": "..--..", "'": ".----.",
    "-": "-....-", "/": "-..-.", "(": "-.--.", ")": "-.--.-", '"': ".-..-.",
    "=": "-...-", "+": ".-.-.", "@": ".--.-.",
}
PROSIGNS = {
    "AR": ".-.-.",     # end of message
    "SK": "...-.-",    # end of contact
    "BT": "-...-",     # separator / break
    "KN": "-.--.",     # go ahead, named station only
    "AS": ".-...",     # wait
    "HH": "........",  # error
    "SN": "...-.",     # understood (also written VE)
    "KA": "-.-.-",     # starting signal (also written CT)
}
_CHAR_BY_CODE = {v: k for k, v in CHARS.items()}
_PROSIGN_BY_CODE = {v: k for k, v in PROSIGNS.items()}
assert len(_CHAR_BY_CODE) == len(CHARS) and len(_PROSIGN_BY_CODE) == len(PROSIGNS)

# Koch method: start with two characters at full character speed and add one
# character per lesson once copy is good enough. The order below is data, not
# an official standard. It is the order commonly used by Koch trainers (as
# seen in LCWO.net), recorded offline and NOT verified against a primary
# source; any order of this table's characters works with koch_exercise().
KOCH_ORDER = {
    "method": "Koch method",
    "source": "order as commonly used by Koch-method trainers (e.g. LCWO.net); not verified "
              "against a primary source, no claim of an official order",
    "verified": False,
    "chars": list("KMURESNAPTLWI.JZ=FOY,VG5/Q92H38B?47C1D60X"),
}
assert all(c in CHARS for c in KOCH_ORDER["chars"]) and \
    len(set(KOCH_ORDER["chars"])) == len(KOCH_ORDER["chars"])

SAMPLE_RATES = (8000, 16000)


class MorseError(ValueError):
    """Unknown character, prosign or code, or invalid timing/tone parameters."""


def _tokens(text: str) -> list[list[str]]:
    """Split text into words of tokens (single characters or prosign names)."""
    if not isinstance(text, str):
        raise MorseError("text must be a string")
    words = []
    for raw in text.upper().split():
        toks, i = [], 0
        while i < len(raw):
            c = raw[i]
            if c == "<":
                j = raw.find(">", i)
                if j < 0:
                    raise MorseError(f"unterminated prosign in {raw!r}")
                name = raw[i + 1:j]
                if name not in PROSIGNS:
                    raise MorseError(f"unknown prosign <{name}>")
                toks.append(f"<{name}>")
                i = j + 1
                continue
            if c not in CHARS:
                raise MorseError(f"no Morse code for {c!r}")
            toks.append(c)
            i += 1
        words.append(toks)
    return words


def _code(tok: str) -> str:
    return PROSIGNS[tok[1:-1]] if tok.startswith("<") else CHARS[tok]


def encode(text: str) -> str:
    """Text -> Morse text (`.`/`-`, space between characters, ` / ` between words)."""
    return " / ".join(" ".join(_code(t) for t in w) for w in _tokens(text))


def decode(code: str, prefer_prosigns: bool = False) -> str:
    """Morse text -> text. Raises MorseError for any unknown code or stray symbol."""
    if not isinstance(code, str):
        raise MorseError("code must be a string")
    if not code.strip():
        return ""
    words = []
    for w in code.split("/"):
        chars = w.split()
        if not chars:
            raise MorseError("empty word in Morse text")
        out = []
        for c in chars:
            if set(c) - {".", "-"}:
                raise MorseError(f"invalid Morse symbol in {c!r}")
            if (prefer_prosigns or c not in _CHAR_BY_CODE) and c in _PROSIGN_BY_CODE:
                out.append(f"<{_PROSIGN_BY_CODE[c]}>")
            elif c in _CHAR_BY_CODE:
                out.append(_CHAR_BY_CODE[c])
            else:
                raise MorseError(f"unknown Morse code {c!r}")
        words.append("".join(out))
    return " ".join(words)


def _speed(v, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) \
            or not 0 < v <= 200:
        raise MorseError(f"{name} must be a number in (0, 200]")
    return float(v)


@dataclass(frozen=True)
class Timing:
    """PARIS timing with optional Farnsworth spacing (all durations in ms)."""
    wpm: float
    effective_wpm: float | None = None

    def __post_init__(self):
        _speed(self.wpm, "wpm")
        if self.effective_wpm is not None and \
                _speed(self.effective_wpm, "effective_wpm") > self.wpm:
            raise MorseError("effective_wpm must not exceed the character speed wpm")

    @property
    def unit_ms(self) -> float:
        return 1200.0 / self.wpm

    @property
    def spacing_unit_ms(self) -> float:
        """Farnsworth spacing unit u_f (see module docstring); equals unit_ms without Farnsworth."""
        s = self.effective_wpm
        if s is None or s == self.wpm:
            return self.unit_ms
        return (60000.0 / s - 31 * self.unit_ms) / 19

    dot_ms = property(lambda self: self.unit_ms)
    dash_ms = property(lambda self: 3 * self.unit_ms)
    element_gap_ms = property(lambda self: self.unit_ms)
    char_gap_ms = property(lambda self: 3 * self.spacing_unit_ms)
    word_gap_ms = property(lambda self: 7 * self.spacing_unit_ms)


def keying_plan(text: str, timing: Timing) -> list[tuple[bool, float]]:
    """Keying plan for text: list of (key down?, duration ms), no leading or trailing gap.

    Consecutive gaps are merged, so key-down and key-up alternate."""
    if not isinstance(timing, Timing):
        raise MorseError("timing must be a Timing")
    plan: list[tuple[bool, float]] = []
    for wi, word in enumerate(_tokens(text)):
        if wi:
            plan.append((False, timing.word_gap_ms))
        for ci, tok in enumerate(word):
            if ci:
                plan.append((False, timing.char_gap_ms))
            for ei, el in enumerate(_code(tok)):
                if ei:
                    plan.append((False, timing.element_gap_ms))
                plan.append((True, timing.dot_ms if el == "." else timing.dash_ms))
    return plan


def plan_units(plan, timing: Timing) -> float:
    """Total plan duration in units of the character speed."""
    return sum(ms for _, ms in plan) / timing.unit_ms


def tone_pcm16(plan, sample_rate: int = 8000, freq_hz: float = 600.0,
               amplitude: float = 0.5, ramp_ms: float = 5.0) -> bytes:
    """Render a keying plan as PCM16 little-endian mono bytes (sine with raised-cosine ramps).

    Returns bytes only; never plays them. Segment boundaries are placed on the
    cumulative time, so long plans do not drift."""
    if sample_rate not in SAMPLE_RATES:
        raise MorseError(f"sample_rate must be one of {SAMPLE_RATES}")
    for v, name, lo, hi in ((freq_hz, "freq_hz", 1, sample_rate / 2), (amplitude, "amplitude", 0, 1),
                            (ramp_ms, "ramp_ms", 0, 50)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) \
                or not lo <= v <= hi or (name == "freq_hz" and v >= hi):
            raise MorseError(f"{name} out of range")
    out = array("h")
    t_ms, pos = 0.0, 0
    full = amplitude * 32767
    for on, ms in plan:
        if not isinstance(ms, (int, float)) or isinstance(ms, bool) or not math.isfinite(ms) or ms < 0:
            raise MorseError("plan durations must be finite and >= 0")
        t_ms += ms
        end = round(t_ms * sample_rate / 1000)
        n = end - pos
        if not on:
            out.extend([0] * n)
        else:
            ramp = min(int(ramp_ms * sample_rate / 1000), n // 2)
            w = 2 * math.pi * freq_hz / sample_rate
            for i in range(n):
                g = 1.0
                if ramp and i < ramp:
                    g = 0.5 - 0.5 * math.cos(math.pi * i / ramp)
                elif ramp and i >= n - ramp:
                    g = 0.5 - 0.5 * math.cos(math.pi * (n - 1 - i) / ramp)
                out.append(int(round(full * g * math.sin(w * i))))
        pos = end
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def koch_chars(n: int, order=None) -> list[str]:
    """The first n characters of the Koch order (n >= 2)."""
    chars = list(order if order is not None else KOCH_ORDER["chars"])
    if isinstance(n, bool) or not isinstance(n, int) or not 2 <= n <= len(chars):
        raise MorseError(f"n must be an integer in [2, {len(chars)}]")
    if any(c not in CHARS for c in chars) or len(set(chars)) != len(chars):
        raise MorseError("order must list distinct characters of the code table")
    return chars[:n]


def koch_exercise(n: int, seed, groups: int = 10, group_len: int = 5, order=None) -> str:
    """Deterministic drill: `groups` random groups of `group_len` from the first n Koch characters."""
    if isinstance(seed, bool) or not isinstance(seed, (int, str)):
        raise MorseError("seed must be an int or str")
    for v, name in ((groups, "groups"), (group_len, "group_len")):
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 1000:
            raise MorseError(f"{name} must be an integer in [1, 1000]")
    chars = koch_chars(n, order)
    rng = random.Random(seed)
    return " ".join("".join(rng.choice(chars) for _ in range(group_len)) for _ in range(groups))


def levenshtein(a, b) -> int:
    """Edit distance (insert, delete, substitute; each cost 1) between two sequences."""
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _norm(s: str) -> str:
    if not isinstance(s, str):
        raise MorseError("copy must be a string")
    return " ".join(s.upper().split())


def char_error_rate(expected: str, received: str) -> float:
    """Character error rate: Levenshtein distance / length of the expected text.

    Both texts are upper-cased and whitespace is collapsed to single spaces
    (spaces count as characters). Can exceed 1.0 for long garbage copy."""
    e, r = _norm(expected), _norm(received)
    if not e:
        raise MorseError("expected text must not be empty")
    return levenshtein(e, r) / len(e)
