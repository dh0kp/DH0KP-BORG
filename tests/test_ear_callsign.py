# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign candidates from synthetic transcripts (#20). No audio, no ASR."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from borg.academy.phonetic import spell_callsign  # noqa: E402
from borg.ear import Candidate, candidates  # noqa: E402


def calls(text):
    return [c.call for c in candidates(text)]


class CandidateTests(unittest.TestCase):
    def test_spelled_callsign_in_sentence(self):
        c = candidates("CQ CQ this is Delta Lima one Alfa Bravo Charlie")
        self.assertEqual(c, [Candidate("DL1ABC", 4, 9, 1.0)])

    def test_round_trip_with_academy_spelling(self):
        for call in ("DL1ABC", "G4KLM", "VK2ABC", "OE3XYZ/P"):
            for icao in (False, True):
                with self.subTest(call=call, icao=icao):
                    self.assertEqual(calls(spell_callsign(call, icao)), [call])
        # A leading digit could also be a number spoken before the callsign: both
        # readings, never one guessed.
        for call, other in (("9A1AA", "A1AA"), ("2E0XYZ", "E0XYZ")):
            with self.subTest(call=call):
                c = candidates(spell_callsign(call))
                self.assertEqual([(x.call, x.alternatives) for x in c],
                                 [(None, (call, other))])

    def test_variants_german_digits_bare_letters_tokens(self):
        self.assertEqual(calls("Delta Lima zwo X-ray Yankee Zulu stroke portable"),
                         ["DL2XYZ/P"])
        self.assertEqual(calls("delta lima drei alpha juliet xray"), ["DL3AJX"])
        self.assertEqual(calls("Delta Lima fünf Whisky Whiskey Xray mobile"), ["DL5WWX/M"])
        d = candidates("d l one a b c")
        self.assertEqual([x.call for x in d], ["DL1ABC"])
        self.assertEqual(d[0].confidence, 0.7)             # bare letters rank lower
        t = candidates("thanks DL1ABC, 73")
        self.assertEqual([(x.call, x.first_word, x.confidence) for x in t],
                         [("DL1ABC", 1, 0.9)])

    def test_report_digits_before_callsign_are_ambiguous_not_guessed(self):
        c = candidates("you are five nine Delta Lima one Alfa Bravo Charlie")
        self.assertEqual(len(c), 1)
        self.assertTrue(c[0].ambiguous)
        self.assertIsNone(c[0].call)              # no reading to take by accident
        self.assertEqual(c[0].alternatives, ("9DL1ABC", "DL1ABC"))
        self.assertEqual(c[0].confidence, 0.5)
        self.assertEqual(candidates("five nine Nine Alfa one Alfa Alfa")[0].alternatives,
                         ("9A1AA", "A1AA"))
        # with a word in between there is nothing to decide
        self.assertEqual(candidates("five nine from Delta Lima one Alfa Bravo Charlie"),
                         [Candidate("DL1ABC", 3, 8, 1.0)])

    def test_letters_after_a_callsign_are_ambiguous_not_guessed(self):
        # review of #86: two callsigns back to back, without a word between them
        c = candidates("Delta Lima one Alfa Bravo Charlie Delta Lima two X-ray Yankee Zulu")
        self.assertEqual([(x.call, x.alternatives) for x in c],
                         [(None, ("DL1ABC DL2XYZ", "DL1ABCD L2XYZ"))])
        # suffix longer than four letters: no letter silently dropped
        c = candidates("Delta Lima one Alfa Bravo Charlie Delta Echo")
        self.assertEqual(len(c), 1)
        self.assertIsNone(c[0].call)
        self.assertTrue(c[0].ambiguous)
        self.assertEqual(c[0].last_word, 6)
        # a letter before it that cannot start a callsign
        c = candidates("Kilo Delta Lima one Alfa Bravo Charlie")
        self.assertEqual([(x.call, x.alternatives, x.confidence) for x in c],
                         [(None, ("DL1ABC",), 0.5)])      # K left out: never certain

    def test_letter_before_a_callsign_that_starts_with_a_digit(self):
        # second review of #86: these used to give M9A, KK9A and G2E as certain
        c = candidates("this is Mike Nine Alfa one Alfa Alfa")
        self.assertEqual([(x.call, x.alternatives) for x in c], [(None, ("9A1AA", "A1AA"))])
        c = candidates("Kilo Kilo Nine Alfa one Alfa Alfa")
        self.assertIsNone(c[0].call)
        self.assertIn("9A1AA", c[0].alternatives)
        c = candidates("Golf two Echo zero X-ray Yankee Zulu")
        self.assertEqual([(x.call, x.alternatives) for x in c], [(None, ("2E0XYZ", "E0XYZ"))])

    def test_long_runs_stay_bounded(self):
        # third review of #86: a recursive parser hit the recursion limit at ~1000
        # symbols; ASR can repeat a word that often.
        import time
        for text in (" ".join(["Alfa"] * 40 + ["one"] * 40), " ".join(["one"] * 3000),
                     " ".join(["Alfa", "one"] * 1500), " ".join(["Alfa"] * 3000)):
            with self.subTest(n=len(text.split())):
                t = time.monotonic()
                candidates(text)                    # must not raise
                self.assertLess(time.monotonic() - t, 2.0)
        self.assertEqual(candidates(" ".join(["one"] * 3000)), [])
        # longest run still read: a report, a callsign with suffix and a serial
        text = "five nine " * 2 + "Delta Lima one Alfa Bravo Charlie stroke portable" \
            + " one two three" * 10
        from borg.ear.callsign import _MAX_RUN, _symbols
        symbols = sum(len(_symbols(w)[0]) for w in text.split()) - 1
        self.assertEqual(symbols, 42)            # "stroke portable" gives "/P", not "//P"
        self.assertLessEqual(symbols, _MAX_RUN)
        self.assertIn("DL1ABC/P", [a for c in candidates(text) for a in c.alternatives])
        # the limit counts the run with its edge word: "a" + 48 symbols = 49, not read
        block = "Delta Lima one Alfa Bravo Charlie five nine"
        self.assertTrue(candidates(" ".join([block] * 6)))              # 48: read
        self.assertEqual(candidates("a " + " ".join([block] * 6)), [])  # 49: not read
        repeated = " ".join(["Delta Lima one Alfa Bravo Charlie"] * 10)
        self.assertEqual(candidates(repeated), [])          # 60 symbols: not read

    def test_too_many_readings_gives_nothing_rather_than_a_false_certainty(self):
        # fourth review of #86: 9 x "9A1AA" has 2^9 = 512 readings; the cut at 256
        # used to drop the filler readings and report 9A1AA as certain.
        text = " ".join(["Nine Alfa one Alfa Alfa"] * 9)
        self.assertLessEqual(len(text.split()), 48)
        self.assertEqual(candidates(text), [])
        c = candidates(" ".join(["Nine Alfa one Alfa Alfa"] * 3))     # 8 readings
        self.assertTrue(c and all(x.call is None for x in c))
        for bad in (5, None, {"Delta": 1.0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                candidates(bad)

    def test_word_index_counts_split_list_items(self):
        c = candidates([("CQ", 1.0), ("Delta Lima", 0.9), ("one Alfa Bravo Charlie", 1.0)])
        self.assertEqual([(x.call, x.first_word, x.last_word) for x in c], [("DL1ABC", 1, 6)])

    def test_punctuation_and_english_words_i_and_a(self):
        # The edge word is dropped silently only where it fits no reading at all.
        for text in ("Delta Lima one Alfa Bravo Charlie, I copy you",
                     "this is a Delta Lima one Alfa Bravo Charlie",
                     "I am Delta Lima one Alfa Bravo Charlie",
                     "Delta Lima one Alfa Bravo Charlie. Delta Echo"):
            with self.subTest(text=text):
                self.assertEqual(calls(text), ["DL1ABC"])
        # fifth review of #86: where it could belong to the callsign, both readings
        for text, alts in (("Delta Lima one Alfa Bravo Charlie I copy you",
                            ("DL1ABC", "DL1ABCI")),
                           ("D L 1 B C A", ("DL1BC", "DL1BCA")),
                           ("this is a d one a b c", ("D1ABC", "AD1ABC"))):
            with self.subTest(text=text):
                self.assertEqual([(x.call, x.alternatives) for x in candidates(text)],
                                 [(None, alts)])
        # sixth review of #86: edge words at both ends, every combination is read
        self.assertEqual(
            [(x.call, x.alternatives) for x in
             candidates("this is a Delta Lima one Alfa Bravo Charlie I copy")],
            [(None, ("DL1ABC", "DL1ABCI"))])
        c = candidates("a d one a b c I")
        self.assertIsNone(c[0].call)
        self.assertEqual(set(c[0].alternatives), {"D1ABC", "D1ABCI", "AD1ABC", "AD1ABCI"})
        self.assertEqual((c[0].first_word, c[0].last_word), (0, 6))
        # two groups in one run with an edge word: one ambiguous candidate over the run
        c = candidates("Delta Lima one Alfa Bravo Charlie five nine Oscar Kilo two Delta X-ray I")
        self.assertEqual(len(c), 1)
        self.assertIsNone(c[0].call)
        self.assertTrue(any("OK2DXI" in a for a in c[0].alternatives))
        self.assertTrue(any("DL1ABC" in a for a in c[0].alternatives))
        self.assertEqual(calls("Delta Lima one Alfa Bravo Charlie, Oscar Kilo two Delta X-ray"),
                         ["DL1ABC", "OK2DX"])
        self.assertEqual(calls("d l one a b c"), ["DL1ABC"])   # 'a' inside a run is a letter
        # review notes on #86: a callsign that exists only with the edge word kept is
        # ambiguous (the word may be just a word); merged readings stay per run
        for text, call in (("I four Kilo Lima Mike", "I4KLM"), ("a one Bravo Charlie", "A1BC")):
            with self.subTest(text=text):
                c = candidates(text)
                self.assertEqual([(x.call, x.alternatives) for x in c], [(None, (call,))])
                self.assertLess(c[0].confidence, 0.7)
        c = candidates("this is a Delta Lima one Alfa Bravo Charlie I copy")
        self.assertEqual(c[0].confidence, 0.35)    # bare "I" (0.7) in one reading, / 2
        c = candidates("Delta Lima one Alfa Bravo Charlie Delta Lima two X-ray Yankee Zulu I")
        self.assertEqual(c[0].confidence, 0.35)    # divided once per merge, not twice
        c = candidates("Delta Lima one Alfa Bravo Charlie five nine Oscar Kilo two Delta X-ray I")
        self.assertEqual(len(c[0].alternatives), 2)       # one reading of the run each
        self.assertTrue(all("DL1ABC" in a and "OK2DX" in a for a in c[0].alternatives))
        # a written slash as its own word joins the run like "stroke"
        self.assertEqual(calls("Delta Lima one Alfa Bravo Charlie / Papa"), ["DL1ABC/P"])

    def test_two_callsigns_and_noise(self):
        self.assertEqual(calls("Oscar Kilo two Delta X-ray de Golf four Kilo Lima Mike"),
                         ["OK2DX", "G4KLM"])
        for text in ("five nine nine one two three", "", "hello world", "Alfa Bravo",
                     "one two", "Delta Lima Alfa Bravo Charlie"):
            with self.subTest(text=text):
                self.assertEqual(candidates(text), [])

    def test_word_confidences(self):
        words = [("Delta", 0.9), ("Lima", 0.95), ("one", 0.4), ("Alfa", 1.0),
                 ("Bravo", 1.0), ("Charlie", 0.8)]
        self.assertEqual(candidates(words), [Candidate("DL1ABC", 0, 5, 0.4)])
        for bad in ([("Delta", 1.5)], [("Delta", True)], [(None, 1.0)], [("x", "hi")]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                candidates(bad)

    def test_module_imports_nothing_that_writes_or_keys(self):
        import ast
        import borg.ear.callsign as m
        tree = ast.parse(pathlib.Path(m.__file__).read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "re", "dataclasses", "borg.academy.phonetic"})
        self.assertNotIn("open", {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)})


if __name__ == "__main__":
    unittest.main()
