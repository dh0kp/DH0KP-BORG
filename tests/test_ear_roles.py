# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Structured readings and roles of callsign candidates (#20). Synthetic text only."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import Candidate, candidates  # noqa: E402
from borg.ear import roles  # noqa: E402
from borg.ear.ident import expected_from_profile  # noqa: E402

OWN = ("DH0KP",)
REP = ("DB0SE",)


def one(text):
    (c,) = candidates(text)
    return c


class Readings(unittest.TestCase):
    def test_unambiguous_is_one_reading(self):
        self.assertEqual(roles.readings(one("Delta Lima one Alfa Bravo Charlie stroke Papa")),
                         (("DL1ABC/P",),))

    def test_ambiguous_readings_are_data(self):
        self.assertEqual(roles.readings(one("five nine Delta Lima one Alfa Bravo Charlie")),
                         (("9DL1ABC",), ("DL1ABC",)))
        self.assertEqual(roles.readings(one("Delta Hotel zero Kilo Papa Delta Lima one Alfa Bravo Charlie")),
                         (("DH0KP", "DL1ABC"), ("DH0KPD", "L1ABC")))

    def test_nested_parts_are_expanded(self):
        c = one("Nine Alfa one Alfa Alfa Delta Lima one Alfa Bravo Charlie I")
        r = roles.readings(c)
        self.assertIn(("9A1AA", "DL1ABC"), r)
        self.assertIn(("A1AAD", "L1ABCI"), r)
        self.assertEqual(len(r), 8)
        self.assertEqual(len(set(r)), len(r))
        self.assertTrue(all(all("(" not in x and "|" not in x for x in rd) for rd in r))

    def test_expand_mixed(self):
        c = Candidate(None, 0, 3, 0.1, True, ("A1AA (B1BB | C1CC D1DD) E1EE",))
        self.assertEqual(roles.readings(c), (("A1AA", "B1BB", "E1EE"),
                                             ("A1AA", "C1CC", "D1DD", "E1EE")))

    def test_bad_text_raises_and_role_is_unclear(self):
        for alt in ("(A1AA | B1BB", "A1AA)", "A1AA|B1BB"):
            c = Candidate(None, 0, 1, 0.1, True, (alt,))
            with self.subTest(alt=alt):
                with self.assertRaises(ValueError):
                    roles.readings(c)
                self.assertEqual(roles.role(c, OWN, REP), "unclear")

    def test_no_reading(self):
        c = Candidate(None, 0, 0, 0.1, True, ())
        self.assertEqual(roles.readings(c), ())
        self.assertEqual(roles.role(c, OWN, REP), "unclear")


class Roles(unittest.TestCase):
    def test_lists_decide(self):
        cs = candidates("DB0SE this is DL1ABC for DH0KP")
        self.assertEqual([roles.role(c, OWN, REP) for c in cs], ["repeater", "station", "own"])
        self.assertTrue(all(r in roles.ROLES for r in (roles.role(c, OWN, REP) for c in cs)))

    def test_without_lists_every_call_is_a_station(self):
        self.assertEqual(roles.role(one("DB0SE"), (), ()), "station")

    def test_slash_parts(self):
        self.assertEqual(roles.call_role("DH0KP/P", OWN, REP), "own")
        self.assertEqual(roles.call_role("DL/DH0KP", OWN, REP), "own")
        self.assertEqual(roles.call_role("dl1abc/p", OWN, REP), "station")
        self.assertEqual(roles.call_role("DB0SE", [], ["db0se "]), "repeater")

    def test_ambiguous_with_one_role_keeps_call_none(self):
        c = one("five nine Delta Lima one Alfa Bravo Charlie")
        self.assertEqual(roles.role(c, OWN, REP), "station")
        self.assertIsNone(c.call)

    def test_ambiguous_across_roles_is_unclear(self):
        c = Candidate(None, 0, 4, 0.5, True, ("DH0KP", "9DH0KP"))
        self.assertEqual(roles.role(c, OWN, REP), "unclear")

    def test_two_calls_in_a_reading_is_unclear(self):
        c = one("Delta Hotel zero Kilo Papa Delta Lima one Alfa Bravo Charlie")
        self.assertEqual(roles.role(c, OWN, REP), "unclear")

    def test_profile_ids_fit(self):
        path = ROOT / "contracts/station/repeaters.v1.json"
        if not path.exists():
            self.skipTest("no repeater profile in this checkout")
        ids = expected_from_profile(path)
        self.assertTrue(ids)
        self.assertEqual(roles.call_role(ids[0], OWN, ids), "repeater")

    def test_no_side_effects(self):
        src = (ROOT / "src/borg/ear/roles.py").read_text()
        for bad in ("open(", "import socket", "subprocess", "request_ptt", "frequency"):
            self.assertNotIn(bad, src.split('"""', 2)[2])


if __name__ == "__main__":
    unittest.main()
