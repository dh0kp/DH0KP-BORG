# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RX decode events v1 (#20, ADR-0018): one CW decode of one squelch segment.

Receive only, stdlib only. An event is a *candidate*: what a decoder read, with
where it came from and how sure it is. It names no station: a decoded callsign
is text here, never an identification (that needs #31 and the operator).

Radio, channel, frequency and mode come only from a configuration the caller
names (`config_source`); anything not given stays None. Nothing is guessed from
the audio.
"""
from __future__ import annotations

import math
import re
import uuid
from datetime import datetime, timezone

from borg.ear.cw import DECODER_VERSION, text_of

FORMAT = "borg.rx-decode-event"
VERSION = "1"
_NS = uuid.UUID("0d6c3f43-2a59-4b8e-9a1e-7c1f3b9e2d01")  # namespace for event ids
_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")
TOP = {"format", "version", "event_id", "kind", "status", "utc_start", "segment_id",
       "origin", "radio", "result", "quality"}
RADIO = {"radio_id", "channel_id", "frequency_hz", "mode", "config_source"}
ORIGIN = {"source", "decoder", "decoder_version"}
RESULT = {"text", "chars", "wpm", "pitch_hz", "snr_db"}
CHAR = {"text", "code", "known", "offset_s", "masked_start", "uncertain_start"}
QUALITY = {"unknown_chars", "uncertain_start", "masked_marks", "frames_lost", "carriers"}


def _utc(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def cw_event(events: list, *, utc_start: float, source: str, segment_id=None, pitch_hz=None,
             frames_lost: int = 0, radio: dict | None = None) -> dict | None:
    """Build one event from the decoder events of one segment. Times in `events` must be
    relative to the segment start (feed the decoder from t = 0 at the start of the
    segment): they go into the event id, so the same decode gives the same id.
    `utc_start` is the segment start in UTC epoch seconds. wpm and snr_db are those of
    the last character. None if no character was decoded."""
    chars = [e for e in events if e.get("kind") == "char"]
    if not chars:
        return None
    r = {k: None for k in RADIO}
    for k, v in (radio or {}).items():
        if k not in RADIO:
            raise ValueError(f"unknown radio field {k!r}")
        r[k] = v
    if r["config_source"] is None and any(r[k] is not None for k in RADIO - {"config_source"}):
        raise ValueError("radio values need config_source (where they were configured)")
    if segment_id is not None and (isinstance(segment_id, bool) or not isinstance(segment_id, int)):
        raise ValueError("segment_id must be an int or None")
    if isinstance(frames_lost, bool) or not isinstance(frames_lost, int):
        raise ValueError("frames_lost must be an int")
    t0 = chars[0]["t"]
    seg = segment_id
    eid = uuid.uuid5(_NS, f"{source}|{seg}|{utc_start:.3f}|{t0:.3f}")
    ev = {
        "format": FORMAT, "version": VERSION, "event_id": str(eid), "kind": "cw_decode",
        "status": "candidate", "utc_start": _utc(utc_start), "segment_id": seg,
        "origin": {"source": source, "decoder": "borg.ear.cw", "decoder_version": DECODER_VERSION},
        "radio": r,
        "result": {"text": text_of(events), "wpm": chars[-1]["wpm"], "pitch_hz": pitch_hz,
                   "snr_db": chars[-1].get("snr_db"),
                   "chars": [{"text": c["text"], "code": c["code"], "known": c["known"],
                              "offset_s": round(c["t"] - t0, 3),
                              "masked_start": bool(c.get("masked_start")),
                              "uncertain_start": bool(c.get("uncertain_start"))} for c in chars]},
        "quality": {"unknown_chars": sum(not c["known"] for c in chars),
                    # any group of the segment may begin after a crash, not only the first
                    "uncertain_start": any(bool(c.get("uncertain_start")) for c in chars),
                    "masked_marks": sum(bool(c.get("masked_start")) for c in chars),
                    "frames_lost": frames_lost,
                    "carriers": sum(e.get("kind") == "carrier" for e in events)},
    }
    problems = validate(ev)
    if problems:
        raise ValueError("; ".join(problems))
    return ev


def _num(x, lo=None, hi=None, integer=False):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        return False
    if integer and not isinstance(x, int):
        return False
    return (lo is None or x >= lo) and (hi is None or x <= hi)


def validate(ev) -> list[str]:
    """Problems with an event (empty list: valid). Mirrors the JSON schema."""
    if not isinstance(ev, dict):
        return ["event must be an object"]
    p = []
    if set(ev) != TOP:
        p.append(f"fields must be exactly {sorted(TOP)}")
        return p
    if ev["format"] != FORMAT or ev["version"] != VERSION:
        p.append("format/version must be borg.rx-decode-event / 1")
    if ev["kind"] != "cw_decode":
        p.append("kind must be cw_decode")
    if ev["status"] != "candidate":
        p.append("status must be candidate: a decode is never an identification")
    try:
        ok = isinstance(ev["event_id"], str) and str(uuid.UUID(ev["event_id"])) == ev["event_id"]
    except ValueError:
        ok = False
    if not ok:
        p.append("event_id must be a UUID in canonical form")
    ok = isinstance(ev["utc_start"], str) and bool(_UTC.match(ev["utc_start"]))
    if ok:
        try:
            datetime.fromisoformat(ev["utc_start"].replace("Z", "+00:00"))
        except ValueError:
            ok = False
    if not ok:
        p.append("utc_start must be UTC ISO 8601 (YYYY-MM-DDTHH:MM:SS[.fff]Z)")
    if ev["segment_id"] is not None and not _num(ev["segment_id"], 0, integer=True):
        p.append("segment_id must be an int >= 0 or null")
    o = ev["origin"]
    if not (isinstance(o, dict) and set(o) == ORIGIN and all(isinstance(o[k], str) and o[k] for k in ORIGIN)):
        p.append(f"origin must have non-empty strings {sorted(ORIGIN)}")
    r = ev["radio"]
    if not (isinstance(r, dict) and set(r) == RADIO):
        p.append(f"radio must have exactly {sorted(RADIO)}")
    else:
        for k in ("radio_id", "channel_id", "mode", "config_source"):
            if r[k] is not None and not (isinstance(r[k], str) and r[k]):
                p.append(f"radio.{k} must be a non-empty string or null")
        if r["frequency_hz"] is not None and not _num(r["frequency_hz"], 1, integer=True):
            p.append("radio.frequency_hz must be an int > 0 or null")
        if r["config_source"] is None and any(r[k] is not None for k in RADIO - {"config_source"}):
            p.append("radio values need config_source")
    res = ev["result"]
    if not (isinstance(res, dict) and set(res) == RESULT):
        p.append(f"result must have exactly {sorted(RESULT)}")
    else:
        if not isinstance(res["text"], str):
            p.append("result.text must be a string")
        if not (_num(res["wpm"]) and res["wpm"] > 0):     # measured: no upper bound
            p.append("result.wpm must be a number > 0")
        for k in ("pitch_hz", "snr_db"):
            if res[k] is not None and not _num(res[k]):
                p.append(f"result.{k} must be a number or null")
        chars = res["chars"]
        if not (isinstance(chars, list) and chars):
            p.append("result.chars must be a non-empty list")
        else:
            for i, c in enumerate(chars):
                if not (isinstance(c, dict) and set(c) == CHAR and isinstance(c["text"], str)
                        and isinstance(c["code"], str) and set(c["code"]) <= {".", "-"} and c["code"]
                        and all(isinstance(c[k], bool) for k in ("known", "masked_start", "uncertain_start"))
                        and _num(c["offset_s"], 0)):
                    p.append(f"result.chars[{i}] is malformed")
    q = ev["quality"]
    if not (isinstance(q, dict) and set(q) == QUALITY):
        p.append(f"quality must have exactly {sorted(QUALITY)}")
    else:
        if not isinstance(q["uncertain_start"], bool):
            p.append("quality.uncertain_start must be true or false")
        for k in ("unknown_chars", "masked_marks", "frames_lost", "carriers"):
            if not _num(q[k], 0, integer=True):
                p.append(f"quality.{k} must be an int >= 0")
    return p
