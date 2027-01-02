#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RSSI slope demodulation offline (#358): simulate, demodulate, sweep.

    python3 tools/rssi_slope.py simulate OUT.txt --offset-hz -5000 [--tone-hz 1000 | --carrier]
                                [--seconds 1] [--rate 12000] [--bw-hz 11700] [--deviation-hz 2500]
                                [--level-dbm -60] [--noise-db 0.5] [--jitter-us 5] [--drop-rate 0]
                                [--seed 1] [--force]
    python3 tools/rssi_slope.py demod CAPTURE.txt [--wav OUT.wav] [--rate 8000] [--tone-hz 1000]
                                [--deemphasis-us 750] [--invert] [--force]
    python3 tools/rssi_slope.py sweep CAPTURE.txt ...   (each with '# offset_hz=...' metadata)

Files only (format borg.rssi-capture v1, see borg.ear.rssi_slope). The tool opens no
serial port, USB device or radio, and has no TX path: it refuses paths under /dev,
/proc and /sys. A file is created fresh; an existing one is replaced only with
--force. Output is JSON on stdout. Stage A: a simulation is no bench evidence.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import statistics
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.ear import rssi_slope as rs  # noqa: E402

_REFUSED = ("/dev", "/proc", "/sys")


def _path(p: str, *, out: bool = False, force: bool = False) -> pathlib.Path:
    path = pathlib.Path(p)
    real = path.resolve()
    if any(str(real) == r or str(real).startswith(r + "/") for r in _REFUSED):
        raise SystemExit(f"error: {p}: paths under /dev, /proc and /sys are refused")
    if out:
        if path.exists() and not force:
            raise SystemExit(f"error: {p} exists; use --force to replace it")
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SystemExit(f"error: {p}: not a regular file")
    elif not path.is_file() or path.is_symlink():
        raise SystemExit(f"error: {p}: not a regular file")
    return path


def _tmp(out: pathlib.Path) -> pathlib.Path:
    """A fresh temporary file next to ``out`` (random name, created exclusively)."""
    fd, name = tempfile.mkstemp(prefix="." + out.name + ".", suffix=".part", dir=out.parent or ".")
    os.close(fd)
    return pathlib.Path(name)


def _simulate(a) -> dict:
    out = _path(a.out, out=True, force=a.force)
    cap = rs.simulate(seconds=a.seconds, rate=a.rate, carrier_offset_hz=a.offset_hz, bw_hz=a.bw_hz,
                      tone_hz=None if a.carrier else a.tone_hz, deviation_hz=a.deviation_hz,
                      level_dbm=a.level_dbm, noise_db=a.noise_db, jitter_us=a.jitter_us,
                      drop_rate=a.drop_rate, seed=a.seed)
    tmp = _tmp(out)
    try:
        rs.write_capture(cap, tmp)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return {"written": str(out), "samples": len(cap.raw), "source": "simulation",
            "note": "simulated data, no bench evidence"}


def _demod(a) -> dict:
    cap = rs.read_capture(_path(a.capture))
    x, rep = rs.demodulate(cap, a.rate, deemphasis_us=a.deemphasis_us, invert=a.invert)
    if a.tone_hz:
        rep["tone_hz"] = a.tone_hz
        rep["tone_snr_db"] = round(rs.tone_snr_db(x, a.rate, a.tone_hz), 1)
    if a.wav:
        out = _path(a.wav, out=True, force=a.force)
        tmp = _tmp(out)
        try:
            rep["wav"] = rs.to_wav8(x, a.rate, tmp)
            os.replace(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
        rep["wav"]["path"] = str(out)
    rep["source"] = cap.meta.get("source", "unknown")
    return rep


def _sweep(a) -> dict:
    pts = []
    for p in a.captures:
        cap = rs.read_capture(_path(p))
        if "offset_hz" not in cap.meta:
            raise SystemExit(f"error: {p}: no '# offset_hz=' metadata")
        pts.append((float(cap.meta["offset_hz"]), statistics.fmean(cap.dbm())))
    res = rs.sweep_flank(pts)
    res["points"] = [{"offset_hz": f, "mean_dbm": round(v, 2)} for f, v in sorted(pts)]
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("simulate")
    s.add_argument("out")
    s.add_argument("--offset-hz", type=float, required=True)
    g = s.add_mutually_exclusive_group()
    g.add_argument("--tone-hz", type=float, default=1000.0)
    g.add_argument("--carrier", action="store_true", help="unmodulated carrier")
    for name, default in (("seconds", 1.0), ("rate", 12000.0), ("bw-hz", 11700.0),
                          ("deviation-hz", 2500.0), ("level-dbm", -60.0), ("noise-db", 0.5),
                          ("jitter-us", 5.0), ("drop-rate", 0.0)):
        s.add_argument("--" + name, type=float, default=default)
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--force", action="store_true")
    d = sub.add_parser("demod")
    d.add_argument("capture")
    d.add_argument("--wav")
    d.add_argument("--rate", type=float, default=8000.0)
    d.add_argument("--tone-hz", type=float)
    d.add_argument("--deemphasis-us", type=float)
    d.add_argument("--invert", action="store_true", help="upper flank: flip the polarity")
    d.add_argument("--force", action="store_true")
    w = sub.add_parser("sweep")
    w.add_argument("captures", nargs="+")
    a = ap.parse_args(argv)
    try:
        res = {"simulate": _simulate, "demod": _demod, "sweep": _sweep}[a.cmd](a)
    except (rs.CaptureError, ValueError, OSError, UnicodeDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
