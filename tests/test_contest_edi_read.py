# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""EDI reader (#18): round trip export -> parse -> evaluate. Synthetic Q-prefix calls only."""

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from borg.contest import EdiError, Status, evaluate, export_edi, parse_edi  # noqa: E402
from borg.contest.edi import SHADOW_MARK  # noqa: E402
from borg.logbook import Kind  # noqa: E402
from test_contest import IARU, OWN_LOC, contact  # noqa: E402


def sample():
    log = [contact(1, "Q1ALFA", "JO32AA"), contact(2, "Q2BRAVO", "JO40AB", 3),
           contact(3, "Q1ALFA", "JO32AA", 6), contact(4, "Q3CHARLY", "JN58TD", 9, mode="CW", rst_sent="599",
                                                     rst_rcvd="579")]
    return evaluate(log, IARU, own_locator=OWN_LOC)


class RoundTrip(unittest.TestCase):
    def test_export_parse_evaluate_gives_the_same_result(self):
        res = sample()
        text = export_edi(res, IARU, header={"PExch": "", "RName": "Test"})
        header, entries, info = parse_edi(text)
        self.assertTrue(info["shadow"])
        self.assertEqual(info["band"], "2m")
        self.assertEqual(header["PCall"], "Q1TEST")
        self.assertEqual(len(entries), len(res.contacts))
        self.assertTrue(all(e.kind is Kind.QSO_CANDIDATE and e.source == "edi-import" for e in entries))
        again = evaluate(entries, IARU, own_locator=OWN_LOC)
        self.assertEqual([c.status for c in again.contacts], [c.status for c in res.contacts])
        self.assertEqual([c.points for c in again.contacts], [c.points for c in res.contacts])
        self.assertEqual(again.contacts[2].status, Status.DUPE)
        self.assertEqual(entries[3].mode, "CW")
        self.assertEqual(entries[0].extra["STX"], "1")
        self.assertEqual(entries[0].extra["EDI_POINTS"], str(res.contacts[0].points))   # kept, not trusted

    def test_points_in_the_file_are_not_trusted(self):
        text = export_edi(sample(), IARU).replace(";Q2BRAVO;", ";Q2BRAVO;", 1)
        lines = text.split("\r\n")
        i = next(n for n, x in enumerate(lines) if ";Q2BRAVO;" in x)
        f = lines[i].split(";")
        f[10] = "99999"
        lines[i] = ";".join(f)
        _, entries, _ = parse_edi("\r\n".join(lines))
        again = evaluate(entries, IARU, own_locator=OWN_LOC)
        self.assertNotEqual(again.contacts[1].points, 99999)


class Malformed(unittest.TestCase):
    def good(self):
        return export_edi(sample(), IARU)

    def test_errors_name_the_line(self):
        cases = {
            "no header": self.good().replace("[REG1TEST;1]", "[OTHER]"),
            "count": self.good().replace("[QSORecords;4]", "[QSORecords;5]"),
            "fields": self.good().replace(";Q2BRAVO;", ";Q2BRAVO;;", 1),
            "date": self.good().replace("270904;1403", "279904;1403"),
            "section": self.good().replace("[Remarks]", "[Junk]"),
            "twice": self.good().replace("TDate=", "PCall=X\r\nTDate=", 1).replace("PCall=Q1TEST", "PCall=Q1TEST\r\nPCall=Q1TEST"),
            "no records": self.good().split("[QSORecords")[0],
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(EdiError):
                parse_edi(text)
        with self.assertRaises(EdiError):
            parse_edi(None)

    def test_unknown_pband_is_reported_not_guessed(self):
        text = self.good().replace("PBand=144 MHz", "PBand=10 GHz")
        _, entries, info = parse_edi(text)
        self.assertIsNone(info["band"])
        self.assertIn("not mapped", info["notes"][0])
        self.assertTrue(all("BAND" not in e.extra for e in entries))
        res = evaluate(entries, IARU, own_locator=OWN_LOC)
        self.assertTrue(all(c.status is Status.OUT_OF_PROFILE for c in res.contacts))

    def test_a_submission_style_file_is_not_shadow(self):
        text = self.good().replace(SHADOW_MARK + " ", "").replace(SHADOW_MARK + "\r\n", "")
        self.assertFalse(parse_edi(text)[2]["shadow"])


if __name__ == "__main__":
    unittest.main()
