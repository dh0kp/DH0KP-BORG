#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""DXCC entity hint for callsigns from a local CTY.DAT or CTY.CSV (#31):

    python3 tools/dxcc_hint.py --cty /path/outside/repo/cty.dat CALL [CALL ...]

CTY.DAT: AD1C Country Files, https://www.country-files.com/ (not shipped here).
Prints one line per call; the prefix is a hint, not proof of location.
Stderr names the file's version (=VERyyyymmdd) and sha256.
Exit 0 all found, 1 some unknown, 2 file problem.
"""
import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.logbook.cty import CtyError, CtyTable  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cty", required=True, help="local CTY.DAT or CTY.CSV file (the format is detected), or 'bundled' for data/cty/cty.csv")
    ap.add_argument("calls", nargs="+")
    a = ap.parse_args(argv)
    note = "hint from callsign prefix only, not proof of location"
    try:
        table = CtyTable.load(a.cty)
    except (OSError, CtyError) as e:
        print(f"error: {e}", file=sys.stderr)
        print(note, file=sys.stderr)
        return 2
    print(table.source, file=sys.stderr)
    missing = 0
    for c in a.calls:
        h = table.lookup(c)
        if h is None:
            missing += 1
            print(f"{c}\tunknown")
            continue
        kind = "exact" if h.exact else f"prefix {h.matched}"
        dx = "" if h.entity.dxcc else "\t(not a DXCC entity)"
        print(f"{c}\t{h.entity.name}\t{h.entity.continent}\tCQ {h.cq_zone}\tITU {h.itu_zone}\t{kind}{dx}")
    print(note, file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
