# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Convert selected offline CO601 DMM readings to JSON Lines. See hardware/co601.md."""
import argparse
import csv
from datetime import datetime
import json
import math
import re
import sys


def readings(stream, mode, columns=("time", "value", "unit"), delimiter=",", decimal="."):
    rows = csv.reader(stream, delimiter=delimiter, strict=True)
    header = next(rows, [])
    if header:
        header[0] = header[0].lstrip("\ufeff")
    if len(set(header)) != len(header) or len(set(columns)) != 3:
        raise ValueError("ambiguous columns")
    indices = [header.index(name) for name in columns]
    pattern = r"[+-]?[0-9]+(?:" + re.escape(decimal) + r"[0-9]+)?"
    if mode not in ("AC", "DC"):
        raise ValueError("select AC or DC")
    count = 0
    for row in rows:
        if len(row) != len(header):
            raise ValueError(f"wrong field count at line {rows.line_num}")
        stamp, raw, unit = (row[i].strip() for i in indices)
        when = datetime.fromisoformat(stamp.removesuffix("Z") + ("+00:00" if stamp.endswith("Z") else ""))
        if when.tzinfo is None or not re.fullmatch(pattern, raw):
            raise ValueError(f"missing timezone or invalid reading at line {rows.line_num}")
        if unit not in ("V", "mV", "A", "mA"):
            raise ValueError(f"unsupported unit at line {rows.line_num}")
        value = float(raw.replace(decimal, ".")) / (1000 if unit.startswith("m") else 1)
        if not math.isfinite(value):
            raise ValueError("nonfinite reading")
        count += 1
        yield {"schema": "co601.offline.v1", "device": "BORG-LAB-01", "live": False,
               "time": when.isoformat(), "mode": mode, "value": value, "unit": unit[-1]}
    if not count:
        raise ValueError("no measurements")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=["AC", "DC"])
    parser.add_argument("--delimiter", choices=[",", ";"], default=",")
    parser.add_argument("--decimal", choices=[".", ","], default=".")
    for key in ("time", "value", "unit"):
        parser.add_argument("--" + key, default=key)
    args = parser.parse_args()
    try:
        for record in readings(sys.stdin, args.mode, (args.time, args.value, args.unit),
                               args.delimiter, args.decimal):
            print(json.dumps(record, allow_nan=False))
    except (ValueError, csv.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
