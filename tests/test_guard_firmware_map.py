# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The firmware mapping table in docs/GUARD.md equals the constants in the code (#5)."""

import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import radio_tx  # noqa: E402


def table():
    doc = (ROOT / "docs/GUARD.md").read_text()
    sec = doc[doc.index("## Mapping onto the BORG-01 firmware"):]
    rows = {}
    for m in re.finditer(r"^\| [^|]+ \| [^|]+ \| `([A-Z_]+)` \| ([0-9.]+) (ms|s) \|", sec, re.M):
        rows[m[1]] = (float(m[2]), m[3])
    return rows


class GuardFirmwareMap(unittest.TestCase):
    def setUp(self):
        self.rows = table()
        self.main = (ROOT / "firmware/borg-node/main/main.c").read_text()

    def define(self, name):
        m = re.search(rf"^#define {name} (\d+)\b", self.main, re.M)
        self.assertIsNotNone(m, name)
        return float(m[1])

    def test_node_constants_match(self):
        for name in ("PTT_TICK_MS", "PTT_WATCHDOG_MS", "PTT_MAX_MS", "PTT_NOSIGNAL_MS"):
            self.assertEqual(self.rows[name], (self.define(name), "ms"), name)

    def test_host_constants_match(self):
        for name in ("KEEPALIVE_S", "VOICE_MAX_S", "NO_SIGNAL_S"):
            self.assertEqual(self.rows[name], (float(getattr(radio_tx, name)), "s"), name)

    def test_the_relations_the_table_claims(self):
        r = {k: v[0] / (1000 if v[1] == "ms" else 1) for k, v in self.rows.items()}
        self.assertLessEqual(r["PTT_TICK_MS"], r["PTT_WATCHDOG_MS"] / 4)          # F1
        self.assertLess(r["KEEPALIVE_S"] * 4, r["PTT_WATCHDOG_MS"])
        self.assertLess(r["VOICE_MAX_S"], r["PTT_MAX_MS"])                        # host first
        self.assertLess(r["NO_SIGNAL_S"], r["PTT_NOSIGNAL_MS"])

    def test_the_latches_and_link_release_named_are_in_the_code(self):
        for why in ("watchdog", "max", "nosignal"):
            i = self.main.index(f'ptt_release("{why}", &st.keyed);')
            self.assertIn("st.locked = true;", self.main[i:i + 80], why)
        self.assertIn('ptt_release("link", &st.keyed);', self.main)


if __name__ == "__main__":
    unittest.main()
