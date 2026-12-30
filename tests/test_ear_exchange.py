# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exchange fields (report, locator, serial) from synthetic transcripts (#20).
No audio, no ASR, no real recordings."""
import ast
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from borg.academy.phonetic import spell  # noqa: E402
from borg.ear.exchange import Evidence, ExchangeField, extract  # noqa: E402


def short(text, mode=None):
    """-> [(kind, status, value or alternatives, evidence text)]"""
    return [(f.kind, f.status, f.value if f.value is not None else f.alternatives,
             f.evidence.text) for f in extract(text, mode)]


class ReportTests(unittest.TestCase):
    def test_spoken_and_written_forms(self):
        for text, ev in (("you are 59", "59"), ("you are 5 9", "5 9"),
                         ("you are five nine", "five nine"), ("du bist fünf neun", "fünf neun"),
                         ("you are fuenf neun", "fuenf neun"), ("you are five and nine", "five and nine"),
                         ("Rapport: 59", "59"), ("your report is five niner", "five niner")):
            with self.subTest(text=text):
                self.assertEqual(short(text), [("report", "read", "59", ev)])

    def test_you_are_57_and_cue_evidence(self):
        f = extract("Hello, you are 57 here")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0], ExchangeField("report", "read", "57", Evidence(15, 17, "57"),
                                             (), Evidence(7, 14, "you are")))

    def test_evidence_is_the_transcript_text(self):
        text = "Okay, Rapport fünf neun, Locator Juliett Oscar vier null Alfa Bravo."
        for f in extract(text):
            self.assertEqual(text[f.evidence.start:f.evidence.end], f.evidence.text)
            if f.cue:
                self.assertEqual(text[f.cue.start:f.cue.end], f.cue.text)

    def test_rst_and_cw_forms(self):
        self.assertEqual(short("UR 599"), [("report", "read", "599", "599")])
        self.assertEqual(short("RST 5nn"), [("report", "read", "599", "5nn")])
        self.assertEqual(short("tu 5NN"), [("report", "read", "599", "5NN")])   # CW form: read
        self.assertEqual(short("5N9"), [("report", "read", "599", "5N9")])
        self.assertEqual(short("5NN", mode="phone"), [("report", "read", "599", "5NN")])

    def test_invalid_reports_give_nothing(self):
        for text in ("you are 69", "you are 60", "you are 50", "you are 09", "you are 590",
                     "you are six nine", "UR 6NN", "UR 5N0", "you are 5", "you are 5999",
                     "you are null neun"):
            with self.subTest(text=text):
                self.assertEqual(extract(text), [])

    def test_bare_number_is_uncued(self):
        self.assertEqual(short("59"), [("report", "uncued", "59", "59")])
        self.assertEqual(short("fünf neun"), [("report", "uncued", "59", "fünf neun")])

    def test_mode_restricts_digit_count(self):
        self.assertEqual(short("you are five nine nine", "cw"),
                         [("report", "read", "599", "five nine nine")])
        self.assertEqual(short("you are five nine nine", "phone"),
                         [("report", "read", "59", "five nine"), ("serial", "read", "9", "nine")])
        self.assertEqual(extract("you are 599", mode="phone"), [])
        self.assertEqual(extract("you are 59", mode="cw"), [])
        with self.assertRaises(ValueError):
            extract("59", mode="ssb")
        with self.assertRaises(ValueError):
            extract(["five", "nine"])

    def test_ambiguous_split_lists_every_reading(self):
        f = extract("you are five nine nine")
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0].kind, f[0].status, f[0].value), ("report_serial", "ambiguous", None))
        self.assertEqual(f[0].alternatives, ("report=59 serial=9", "report=599"))
        self.assertEqual(f[0].cue.text, "you are")   # a cue does not resolve the split
        f = extract("five nine one two")
        self.assertEqual(f[0].alternatives, ("report=59 serial=12", "report=591 serial=2"))

    def test_plus_db_keeps_only_the_report(self):
        self.assertEqual(short("you are 59+20"), [("report", "read", "59", "59+20")])
        # "plus twenty" is no number we read, "plus 10" is never a report
        self.assertEqual(short("five nine plus zwanzig"), [("report", "uncued", "59", "five nine")])
        self.assertEqual(short("59 plus 10 dB"), [("report", "uncued", "59", "59")])
        self.assertEqual(extract("plus 15"), [])


class SerialTests(unittest.TestCase):
    def test_after_report_in_same_group(self):
        self.assertEqual(short("you are 59 001"),
                         [("report", "read", "59", "59"), ("serial", "read", "001", "001")])
        self.assertEqual(short("five nine null null eins"),
                         [("report", "uncued", "59", "five nine"),
                          ("serial", "uncued", "001", "null null eins")])
        self.assertEqual(short("UR 5NN 012"),
                         [("report", "read", "599", "5NN"), ("serial", "read", "012", "012")])
        self.assertEqual(short("you are 5 9 0 0 1"),
                         [("report", "read", "59", "5 9"), ("serial", "read", "001", "0 0 1")])

    def test_explicit_cue(self):
        for text, val, ev in (("number 12", "12", "12"), ("serial 7", "7", "7"),
                              ("Nummer null null eins", "001", "null null eins"),
                              ("Nr. 012", "012", "012"), ("your serial number is 123", "123", "123"),
                              ("Seriennummer ist 4711", "4711", "4711")):
            with self.subTest(text=text):
                self.assertEqual(short(text), [("serial", "read", val, ev)])

    def test_cued_serial_is_not_a_report(self):
        self.assertEqual(short("number 59"), [("serial", "read", "59", "59")])

    def test_report_then_cued_serial(self):
        self.assertEqual(short("you are 59, number 12"),
                         [("report", "read", "59", "59"), ("serial", "read", "12", "12")])

    def test_invalid_serials(self):
        for text in ("number 0", "number 000", "number 12345", "serial", "59 0000",
                     "you are 59 12345"):
            with self.subTest(text=text):
                self.assertNotIn("serial", [f.kind for f in extract(text)])

    def test_bare_number_is_no_serial(self):
        # "001" alone: no cue, no report before it, and 0 is no R digit
        self.assertEqual(extract("001"), [])
        # punctuation separates the serial from the report
        self.assertEqual(short("you are 59, 001"), [("report", "read", "59", "59")])


class LocatorTests(unittest.TestCase):
    def test_token(self):
        self.assertEqual(short("JO40AB"), [("locator", "read", "JO40AB", "JO40AB")])
        self.assertEqual(short("qth jo40ab."), [("locator", "read", "JO40AB", "jo40ab")])
        self.assertEqual(short("JO40"), [("locator", "uncued", "JO40", "JO40")])
        self.assertEqual(short("locator JO40"), [("locator", "read", "JO40", "JO40")])

    def test_spelled(self):
        for text in ("Locator Juliett Oscar vier null Alfa Bravo",
                     "my locator is Juliet Oscar four zero alpha bravo",
                     "QTH Juliett Oscar 40 Alfa Bravo",
                     "Juliett Oscar four zero Alfa Bravo"):
            with self.subTest(text=text):
                f = extract(text)
                self.assertEqual([(x.kind, x.status, x.value) for x in f],
                                 [("locator", "read", "JO40AB")])
        self.assertEqual(short("Juliett Oscar four zero"),
                         [("locator", "uncued", "JO40", "Juliett Oscar four zero")])
        self.assertEqual(extract("locator Juliett Oscar four zero")[0].status, "read")

    def test_round_trip_with_academy_spelling(self):
        for loc in ("JO40AB", "IO91WM", "AA00AA", "RR99XX", "FN31"):
            with self.subTest(loc=loc):
                self.assertEqual([f.value for f in extract("locator " + " ".join(spell(loc)))],
                                 [loc])

    def test_invalid_locators(self):
        for text in ("SS40AB", "JO40AZ", "JO4AB", "JO40A", "J040AB", "locator Sierra Sierra four zero",
                     "locator Juliett Oscar four zero Alfa Zulu", "locator Juliett Oscar four",
                     "locator Juliett Oscar four zero Alfa", "locator Juliett Oscar 400"):
            with self.subTest(text=text):
                self.assertEqual(extract(text), [])

    def test_callsign_straight_before_is_not_split(self):
        # one spelled run: the locator inside it is not read (limit, documented)
        self.assertEqual(extract("Delta Lima one Alfa Bravo Charlie Juliett Oscar four zero"), [])
        self.assertEqual(short("Delta Lima one Alfa Bravo Charlie in Juliett Oscar four zero Alfa Bravo"),
                         [("locator", "read", "JO40AB", "Juliett Oscar four zero Alfa Bravo")])

    def test_callsign_is_no_locator(self):
        self.assertEqual(extract("DL1ABC"), [])
        self.assertEqual(extract("Delta Lima one Alfa Bravo Charlie"), [])


class FalseAlarmTests(unittest.TestCase):
    def test_frequencies(self):
        for text in ("QRG 145 500", "145.500", "145,500 MHz", "145 500 MHz", "auf 145.500",
                     "frequency 145 500", "one four five point five", "145 Komma 5",
                     "433 MHz", "7 0 kHz"):
            with self.subTest(text=text):
                self.assertEqual(extract(text), [])

    def test_bare_frequency_is_only_uncued(self):
        # nothing marks it: it is read as report + serial, but never as `read`
        f = extract("145 500")
        self.assertEqual([(x.kind, x.status) for x in f], [("report", "uncued"), ("serial", "uncued")])

    def test_times_channels_phone_numbers(self):
        for text in ("Kanal 59", "channel 59", "um 15 30", "at 15 30", "14:30 Uhr", "15 30 Uhr",
                     "1530 UTC", "phone number 12", "Telefonnummer 0171 2345678",
                     "0171 2345678", "null eins sieben eins zwei drei vier fünf sechs",
                     "Zimmer Nummer 12", "Kanal Nummer 5", "4 9 1 7 1 2 3 4 5 6 7",
                     "50 Watt", "25 km", "seit 15 Jahren", "12 Minuten", "35 dB"):
            with self.subTest(text=text):
                self.assertEqual(extract(text), [])

    def test_mixed_language_exchange(self):
        text = "QRZ? Delta Lima one Alfa Bravo Charlie, you are fünf neun null null drei, " \
               "mein Locator ist Juliett Oscar five one Charlie Delta, QRG 145.500"
        self.assertEqual(short(text), [
            ("report", "read", "59", "fünf neun"),
            ("serial", "read", "003", "null null drei"),
            ("locator", "read", "JO51CD", "Juliett Oscar five one Charlie Delta")])

    def test_report_glued_to_spelled_callsign_is_not_read(self):
        # one run with letters: no report (limit, documented)
        self.assertEqual(extract("Delta Lima one Alfa Bravo Charlie five nine"), [])
        self.assertEqual(short("Delta Lima one Alfa Bravo Charlie you are five nine"),
                         [("report", "read", "59", "five nine")])

    def test_empty_and_noise(self):
        for text in ("", "   ", "...", "CQ CQ CQ", "hello how are you", "one", "five"):
            with self.subTest(text=text):
                self.assertEqual(extract(text), [])

    def test_long_input_is_bounded(self):
        text = "five " * 5000 + "nine"
        self.assertEqual(extract(text), [])
        text = "you are 59, " * 2000
        self.assertEqual(len(extract(text)), 2000)


class ModuleTests(unittest.TestCase):
    def test_module_imports_nothing_that_writes_or_keys(self):
        import borg.ear.exchange as m
        tree = ast.parse(pathlib.Path(m.__file__).read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "re", "dataclasses", "borg.contest.locator",
                                "borg.ear.callsign"})
        self.assertNotIn("open", {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)})

    def test_no_confidence_field(self):
        import dataclasses
        names = {f.name for f in dataclasses.fields(ExchangeField)}
        self.assertEqual(names, {"kind", "status", "value", "evidence", "alternatives", "cue"})


if __name__ == "__main__":
    unittest.main()
