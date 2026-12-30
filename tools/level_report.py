#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Report on a level log of rx_monitor --log (#9):

    python3 tools/level_report.py LOG.jsonl [--margin-db 10] [--json]

Quiet level, passages, clipping, gaps and squelch threshold candidates. Offline; the
candidates are a starting point for the operator, not set values.
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.audio import levelreport  # noqa: E402


def text(rep) -> str:
    out = [f"Sekunden: {rep['seconds']} (mit Pegel {rep['seconds_with_level']}), "
           f"Lücken: {len(rep['gaps'])}, Übersteuert: {rep['clipped_seconds']} s, Overruns: {rep['overruns']}"]
    if rep["max_peak_dbfs"] is not None:
        out.append(f"Höchster Spitzenpegel: {rep['max_peak_dbfs']:.1f} dBFS")
    q = rep["quiet"]
    if q:
        out.append(f"Ruhepegel: Median {q['median_dbfs']:.1f} dBFS, Spanne {q['min_dbfs']:.1f} … {q['max_dbfs']:.1f}")
    out.append(f"Durchgänge: {len(rep['passages'])}")
    for p in rep["passages"][:20]:
        out.append(f"  t={p['start_t']:.1f}  {p['seconds']} s  bis {p['max_rms_dbfs']:.1f} dBFS")
    c = rep["candidates"]
    if c:
        out.append(f"Kandidaten (keine festen Werte): close_dbfs {c['close_dbfs']:.1f}, open_dbfs {c['open_dbfs']:.1f}; "
                   f"Abstand Ruhe→Durchgänge {c['separation_db']:.1f} dB")
    for e in rep["errors"]:
        out.append(f"Fehler im Protokoll: {e}")
    out += [f"Hinweis: {n}" for n in rep["notes"]]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("log")
    ap.add_argument("--margin-db", type=float, default=levelreport.MARGIN_DB)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    a = ap.parse_args(argv)
    try:
        with open(a.log, encoding="utf-8", errors="replace") as f:
            recs, bad = levelreport.read(f)
    except OSError as e:
        print(f"level_report: {e}", file=sys.stderr)
        return 2
    rep = levelreport.report(recs, margin_db=a.margin_db)
    rep["bad_lines"] = bad
    print(json.dumps(rep, ensure_ascii=False, indent=1) if a.json else text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
