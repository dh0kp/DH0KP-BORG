# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Own station profile per entry (#31): my_rig, my_antenna, tx_pwr_w and ADIF
MY_RIG / MY_ANTENNA / TX_PWR. Synthetic data only."""
import pathlib
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.logbook import Entry, Kind, Logbook, adif  # noqa: E402
from borg.logbook import correction  # noqa: E402

AT = "2027-01-02T10:00:00Z"
HDR = "hdr <ADIF_VER:5>3.1.4 <EOH>\n"


def rec(extra: str, swl: bool = False) -> str:
    return (HDR + "<CALL:6>Q3TEST <QSO_DATE:8>20270102 <TIME_ON:4>1000 <FREQ:7>145.500 "
            "<MODE:2>FM " + ("<SWL:1>Y " if swl else "") + extra + " <EOR>\n")


class Model(unittest.TestCase):
    def qso_candidate(self, **kw):
        return Entry(kind=Kind.QSO_CANDIDATE, start_utc=AT, call_raw="Q3TEST", **kw)

    def test_valid_values_are_kept_trimmed(self):
        e = self.qso_candidate(my_rig=" UV-5R ", my_antenna="Magmount 2m/70cm",
                               tx_pwr_w=5).validated()
        self.assertEqual((e.my_rig, e.my_antenna, e.tx_pwr_w), ("UV-5R", "Magmount 2m/70cm", 5))

    def test_bad_text_refused(self):
        for bad in ("", "  ", "x" * 65, "Fünf", "a\tb", 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.qso_candidate(my_rig=bad).validated()

    def test_power_bounds(self):
        for bad in (0, -1, float("nan"), float("inf"), 10_001, True, "5"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.qso_candidate(tx_pwr_w=bad).validated()
        self.assertEqual(self.qso_candidate(tx_pwr_w=0.5).validated().tx_pwr_w, 0.5)
        with self.assertRaises(ValueError):
            self.qso_candidate(tx_pwr_w=0.0000001).validated()

    def test_export_never_uses_an_exponent(self):
        for w, text in ((0.000001, "0.000001"), (0.00001, "0.00001"), (5, "5"), (2.5, "2.5"),
                        (1500, "1500"), (10_000, "10000"), (123.4567891, "123.456789")):
            with self.subTest(w=w):
                self.assertEqual(adif._adif_number(w), text)

    def test_no_power_without_transmission(self):
        for kind, call in ((Kind.SWL, "Q3TEST"), (Kind.RX_EVENT, None)):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                Entry(kind=kind, start_utc=AT, call_raw=call, tx_pwr_w=5).validated()
        e = Entry(kind=Kind.SWL, start_utc=AT, call_raw="Q3TEST", my_rig="UV-5R",
                  my_antenna="Stock").validated()
        self.assertEqual(e.my_rig, "UV-5R")

    def test_old_rows_load(self):
        lb = Logbook()
        eid = lb.add(self.qso_candidate())
        e = lb.get(eid) if hasattr(lb, "get") else lb.entries()[0]
        self.assertIsNone(e.my_rig)
        self.assertIsNone(e.tx_pwr_w)
        lb.close()


class Adif(unittest.TestCase):
    def imported(self, text):
        lb = Logbook()
        self.addCleanup(lb.close)
        adif.import_into(lb, text)
        return lb.entries()[0]

    def test_import_maps_valid_fields(self):
        e = self.imported(rec("<MY_RIG:5>UV-5R <MY_ANTENNA:8>Magmount <TX_PWR:1>5"))
        self.assertEqual((e.my_rig, e.my_antenna, e.tx_pwr_w), ("UV-5R", "Magmount", 5.0))
        self.assertFalse({"MY_RIG", "MY_ANTENNA", "TX_PWR"} & set(e.extra))

    def test_unusable_values_stay_in_extra(self):
        e = self.imported(rec("<MY_RIG:65>" + "x" * 65 + " <TX_PWR:3>abc"))
        self.assertIsNone(e.my_rig)
        self.assertIsNone(e.tx_pwr_w)
        self.assertEqual(e.extra["MY_RIG"], "x" * 65)
        self.assertEqual(e.extra["TX_PWR"], "abc")

    def test_swl_power_stays_in_extra(self):
        e = self.imported(rec("<MY_RIG:5>UV-5R <TX_PWR:1>5", swl=True))
        self.assertIs(e.kind, Kind.SWL)
        self.assertEqual(e.my_rig, "UV-5R")
        self.assertIsNone(e.tx_pwr_w)
        self.assertEqual(e.extra["TX_PWR"], "5")

    def test_roundtrip(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        text = rec("<MY_RIG:5>UV-5R <MY_ANTENNA:8>Magmount <TX_PWR:3>2.5")
        adif.import_into(lb, text)
        cand = lb.entries(Kind.QSO_CANDIDATE)[0]
        lb.confirm_qso(cand.id, operator="op", own_call="Q9OWN", at="2027-01-02T10:05:00Z")
        [r] = adif.parse(adif.export(lb.entries()))
        self.assertEqual((r["MY_RIG"], r["MY_ANTENNA"], r["TX_PWR"]), ("UV-5R", "Magmount", "2.5"))
        e = lb.entries()[0]
        text2 = adif.export([replace(e, extra=dict(e.extra, MY_RIG="OTHER"))])
        self.assertEqual(text2.count("<MY_RIG:"), 1)      # the attribute wins, no duplicate
        self.assertIn("<MY_RIG:5>UV-5R", text2)


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        p = subprocess.run([sys.executable, "-m", "borg.logbook", *args], capture_output=True,
                           text=True, cwd=ROOT, env={"PYTHONPATH": str(ROOT / "src")})
        return p.returncode, p.stdout, p.stderr

    def test_add_swl_with_profile_and_correct_power_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(pathlib.Path(tmp) / "log.sqlite")
            code, out, err = self.run_cli("--db", db, "add-swl", "--utc", AT, "--freq-mhz", "438.95",
                                          "--mode", "FM", "--call", "Q3TEST", "--my-rig", "UV-5R",
                                          "--my-antenna", "Stock")
            self.assertEqual(code, 0, err)
            lb = Logbook(db)
            try:
                e = lb.entries()[0]
            finally:
                lb.close()
            self.assertEqual((e.my_rig, e.my_antenna, e.tx_pwr_w), ("UV-5R", "Stock", None))

    def test_correction_types(self):
        self.assertEqual(correction.parse_sets(["tx_pwr_w=5", "my_rig=FT-817"]),
                         {"tx_pwr_w": 5.0, "my_rig": "FT-817"})
        with self.assertRaises(ValueError):
            correction.parse_sets(["tx_pwr_w=five"])
        self.assertEqual(correction.parse_sets(["my_antenna="]), {"my_antenna": None})


if __name__ == "__main__":
    unittest.main()
