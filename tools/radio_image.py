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
    a = p.parse_args(argv)
    try:
        if a.diff and a.bytes:
            old, new = (radio_image.read_file(x) for x in (a.image, a.diff))
            res = {"schema": "borg.radio-image.bytes.v1", "ranges": radio_image.byte_ranges(old, new)}
        elif a.diff:
            res = radio_image.diff(radio_image.decode_file(a.image, model=a.model),
                                   radio_image.decode_file(a.diff, model=a.model))
        else:
            res = radio_image.decode_file(a.image, model=a.model)
    except (OSError, radio_image.ImageError, radio_image.ChirpMissing) as e:
        print(f"radio_image: {e}", file=sys.stderr)
        return 2
    json.dump(res, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
