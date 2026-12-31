# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI correction path `correct ENTRY_ID --set FIELD=VALUE` (#31), stage A.
Synthetic entries with invented callsigns only."""
import contextlib
import hashlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Logbook, correction, verify  # noqa: E402
from borg.logbook import __main__ as cli  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)
OWNER = "u-trainee-7"
BY = "op-q9corr"


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:          # argparse usage error
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class ParseTests(unittest.TestCase):
    def test_allowed_fields_and_types(self):
        c = correction.parse_sets(["call=q1abc", "rx_mhz=7.1", "mode=ssb",
                                   "start_utc=2026-12-27T18:05:00Z", "end_utc=",
                                   "notes=a=b", "locator=JO40aa"])
        self.assertEqual(c["call_raw"], "q1abc")
        self.assertEqual(c["rx_mhz"], 7.1)
        self.assertEqual(c["mode"], "SSB")
        self.assertEqual(c["start_utc"], T0 + timedelta(minutes=5))
        self.assertIsNone(c["end_utc"])
        self.assertEqual(c["notes"], "a=b")          # only the first '=' splits

    def test_refused_fields(self):
        for name in ("owner_id", "id", "kind", "band", "source", "confidence", "path",
                     "repeater_id", "own_call", "call_checked_by", "operator_confirmed_by",
                     "qsl_rcvd", "extra", "call_raw"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                correction.parse_sets([f"{name}=x"])

    def test_bad_values(self):
        for item in (["call"], ["call=Q1A", "call=Q1B"], ["rx_mhz=abc"], ["rx_mhz=-1"],
                     ["tx_mhz=nan"], ["start_utc=2026-12-27T18:00:00"], ["start_utc="],
                     ["call="], []):
            with self.subTest(item=item), self.assertRaises(ValueError):
                correction.parse_sets(item)


class CliTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db = os.path.join(d.name, "log.sqlite")
        lb = Logbook(self.db)
        try:
            self.swl = lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="Q1AAA", rx_mhz=145.6,
                                    mode="FM", owner_id=OWNER, notes="first"))
            self.rx = lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.6, mode="FM"))
            self.asr = lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="Q2BBB",
                                    rx_mhz=14.2, mode="SSB", source="asr", confidence=0.7))
            self.asr_ok = lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="Q3CCC",
                                       rx_mhz=7.1, mode="SSB", source="asr", confidence=0.9))
            lb.confirm_swl(self.asr_ok, "op-1", at=T0 + timedelta(minutes=1))
            q = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0, call_raw="Q4DDD",
                             tx_mhz=14.074, mode="FT8"))
            lb.confirm_qso(q, "op-1", own_call="N0CALL", at=T0 + timedelta(minutes=2))
            self.qso = q
            self.banded = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0,
                                       call_raw="Q5EEE", mode="CW", extra={"BAND": "20m"}))
        finally:
            lb.close()

    def lb(self):
        lb = Logbook.snapshot(self.db)
        self.addCleanup(lb.close)
        return lb

    def test_correction_keeps_the_previous_state(self):
        code, out, err = run("--db", self.db, "correct", self.swl, "--set", "call=q1aab",
                             "--set", "notes=", "--reason", "misheard", "--by", BY)
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], "field\told\tnew")
        self.assertIn('call_raw\t"Q1AAA"\t"q1aab"', lines)
        self.assertIn('notes\t"first"\tnull', lines)
        self.assertIn("previous state kept", lines[-1])
        lb = self.lb()
        e = lb.get(self.swl)
        self.assertEqual((e.call, e.notes, e.owner_id), ("Q1AAB", None, OWNER))
        h = lb.history(self.swl)
        self.assertEqual(len(h), 2)
        self.assertEqual((h[1]["by"], h[1]["reason"]), (BY, "misheard"))
        self.assertEqual(json.loads(h[1]["before"])["call_raw"], "Q1AAA")
        self.assertEqual(json.loads(h[1]["after"])["call_raw"], "q1aab")
        self.assertEqual(verify(self.db), 6)

    def test_dry_run_writes_nothing(self):
        before = sha(self.db)
        code, out, _ = run("--db", self.db, "correct", self.swl, "--set", "mode=am",
                           "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn('mode\t"FM"\t"AM"', out.splitlines())
        self.assertEqual(out.splitlines()[-1], "# dry run: nothing written")
        self.assertEqual(sha(self.db), before)
        self.assertEqual(len(self.lb().history(self.swl)), 1)

    def test_no_change_writes_no_revision(self):
        code, out, _ = run("--db", self.db, "correct", self.swl, "--set", "mode=fm")
        self.assertEqual(code, 0)
        self.assertIn("# no change", out)
        self.assertEqual(len(self.lb().history(self.swl)), 1)

    def test_usage_errors_exit_2_before_opening(self):
        missing = self.db + ".new"
        for sets in (["owner_id=station"], ["kind=qso"], ["band=40m"], ["rx_mhz=x"], ["call"]):
            with self.subTest(sets=sets):
                argv = ["--db", missing, "correct", self.swl]
                for s in sets:
                    argv += ["--set", s]
                code, _, err = run(*argv)
                self.assertEqual(code, 2, err)
                self.assertFalse(os.path.exists(missing))
        code, _, _ = run("--db", self.db, "correct", self.swl, "--set", "notes=x",
                         "--reason", " ")
        self.assertEqual(code, 2)

    def test_missing_logbook_or_entry_exit_1(self):
        missing = self.db + ".new"
        code, _, err = run("--db", missing, "correct", self.swl, "--set", "notes=x")
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(missing))
        code, _, err = run("--db", self.db, "correct", "no-such-id", "--set", "notes=x")
        self.assertEqual(code, 1)
        self.assertIn("no entry", err)

    def test_refused_values_change_nothing(self):
        before = sha(self.db)
        cases = [(self.swl, "locator=ZZ99"), (self.swl, "end_utc=2026-12-27T17:00:00Z"),
                 (self.swl, "tx_mhz=145.6"),            # an swl has no TX frequency
                 (self.swl, "mode=F\tM"),
                 (self.rx, "call=Q1AAA"),               # rx_event: no callsign
                 (self.rx, "locator=JO40"),
                 (self.qso, "call=Q4DDE"),              # core field of a confirmed QSO
                 (self.qso, "start_utc=2026-12-27T18:01:00Z"),
                 (self.banded, "tx_mhz=7.03")]          # imported BAND 20m disagrees
        for eid, s in cases:
            with self.subTest(s=s):
                code, _, err = run("--db", self.db, "correct", eid, "--set", s)
                self.assertEqual(code, 1, err)
                self.assertTrue(err.startswith("error:"))
        self.assertEqual(sha(self.db), before)
        code, _, err = run("--db", self.db, "correct", self.qso, "--set", "call=Q4DDE")
        self.assertIn("retract_qso", err)

    def test_allowed_on_confirmed_qso_and_band_agreeing(self):
        code, _, err = run("--db", self.db, "correct", self.qso, "--set", "notes=QSB",
                           "--set", "locator=JO40")
        self.assertEqual(code, 0, err)
        self.assertIs(self.lb().get(self.qso).kind, Kind.QSO)
        code, _, err = run("--db", self.db, "correct", self.banded, "--set", "tx_mhz=14.03")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.lb().get(self.banded).band, "20m")

    def test_asr_entries_follow_the_confirm_flow(self):
        # Unconfirmed: a correction never confirms it; still left out of the export.
        code, out, _ = run("--db", self.db, "correct", self.asr, "--set", "call=Q2BBC")
        self.assertEqual(code, 0)
        self.assertIn("still unconfirmed", out)
        e = self.lb().get(self.asr)
        self.assertIsNone(e.call_checked_by)
        self.assertEqual(e.source, "asr")
        # Confirmed: a new callsign removes the check, a note keeps it.
        code, out, _ = run("--db", self.db, "correct", self.asr_ok, "--set", "notes=ok")
        self.assertEqual(self.lb().get(self.asr_ok).call_checked_by, "op-1")
        self.assertNotIn("still unconfirmed", out)
        code, out, _ = run("--db", self.db, "correct", self.asr_ok, "--set", "call=Q3CCD")
        self.assertEqual(code, 0)
        self.assertIn("callsign check by op-1 is removed", out)
        self.assertIn('call_checked_by\t"op-1"\tnull', out.splitlines())
        self.assertIsNone(self.lb().get(self.asr_ok).call_checked_by)
        code, out, _ = run("--db", self.db, "export-adif")
        self.assertNotIn("Q2BBC", out)
        self.assertNotIn("Q3CCD", out)
        run("--db", self.db, "confirm-swl", "--id", self.asr_ok, "--operator", "op-1")
        code, out, _ = run("--db", self.db, "export-adif")
        self.assertIn("<CALL:5>Q3CCD", out)

    def test_export_uses_corrected_values_without_audit_data(self):
        code, _, err = run("--db", self.db, "correct", self.swl, "--set", "call=Q1AXY",
                           "--set", "rx_mhz=145.5", "--reason", "secret-reason-q", "--by", BY)
        self.assertEqual(code, 0, err)
        code, out, _ = run("--db", self.db, "export-adif")
        self.assertEqual(code, 0)
        self.assertIn("<CALL:5>Q1AXY", out)
        self.assertIn("<FREQ:10>145.500000", out)          # an swl exports its RX frequency
        for leak in ("Q1AAA", OWNER, BY, "secret-reason-q", "manual correction"):
            self.assertNotIn(leak, out)


if __name__ == "__main__":
    unittest.main()
