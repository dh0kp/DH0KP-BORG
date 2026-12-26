#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI wrapper: validate BORG capability manifests. Logic lives in src/borg/manifest.py."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.manifest import *  # noqa: E402,F401,F403  (re-exported for tests and tools)
from borg.manifest import __doc__, main  # noqa: E402,F401

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
