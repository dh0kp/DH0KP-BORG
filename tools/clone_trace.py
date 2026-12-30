#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Decode a clone edge trace (firmware 0.7.6, #246) from node output.

    timeout 60 python3 tools/node_listen.py --seconds 50 > trace.txt   # meanwhile: Kennung lesen
    python3 tools/clone_trace.py trace.txt            # or: ... | python3 tools/clone_trace.py -

Prints both directions as UART 8N1 bytes, the gaps between request bytes, the first answer
latency and the first step of the CHIRP sequence that is not met. --json for the raw report.
Reads text only; talks to no device. Exit 0 with a trace, 2 without.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg import clone_trace as ct  # noqa: E402

UV5R_291 = bytes.fromhex("50bbff20120725")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file", help="node output with 'BORG CLONE edges' lines, - for stdin")
    ap.add_argument("--expect", default=UV5R_291.hex(), help="expected request start (hex)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    text = sys.stdin.read() if a.file == "-" else pathlib.Path(a.file).read_text(errors="replace")
    try:
        tr = ct.parse(text)
    except ct.TraceError as e:
        print(f"clone_trace: {e}", file=sys.stderr)
        return 2
    r = ct.report(tr, bytes.fromhex(a.expect) if a.expect else None)
    if a.json:
        print(json.dumps(r, indent=1))
        return 0
    print(f"Flanken: {r['edges']}  Überlauf: {'ja' if r['ovf'] else 'nein'}"
          f"  fehlende Teile: {r['missing_parts'] or '-'}")
    print(f"BLAU  (zum Funkgerät): {r['request'] or '-'}  Rahmen ok: {r['request_framing_ok']}")
    print(f"      Lücken µs: {r['gaps_us']}")
    print(f"BRAUN (vom Funkgerät): {r['answer'] or '-'}  Rahmen ok: {r['answer_framing_ok']}")
    print(f"Antwortlatenz µs: {r['latency_us'] if r['latency_us'] is not None else '-'}")
    print(f"Erste offene Stelle: {r['stops_at'] or 'keine (ACK gesehen)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
