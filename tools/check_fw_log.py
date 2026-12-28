#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check a captured UART log of the firmware skeleton against a build profile.

    python3 tools/check_fw_log.py LOG [BUILD_PROFILE_JSON]

Exit 0: the last boot matches board and partition table, the heartbeat runs.
Exit 1: problems (printed). Exit 2: usage or unreadable input. Reads files only.
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import build_profile, fwlog  # noqa: E402
from borg.build_profile import _table_path, load_board  # noqa: E402

DEFAULT = ROOT / "hardware" / "builds" / "borg-node-esp32-classic-ota.json"


def main(argv) -> int:
    if len(argv) not in (1, 2):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    try:
        with open(argv[0], "rb") as f:
            raw = f.read(fwlog.MAX_LOG_BYTES + 1)
        if len(raw) > fwlog.MAX_LOG_BYTES:
            raise ValueError(f"log is larger than {fwlog.MAX_LOG_BYTES} bytes")
        text = raw.decode("utf-8", "replace")
        profile = json.loads(pathlib.Path(argv[1] if len(argv) == 2 else DEFAULT).read_text())
        board, problems = load_board(profile["board_profile"], ROOT)
        path = _table_path(profile["partition_table"], ROOT)
        if path is None:
            raise ValueError("partition_table must be a .csv path inside the repository")
        table = path.read_text()
        ptt = build_profile.ptt_gpio(profile, ROOT) if "pins" in profile else 27
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if problems or board is None:
        print("error: " + "; ".join(problems or ["board profile not found"]), file=sys.stderr)
        return 2
    s = fwlog.summary(text, board, table, ptt)
    print(json.dumps(s, indent=1))
    return 1 if s["problems"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
