#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Print the channels stored in a UV-5R raw image as JSON, decoded offline by CHIRP (#207).

    python3 tools/radio_image.py IMAGE.img [--model UV-5R]
    python3 tools/radio_image.py OLD.img --diff NEW.img [--bytes]

Reads the file only; no radio, no serial port, no network. The output is configuration
(stored memories), not the radio's live state. Needs the pinned CHIRP (see docs/UPSTREAM.md).
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg import radio_image  # noqa: E402


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("image", type=pathlib.Path)
    p.add_argument("--model", help="CHIRP model name if the firmware string is not recognised")
    p.add_argument("--diff", type=pathlib.Path, metavar="NEW", help="compare with a second image")
    p.add_argument("--bytes", action="store_true", help="with --diff: changed byte ranges only (no CHIRP)")
    p.add_argument("--magic", help="clone magic the radio answered (hex), narrows an ambiguous model (#252)")
    p.add_argument("--candidates", action="store_true", help="list every CHIRP model that fits the image")
    p.add_argument("--sequence", nargs="+", type=pathlib.Path, metavar="NEXT",
                   help="later images in read order: each step against the one before, bit by bit (#252)")
    a = p.parse_args(argv)
    if a.sequence and (a.diff or a.candidates or a.magic or a.model):
        print("radio_image: --sequence compares bytes only, without other options", file=sys.stderr)
        return 2
    if a.sequence:
        try:
            files = [a.image, *a.sequence]
            res = radio_image.sequence([(f.name, radio_image.read_file(f)) for f in files])
        except (OSError, radio_image.ImageError) as e:
            print(f"radio_image: {e}", file=sys.stderr)
            return 2
        json.dump(res, sys.stdout, indent=1)
        print()
        return 0
    if a.candidates and a.diff:
        print("radio_image: --candidates takes one image, not --diff", file=sys.stderr)
        return 2
    if a.magic and a.bytes:
        print("radio_image: --magic has no effect with --bytes (no model is used)", file=sys.stderr)
        return 2
    try:
        magic = bytes.fromhex(a.magic) if a.magic else None
    except ValueError:
        print("radio_image: --magic must be hex", file=sys.stderr)
        return 2
    try:
        if a.candidates:
            data = radio_image.read_file(a.image)
            radio_image.check_image(data)
            res = {"schema": "borg.radio-image.candidates.v1",
                   "candidates": [{k: v for k, v in c.items() if k != "cls"}
                                  for c in radio_image.candidates(data, magic=magic)]}
        elif a.diff and a.bytes:
            old, new = (radio_image.read_file(x) for x in (a.image, a.diff))
            res = {"schema": "borg.radio-image.bytes.v1", "ranges": radio_image.byte_ranges(old, new)}
        elif a.diff:
            res = radio_image.diff(radio_image.decode_file(a.image, model=a.model, magic=magic),
                                   radio_image.decode_file(a.diff, model=a.model, magic=magic))
        else:
            res = radio_image.decode_file(a.image, model=a.model, magic=magic)
    except (OSError, radio_image.ImageError, radio_image.ChirpMissing) as e:
        print(f"radio_image: {e}", file=sys.stderr)
        return 2
    json.dump(res, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
