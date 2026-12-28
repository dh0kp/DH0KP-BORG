#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CW to and from WAV files, the first acceptance of CW encoding (#20).

    python3 tools/cw_wav.py encode "CQ DE DB0XX" out.wav [--wpm 20] [--effective-wpm 12]
                                  [--pitch 700] [--rate 16000] [--level 0.5] [--ramp-ms 5]
    python3 tools/cw_wav.py decode in.wav [--json]

Files only. This tool opens no audio device and has no PTT, VOX, CAT or keying path:
it refuses paths under /dev, /proc and /sys and anything that is not a regular file.
The tone is audible Morse on audio (MCW, as on FM), not A1A keyed HF CW. Decoded text
is a candidate, not confirmed. Stage A.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.academy import morse  # noqa: E402
from borg.ear.cw import CwDecoder, text_of  # noqa: E402

LEAD_MS, TAIL_MS = 300, 600
_FORBIDDEN = ("/dev", "/proc", "/sys")


class PathRefused(ValueError):
    pass


def _safe_path(path, *, for_write: bool) -> pathlib.Path:
    """A plain file path, never a device: refuse /dev, /proc, /sys and non-regular files."""
    p = pathlib.Path(path)
    real = os.path.realpath(p)
    if any(real == d or real.startswith(d + "/") for d in _FORBIDDEN):
        raise PathRefused(f"refused: {path} is under {'/'.join(real.split('/')[:2])}")
    if p.exists() and not p.is_file():
        raise PathRefused(f"refused: {path} is not a regular file")
    if not for_write and not p.exists():
        raise PathRefused(f"no such file: {path}")
    if p.suffix.lower() != ".wav":
        raise PathRefused(f"refused: {path} must end in .wav")
    return p


def encode(text: str, path, *, wpm=20.0, effective_wpm=None, pitch=700.0, rate=16000,
           level=0.5, ramp_ms=5.0) -> dict:
    """Write text as an MCW tone to a mono PCM16 WAV file; returns what was written."""
    p = _safe_path(path, for_write=True)
    plan = ([(False, LEAD_MS)] + morse.keying_plan(text, morse.Timing(wpm, effective_wpm))
            + [(False, TAIL_MS)])
    pcm = morse.tone_pcm16(plan, rate, pitch, level, ramp_ms)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return {"path": str(p), "text": text.upper(), "code": morse.encode(text), "wpm": wpm,
            "effective_wpm": effective_wpm, "pitch_hz": pitch, "rate": rate,
            "seconds": round(len(pcm) / 2 / rate, 3)}


def decode(path, chunk_ms=20) -> dict:
    """Decode a mono PCM16 WAV file (8 or 16 kHz) with the BORG CW decoder."""
    p = _safe_path(path, for_write=False)
    with wave.open(str(p), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("needs mono PCM16")
        rate = w.getframerate()
        if rate not in morse.SAMPLE_RATES:
            raise ValueError(f"rate must be one of {morse.SAMPLE_RATES}")
        pcm = w.readframes(w.getnframes())
    d = CwDecoder(rate)
    step = rate * chunk_ms // 1000 * 2
    ev = []
    for i in range(0, len(pcm), step):
        ev += d.feed(i / 2 / rate, pcm[i:i + step])
    ev += d.flush()
    chars = [e for e in ev if e["kind"] == "char"]
    return {"path": str(p), "text": text_of(ev), "status": "candidate",
            "pitch_hz": d.pitch_hz, "unknown": sum(1 for c in chars if not c["known"]),
            "wpm": round(chars[0]["wpm"], 1) if chars else None,
            "chars": len(chars)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("encode", help="text to a WAV file (MCW)")
    e.add_argument("text")
    e.add_argument("out")
    e.add_argument("--wpm", type=float, default=20.0)
    e.add_argument("--effective-wpm", type=float, default=None, help="Farnsworth spacing")
    e.add_argument("--pitch", type=float, default=700.0)
    e.add_argument("--rate", type=int, default=16000, choices=morse.SAMPLE_RATES)
    e.add_argument("--level", type=float, default=0.5, help="0..1 of full scale")
    e.add_argument("--ramp-ms", type=float, default=5.0)
    d = sub.add_parser("decode", help="a WAV file to text (candidate)")
    d.add_argument("wav")
    d.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "encode":
            r = encode(a.text, a.out, wpm=a.wpm, effective_wpm=a.effective_wpm, pitch=a.pitch,
                       rate=a.rate, level=a.level, ramp_ms=a.ramp_ms)
            print(f"{r['path']}: {r['text']} ({r['seconds']} s, {r['wpm']} WPM, {r['pitch_hz']} Hz)")
        else:
            r = decode(a.wav)
            print(json.dumps(r) if a.json else f"{r['text']}  (candidate, {r['pitch_hz']} Hz, "
                                               f"{r['wpm']} WPM, unknown {r['unknown']})")
    except (PathRefused, morse.MorseError, ValueError, wave.Error, OSError) as err:
        print(f"cw_wav: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
