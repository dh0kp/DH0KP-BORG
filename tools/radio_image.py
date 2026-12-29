#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Print the channels stored in a UV-5R raw image as JSON, decoded offline by CHIRP (#207).

    python3 tools/radio_image.py IMAGE.img [--model UV-5R]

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
    a = p.parse_args(argv)
    try:
        res = radio_image.decode_file(a.image, model=a.model)
    except (OSError, radio_image.ImageError, radio_image.ChirpMissing) as e:
        print(f"radio_image: {e}", file=sys.stderr)
        return 2
    json.dump(res, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
