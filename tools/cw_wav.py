#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CW to and from WAV files, the first acceptance of CW encoding (#20).

    python3 tools/cw_wav.py encode "CQ DE DB0XX" out.wav [--wpm 20] [--effective-wpm 12]
                                  [--pitch 700] [--rate 16000] [--level 0.5] [--ramp-ms 5] [--force]
    python3 tools/cw_wav.py decode in.wav [--json]

Files only. This tool opens no audio device and has no PTT, VOX, CAT or keying path:
it refuses paths under /dev, /proc and /sys and anything that is not a regular file.
Files are opened without following a final symlink and checked on the open handle, a
new file is always created fresh (an existing one is replaced only with --force, and
atomically), and decode refuses files larger than MAX_BYTES at open. Symlinks in the
directories before the file name are followed; /dev, /proc and /sys are checked on the
resolved path, a small window that is acceptable for a local tool.
The tone is audible Morse on audio (MCW, as on FM), not A1A keyed HF CW. Decoded text
is a candidate, not confirmed. Stage A.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import stat
import struct
import sys
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.academy import morse  # noqa: E402
from borg.ear.cw import CwDecoder, text_of  # noqa: E402

LEAD_MS, TAIL_MS = 300, 600
MAX_BYTES = 32 * 1024 * 1024          # about 17 min at 16 kHz; decode refuses larger files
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


def _check_target(p: pathlib.Path, force: bool) -> None:
    if os.path.lexists(p):
        if not force:
            raise PathRefused(f"refused: {p} exists (use --force to replace it)")
        if not stat.S_ISREG(os.lstat(p).st_mode):
            raise PathRefused(f"refused: {p} is not a regular file")


def _open_new(p: pathlib.Path):
    """A freshly created regular file: O_CREAT|O_EXCL|O_NOFOLLOW never opens anything that
    exists, so neither a device nor a symlink swapped in after the check."""
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        raise PathRefused(f"refused: {p} appeared while writing") from None
    return os.fdopen(fd, "wb")


def _write_wav(p: pathlib.Path, force: bool, rate: int, pcm: bytes) -> None:
    """Write into a new temporary file next to p, then put it in place: an existing
    file is either kept or replaced whole, never lost when writing fails.

    Without force the file goes in with os.link, which fails if anything exists at p,
    so nothing is ever overwritten, not even a file that appeared meanwhile. With force
    os.replace swaps it in atomically. The temporary name has a random part, and only a
    temporary file this call created is removed."""
    _check_target(p, force)
    tmp, made = None, False
    try:
        for _ in range(8):
            tmp = p.with_name(f".{p.name}.{os.getpid()}.{os.urandom(6).hex()}.tmp")
            try:
                f = _open_new(tmp)
            except PathRefused:
                continue                     # that name exists: not ours, try another
            made = True
            break
        if not made:
            raise PathRefused(f"refused: no free temporary name next to {p}")
        with f, wave.open(f, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        if force:
            _check_target(p, force)          # again: still a regular file or nothing
            os.replace(tmp, p)
        else:
            try:
                os.link(tmp, p)              # fails if p exists: never overwrites
            except FileExistsError:
                raise PathRefused(f"refused: {p} appeared while writing") from None
    finally:
        if made and os.path.lexists(tmp):
            os.unlink(tmp)


def _open_existing(p: pathlib.Path):
    """Open for reading without following a final symlink and without blocking on a FIFO,
    then check the open handle: a regular file of at most MAX_BYTES."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise PathRefused(f"refused: cannot open {p} ({type(e).__name__})") from None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise PathRefused(f"refused: {p} is not a regular file")
    if st.st_size > MAX_BYTES:
        os.close(fd)
        raise PathRefused(f"refused: {p} is larger than {MAX_BYTES} bytes")
    return os.fdopen(fd, "rb")


def encode(text: str, path, *, wpm=20.0, effective_wpm=None, pitch=700.0, rate=16000,
           level=0.5, ramp_ms=5.0, force=False) -> dict:
    """Write text as an MCW tone to a mono PCM16 WAV file; returns what was written."""
    p = _safe_path(path, for_write=True)
    plan = ([(False, LEAD_MS)] + morse.keying_plan(text, morse.Timing(wpm, effective_wpm))
            + [(False, TAIL_MS)])
    pcm = morse.tone_pcm16(plan, rate, pitch, level, ramp_ms)
    _write_wav(p, force, rate, pcm)
    return {"path": str(p), "text": text.upper(), "code": morse.encode(text), "wpm": wpm,
            "effective_wpm": effective_wpm, "pitch_hz": pitch, "rate": rate,
            "seconds": round(len(pcm) / 2 / rate, 3)}


def decode(path, chunk_ms=20) -> dict:
    """Decode a mono PCM16 WAV file (8 or 16 kHz) with the BORG CW decoder."""
    p = _safe_path(path, for_write=False)
    try:
        with _open_existing(p) as f, wave.open(f, "rb") as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2:
                raise ValueError("needs mono PCM16")
            rate = w.getframerate()
            if rate not in morse.SAMPLE_RATES:
                raise ValueError(f"rate must be one of {morse.SAMPLE_RATES}")
            pcm = w.readframes(w.getnframes())
    except (EOFError, struct.error, wave.Error) as e:
        raise ValueError(f"not a valid WAV file: {p} ({type(e).__name__})") from None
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
    e.add_argument("--force", action="store_true", help="replace an existing file")
    d = sub.add_parser("decode", help="a WAV file to text (candidate)")
    d.add_argument("wav")
    d.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "encode":
            r = encode(a.text, a.out, wpm=a.wpm, effective_wpm=a.effective_wpm, pitch=a.pitch,
                       rate=a.rate, level=a.level, ramp_ms=a.ramp_ms, force=a.force)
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
