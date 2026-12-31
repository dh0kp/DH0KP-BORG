# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ASR transcript segment v1 and the engine adapter interface (#277, ADR-0021 step 3).

Stage A (ADR-0016), stdlib only. This module runs no ASR engine, opens no audio
device, loads no model and uses no network. It defines:

- the transcript segment contract `borg.asr-transcript-segment` v1
  (`contracts/asr-transcript-segment.v1.schema.json`, checked by `validate`): the
  words of one stretch of received audio with their times and confidences, the
  engine id and version, the model id and sha256, and the sha256 of the audio the
  engine read. Its provenance is fixed to `source: asr`, `operator_confirmed: false`:
  a segment is always a candidate, never an identification;
- `from_whisper_cpp` and `from_vosk`: parse the JSON that whisper.cpp
  (`--output-json`, or `--output-json-full` with token probabilities) and Vosk
  (`Recognizer.Result()` / `FinalResult()`, with or without `SetWords(True)`)
  write, into segments. Engine version, model and audio hash are not in that JSON;
  the caller passes them from its model manifest (ADR-0021, Decision 5);
- the engine interface (`transcribe(pcm, rate) -> [segment]`), `FakeEngine` for
  tests, and `transcribe(engine, pcm, rate)`, which checks what an engine returns;
- `pairs(segment)` and `text(segment)`: the input for `borg.ear.candidates()` and
  `borg.ear.exchange.extract()`, which stay unchanged.

Times are seconds from the start of the audio that `audio.sha256` names (plus the
caller's `offset_s`). A word without engine confidence is passed to `candidates()`
as a bare word, which counts as 1.0 there, as in a typed transcript; the confidence
is a ranking aid, never a calibrated probability. Segments live in memory only:
nothing here writes a transcript or audio anywhere (ADR-0021, Privacy).
"""
from __future__ import annotations

import hashlib
import math
import re

FORMAT = "borg.asr-transcript-segment"
VERSION = "1"
TOP = {"format", "version", "status", "provenance", "engine", "model", "audio",
       "t0_s", "t1_s", "text", "confidence", "words"}
PROVENANCE = {"source", "operator_confirmed"}
ENGINE = {"id", "version"}
MODEL = {"id", "sha256"}
AUDIO = {"sha256"}
WORD = {"text", "t0_s", "t1_s", "confidence"}
SOURCE = "asr"                # the logbook source of entries made from segments (#31)
MAX_WORDS = 2000              # per segment; whisper.cpp windows are at most 30 s
MAX_SEGMENTS = 4096           # per engine output
MAX_ID = 128
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SPECIAL = re.compile(r"^(\[_[^\]]*\]|<\|[^|]*\|>)$")   # whisper.cpp control tokens


class AsrError(Exception):
    """An engine failed or returned something that is not a valid segment. The caller
    turns ASR off; squelch, levels and CW go on (ADR-0021, Decision 4)."""


def _num(x, lo=None, hi=None):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        return False
    return (lo is None or x >= lo) and (hi is None or x <= hi)


def _id(x):
    return isinstance(x, str) and 0 < len(x) <= MAX_ID and x.strip() == x and x.isprintable()


def validate(seg) -> list[str]:
    """Problems with a segment (empty list: valid). Mirrors the JSON schema, plus two
    rules it cannot state: `text` is the words joined by one space, and each word's
    t0_s <= t1_s."""
    if not isinstance(seg, dict):
        return ["segment must be an object"]
    if set(seg) != TOP:
        return [f"fields must be exactly {sorted(TOP)}"]
    p = []
    if seg["format"] != FORMAT or seg["version"] != VERSION:
        p.append(f"format/version must be {FORMAT} / {VERSION}")
    if seg["status"] != "candidate":
        p.append("status must be candidate: a transcript is never an identification")
    if seg["provenance"] != {"source": SOURCE, "operator_confirmed": False}:
        p.append("provenance must be {source: asr, operator_confirmed: false}")
    e, m, a = seg["engine"], seg["model"], seg["audio"]
    if not (isinstance(e, dict) and set(e) == ENGINE and _id(e["id"]) and _id(e["version"])):
        p.append("engine must have id and version, non-empty strings")
    if not (isinstance(m, dict) and set(m) == MODEL and _id(m["id"])
            and isinstance(m["sha256"], str) and _HEX64.fullmatch(m["sha256"])):
        p.append("model must have id and sha256 (64 lower-case hex)")
    if not (isinstance(a, dict) and set(a) == AUDIO and isinstance(a["sha256"], str)
            and _HEX64.fullmatch(a["sha256"])):
        p.append("audio must have sha256 (64 lower-case hex)")
    if not (_num(seg["t0_s"], 0) and _num(seg["t1_s"], 0) and seg["t0_s"] <= seg["t1_s"]):
        p.append("t0_s and t1_s must be numbers >= 0 with t0_s <= t1_s")
    if seg["confidence"] is not None and not _num(seg["confidence"], 0, 1):
        p.append("confidence must be within 0..1 or null")
    words = seg["words"]
    if not (isinstance(words, list) and 0 < len(words) <= MAX_WORDS):
        p.append(f"words must be a list of 1..{MAX_WORDS} words")
        return p
    for i, w in enumerate(words):
        ok = (isinstance(w, dict) and set(w) == WORD and isinstance(w["text"], str)
              and w["text"] and w["text"].split() == [w["text"]] and w["text"].isprintable())
        if ok:
            t0, t1 = w["t0_s"], w["t1_s"]
            ok = (t0 is None and t1 is None) or (_num(t0, 0) and _num(t1, 0) and t0 <= t1)
            ok = ok and (w["confidence"] is None or _num(w["confidence"], 0, 1))
        if not ok:
            p.append(f"words[{i}] is malformed")
    if not p and seg["text"] != " ".join(w["text"] for w in words):
        p.append("text must be the words joined by single spaces")
    return p


def segment(words, *, engine_id, engine_version, model_id, model_sha256, audio_sha256,
            t0_s=None, t1_s=None) -> dict:
    """Build and check one segment. `words`: (text, confidence|None, t0_s|None, t1_s|None)
    tuples; a text with spaces is split into words that share its times and confidence.
    t0_s/t1_s default to the first and last word time. Segment confidence is the
    lowest word confidence, or null if any word has none."""
    out = []
    for text_, conf, w0, w1 in words:
        for part in str(text_).split():
            out.append({"text": part, "t0_s": w0, "t1_s": w1, "confidence": conf})
    if not out:
        raise ValueError("a segment needs at least one word")
    times = [w[k] for w in out for k in ("t0_s", "t1_s") if w[k] is not None]
    if t0_s is None:
        t0_s = min(times) if times else 0.0
    if t1_s is None:
        t1_s = max(times) if times else t0_s
    confs = [w["confidence"] for w in out]
    seg = {
        "format": FORMAT, "version": VERSION, "status": "candidate",
        "provenance": {"source": SOURCE, "operator_confirmed": False},
        "engine": {"id": engine_id, "version": engine_version},
        "model": {"id": model_id, "sha256": model_sha256},
        "audio": {"sha256": audio_sha256},
        "t0_s": t0_s, "t1_s": t1_s, "text": " ".join(w["text"] for w in out),
        "confidence": None if None in confs else min(confs),
        "words": out,
    }
    problems = validate(seg)
    if problems:
        raise ValueError("; ".join(problems))
    return seg


def _ms(x, what):
    if not _num(x, 0):
        raise ValueError(f"{what} must be a number of milliseconds >= 0")
    return x / 1000.0


def from_whisper_cpp(doc, *, engine_version, model_id, model_sha256, audio_sha256,
                     offset_s: float = 0.0) -> list[dict]:
    """Segments from whisper.cpp JSON output (a parsed object). Each entry of
    `transcription` becomes one segment, timed by its `offsets` (ms). With
    `--output-json-full` its `tokens` give the words: a token whose text starts with a
    space starts a word, control tokens (`[_BEG_]`, `[_TT_…]`, `<|…|>`) are dropped, and
    a word's confidence is the lowest `p` of its tokens. Without tokens the words come
    from `text` with neither time nor confidence. Entries without words are left out."""
    if not isinstance(doc, dict) or not isinstance(doc.get("transcription"), list):
        raise ValueError("whisper.cpp JSON needs a transcription list")
    items = doc["transcription"]
    if len(items) > MAX_SEGMENTS:
        raise ValueError(f"more than {MAX_SEGMENTS} segments")
    if not _num(offset_s, 0):
        raise ValueError("offset_s must be a number >= 0")
    meta = dict(engine_id="whisper.cpp", engine_version=engine_version, model_id=model_id,
                model_sha256=model_sha256, audio_sha256=audio_sha256)
    out = []
    for n, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("offsets"), dict) \
                or not isinstance(item.get("text"), str):
            raise ValueError(f"transcription[{n}] needs offsets and text")
        t0 = offset_s + _ms(item["offsets"].get("from"), f"transcription[{n}].offsets.from")
        t1 = offset_s + _ms(item["offsets"].get("to"), f"transcription[{n}].offsets.to")
        tokens = item.get("tokens")
        words = []
        if tokens is None:
            words = [(w, None, None, None) for w in item["text"].split()]
        elif not isinstance(tokens, list):
            raise ValueError(f"transcription[{n}].tokens must be a list")
        else:
            cur = None                       # [text, conf, t0, t1]
            for k, tok in enumerate(tokens):
                where = f"transcription[{n}].tokens[{k}]"
                if not isinstance(tok, dict) or not isinstance(tok.get("text"), str):
                    raise ValueError(f"{where} needs text")
                if _SPECIAL.match(tok["text"].strip()) or not tok["text"].strip():
                    continue
                p = tok.get("p")
                if not _num(p, 0, 1):
                    raise ValueError(f"{where}.p must be within 0..1")
                off = tok.get("offsets")
                if not isinstance(off, dict):
                    raise ValueError(f"{where} needs offsets")
                k0 = offset_s + _ms(off.get("from"), f"{where}.offsets.from")
                k1 = offset_s + _ms(off.get("to"), f"{where}.offsets.to")
                if cur is None or tok["text"][:1].isspace():
                    if cur is not None:
                        words.append(tuple(cur))
                    cur = [tok["text"].strip(), p, k0, max(k0, k1)]
                else:
                    cur[0] += tok["text"].strip()
                    cur[1] = min(cur[1], p)
                    cur[3] = max(cur[3], k1)
            if cur is not None:
                words.append(tuple(cur))
        if words:
            out.append(segment(words, t0_s=t0, t1_s=max(t0, t1), **meta))
    return out


def from_vosk(result, *, engine_version, model_id, model_sha256, audio_sha256,
              offset_s: float = 0.0) -> list[dict]:
    """Segments (zero or one) from one Vosk final result (a parsed object). With
    `SetWords(True)` its `result` list gives each word's `start`/`end` (s) and `conf`;
    otherwise only `text`, and the words have neither time nor confidence. A partial
    result is not final and is refused, as is a result with `alternatives`
    (`SetMaxAlternatives`), which has no single reading."""
    if not isinstance(result, dict):
        raise ValueError("a Vosk result must be an object")
    if "partial" in result:
        raise ValueError("a partial Vosk result is not final")
    if "alternatives" in result:
        raise ValueError("Vosk results with alternatives are not read")
    if not _num(offset_s, 0):
        raise ValueError("offset_s must be a number >= 0")
    meta = dict(engine_id="vosk", engine_version=engine_version, model_id=model_id,
                model_sha256=model_sha256, audio_sha256=audio_sha256)
    if "result" in result:
        rows = result["result"]
        if not isinstance(rows, list) or len(rows) > MAX_WORDS:
            raise ValueError(f"Vosk result must be a list of at most {MAX_WORDS} words")
        words = []
        for k, r in enumerate(rows):
            if not (isinstance(r, dict) and isinstance(r.get("word"), str)
                    and _num(r.get("start"), 0) and _num(r.get("end"), 0)
                    and r["start"] <= r["end"] and _num(r.get("conf"), 0, 1)):
                raise ValueError(f"Vosk result[{k}] needs word, start <= end and conf 0..1")
            words.append((r["word"], r["conf"], offset_s + r["start"], offset_s + r["end"]))
    else:
        if not isinstance(result.get("text"), str):
            raise ValueError("a Vosk result needs result or text")
        words = [(w, None, None, None) for w in result["text"].split()]
    if not any(str(w[0]).split() for w in words):
        return []
    return [segment(words, **meta)]


def pairs(seg) -> list:
    """The segment's words for `borg.ear.candidates()`: (word, confidence) pairs, or the
    bare word where the engine gave no confidence. Word indices of the candidates count
    these words. One segment at a time: a callsign is never read across two segments."""
    problems = validate(seg)
    if problems:
        raise ValueError("; ".join(problems))
    return [w["text"] if w["confidence"] is None else (w["text"], float(w["confidence"]))
            for w in seg["words"]]


def text(seg) -> str:
    """The segment's text for `borg.ear.exchange.extract()`."""
    problems = validate(seg)
    if problems:
        raise ValueError("; ".join(problems))
    return seg["text"]


class FakeEngine:
    """A scripted engine for tests: it returns the same words for any audio, with that
    audio's sha256. No model, no audio processing."""
    id = "fake"
    version = "1"

    def __init__(self, words, *, model_id: str = "fake-model",
                 model_sha256: str = hashlib.sha256(b"fake-model").hexdigest()):
        self.words = list(words)          # (text, confidence|None, t0_s|None, t1_s|None)
        self.model_id, self.model_sha256 = model_id, model_sha256

    def transcribe(self, pcm: bytes, rate: int) -> list[dict]:
        if not self.words:
            return []
        return [segment(self.words, engine_id=self.id, engine_version=self.version,
                        model_id=self.model_id, model_sha256=self.model_sha256,
                        audio_sha256=hashlib.sha256(pcm).hexdigest())]


def transcribe(engine, pcm: bytes, rate: int) -> list[dict]:
    """Run `engine.transcribe(pcm, rate)` on one segment of received audio (16-bit mono
    PCM bytes) and check its output: every segment valid, at most MAX_SEGMENTS, and
    `audio.sha256` that of `pcm`. Any engine exception or bad output raises AsrError."""
    if not isinstance(pcm, (bytes, bytearray)) or len(pcm) % 2:
        raise ValueError("pcm must be 16-bit mono PCM bytes")
    if isinstance(rate, bool) or not isinstance(rate, int) or rate <= 0:
        raise ValueError("rate must be an int > 0")
    try:
        segs = engine.transcribe(bytes(pcm), rate)
    except Exception as err:            # an engine failure turns ASR off, nothing else
        raise AsrError(f"engine {getattr(engine, 'id', '?')} failed: {err}") from err
    if not isinstance(segs, list) or len(segs) > MAX_SEGMENTS:
        raise AsrError("engine output must be a list of segments")
    digest = hashlib.sha256(bytes(pcm)).hexdigest()
    for i, s in enumerate(segs):
        problems = validate(s)
        if problems:
            raise AsrError(f"segment {i}: " + "; ".join(problems))
        if s["audio"]["sha256"] != digest:
            raise AsrError(f"segment {i}: audio.sha256 is not that of the audio given")
    return segs
