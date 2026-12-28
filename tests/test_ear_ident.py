# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Repeater id match (#20): decode events built from synthetic decoder output."""
import ast
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import ident as I  # noqa: E402
from borg.ear.events import cw_event  # noqa: E402

PROFILE = ROOT / "contracts/station/repeaters.v1.json"
SRC = "contracts/station/repeaters.v1.json"


def event(words, uncertain_first=False, unknown=()):
    """Decoder events for the given words (letters only matter, timing is nominal)."""
    ev, t = [], 0.0
    for w in words.split():
        for k, ch in enumerate(w):
            ev.append({"kind": "char", "t": round(t, 3), "text": ch, "code": "." if ch != "*" else "........",
                       "known": ch != "*", "wpm": 20.0, "snr_db": 30.0,
                       **({"uncertain_start": True} if uncertain_first and not ev else {})})
            t += 0.5
        ev.append({"kind": "word_gap", "t": round(t, 3)})
        t += 0.5
    ev.append({"kind": "pause", "t": round(t, 3), "forced": False, "word_gap": True})
    return cw_event(ev, utc_start=1798455599.58, source="test", segment_id=1)


class IdentTests(unittest.TestCase):
    def setUp(self):
        self.ids = I.expected_from_profile(PROFILE)

    def check(self, words, **kw):
        return I.match(event(words, **kw), self.ids, SRC)

    def test_profile_gives_the_expected_id(self):
        self.assertEqual(self.ids, ["DB0SE"])

    def test_exact_id_is_observed(self):
        r = self.check("DB0SE")
        self.assertEqual((r["state"], r["matched_id"], r["observed_token"], r["basis"]),
                         ("observed", "DB0SE", "DB0SE", "exact"))
        self.assertEqual(r["expected_source"], SRC)

    def test_suffix_after_a_crash_is_only_a_candidate(self):
        # as live at 09:20 and 13:20: the crash swallowed the D
        r = self.check("B0SE", uncertain_first=True)
        self.assertEqual((r["state"], r["matched_id"], r["observed_token"], r["basis"]),
                         ("candidate", "DB0SE", "B0SE", "suffix_after_uncertain_start"))

    def test_suffix_without_uncertain_start_is_not_a_match(self):
        r = self.check("B0SE")
        self.assertEqual(r["state"], "conflict")             # callsign-like, fits nothing
        self.assertIsNone(r["matched_id"])

    def test_lost_element_after_crash_is_a_candidate(self):
        # as live at 11:20: IB0SE; D is -.., I is .. (its dash lost under the crash)
        r = self.check("IB0SE", uncertain_first=True)
        self.assertEqual((r["state"], r["matched_id"], r["basis"]),
                         ("candidate", "DB0SE", "element_lost_after_uncertain_start"))
        self.assertEqual(r["observed_token"], "IB0SE")       # what was read, never the expected id

    def test_wrong_first_letter_stays_a_conflict(self):
        self.assertEqual(self.check("IB0SE")["state"], "conflict")             # no crash
        self.assertEqual(self.check("KB0SE", uncertain_first=True)["state"], "conflict")  # -.- not a suffix of -..

    def test_a_candidate_never_hides_another_callsign(self):
        r = self.check("B0SE DL1ABC", uncertain_first=True)
        self.assertEqual((r["state"], r["other_tokens"]), ("candidate", ["DL1ABC"]))
        r = self.check("DB0SE DE DL1ABC")
        self.assertEqual((r["state"], r["other_tokens"]), ("observed", ["DL1ABC"]))

    def test_portable_and_mobile_calls_are_never_hidden(self):
        r = self.check("B0SE DL1ABC/P", uncertain_first=True)
        self.assertEqual((r["state"], r["other_tokens"]), ("candidate", ["DL1ABC/P"]))
        r = self.check("DB0SE DE DL1ABC/M")
        self.assertEqual((r["state"], r["other_tokens"]), ("observed", ["DL1ABC/M"]))
        r = self.check("DL1ABC/P")
        self.assertEqual((r["state"], r["observed_token"]), ("conflict", "DL1ABC/P"))
        self.assertEqual(self.check("PA/DL1ABC")["state"], "conflict")

    def test_unknown_character_words_are_listed(self):
        r = self.check("DB0SE DL*ABC")
        self.assertEqual((r["state"], r["other_tokens"], r["uncertain_words"]), ("observed", [], ["DL*ABC"]))
        self.assertEqual(self.check("DB*SE")["uncertain_words"], [])     # that one fits DB0SE

    def test_a_report_is_not_a_callsign(self):
        self.assertEqual(self.check("5NN 599")["state"], "unknown")

    def test_malformed_event_is_refused(self):
        e = event("DB0SE")
        del e["quality"]
        with self.assertRaises(ValueError):
            I.match(e, self.ids, SRC)

    def test_one_unknown_character_is_a_candidate(self):
        r = self.check("DB*SE")
        self.assertEqual((r["state"], r["basis"]), ("candidate", "one_unknown_char"))

    def test_other_callsign_is_a_conflict(self):
        r = self.check("DL0ABC")
        self.assertEqual((r["state"], r["observed_token"]), ("conflict", "DL0ABC"))

    def test_speech_like_text_is_unknown(self):
        for words in ("E T E", "TEST", "SE"):
            self.assertEqual(self.check(words)["state"], "unknown", words)

    def test_too_short_suffix_is_not_a_candidate(self):
        self.assertEqual(self.check("SE", uncertain_first=True)["state"], "unknown")

    def test_never_confirmed_and_needs_a_source(self):
        self.assertNotIn("confirmed", I.STATES)
        with self.assertRaises(ValueError):
            I.match(event("DB0SE"), self.ids, "")
        with self.assertRaises(ValueError):
            I.match({"format": "x"}, self.ids, SRC)

    def test_no_side_effect_imports(self):
        tree = ast.parse((ROOT / "src/borg/ear/ident.py").read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "json", "re", "borg.academy.morse", "borg.ear.events"})


if __name__ == "__main__":
    unittest.main()
