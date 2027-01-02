# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign candidates (#20) into the logbook (#31): SWL or RX event, never a QSO."""
import ast
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import Candidate  # noqa: E402
from borg.logbook import Kind, Logbook, Path  # noqa: E402
from borg.logbook import heard  # noqa: E402

AT = "2026-12-26T14:00:00Z"
CLEAR = "CQ CQ de delta lima one alpha bravo charlie"
AMBIGUOUS = "dl one abc and I golf four xray"


class RoleNoteTests(unittest.TestCase):
    """The role of borg.ear.roles in the note (#20): a lookup, never a change of kind."""

    def test_no_lists_no_role(self):
        [e] = heard.entries_from_transcript(CLEAR, AT)
        self.assertNotIn("role", e.notes)

    def test_roles_in_notes(self):
        es = heard.entries_from_transcript("DB0SE this is DL1ABC for DH0KP", AT,
                                           own_calls=["DH0KP"], repeater_ids=["DB0SE"])
        self.assertEqual([e.notes.split(";")[0] for e in es],
                         ["role repeater", "role station", "role own"])
        self.assertTrue(all(e.kind is Kind.SWL for e in es))         # kind unchanged
        self.assertEqual([e.call for e in es], ["DB0SE", "DL1ABC", "DH0KP"])
        self.assertTrue(all(getattr(e, "repeater_id", None) is None for e in es))

    def test_ambiguous_same_role_is_named(self):
        [e] = heard.entries_from_transcript("five nine Delta Lima one Alfa Bravo Charlie", AT,
                                            own_calls=["DH0KP"])
        self.assertTrue(e.notes.startswith("callsign unknown (ambiguous); role station; readings"))

    def test_segment_tag_keeps_the_role(self):
        c = Candidate(None, 0, 9, 0.1, True, tuple(f"Q{i}AAA Q{i}BBB" for i in range(10)))
        tag = "asr whisper.cpp 1.9.6, model ggml-base sha256 0123456789ab, segment 12: "
        note = heard._cut(tag + heard._note(c, (("DH0KP",), ())))
        self.assertLessEqual(len(note), heard.MAX_NOTE)
        self.assertIn("role unclear; readings", note)

    def test_ambiguous_role_survives_the_cut(self):
        text = " ".join(["Nine Alfa one Alfa Alfa Delta Lima one Alfa Bravo Charlie I"])
        [e] = heard.entries_from_transcript(text, AT, own_calls=["DH0KP"])
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertTrue(e.notes.startswith("callsign unknown (ambiguous); role unclear; readings"))
        self.assertLessEqual(len(e.notes), heard.MAX_NOTE)


class HeardTests(unittest.TestCase):
    def test_unambiguous_call_becomes_swl(self):
        [e] = heard.entries_from_transcript(CLEAR, AT, rx_mhz=145.5, mode="FM")
        self.assertIs(e.kind, Kind.SWL)
        self.assertEqual((e.call, e.source, e.confidence), ("DL1ABC", "asr", 1.0))
        self.assertEqual((e.rx_mhz, e.tx_mhz, e.band, e.mode), (145.5, None, "2m", "FM"))
        self.assertIsNone(e.operator_confirmed_by)
        self.assertIn("transcript words", e.notes)

    def test_ambiguous_call_stays_unknown(self):
        [e] = heard.entries_from_transcript(AMBIGUOUS, AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIsNone(e.call_raw)
        self.assertEqual(e.confidence, 0.35)
        self.assertIn("readings for the operator: G4X, IG4X", e.notes)

    def test_no_candidate_no_entry(self):
        self.assertEqual(heard.entries_from_transcript("nothing to hear here", AT), [])

    def test_never_a_qso(self):
        texts = [CLEAR, AMBIGUOUS, "this is november nine alfa portable", "kilo one alpha bravo"]
        for t in texts:
            for e in heard.entries_from_transcript(t, AT, rx_mhz=438.0):
                with self.subTest(text=t):
                    self.assertIn(e.kind, (Kind.SWL, Kind.RX_EVENT))
                    self.assertIsNone(e.tx_mhz)
                    self.assertIsNone(e.operator_confirmed_by)
        src = (ROOT / "src" / "borg" / "logbook" / "heard.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertNotIn("QSO", names)
        self.assertNotIn("QSO_CANDIDATE", names)
        self.assertNotIn("confirm_qso", names)

    def test_call_without_ambiguity_flag_but_none(self):
        c = Candidate(call=None, first_word=0, last_word=1, confidence=0.2, ambiguous=False,
                      alternatives=())
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIn("readings for the operator: none", e.notes)

    def test_ambiguous_flag_wins_over_a_call(self):
        c = Candidate(call="G4X", first_word=0, last_word=3, confidence=0.35, ambiguous=True,
                      alternatives=("G4X", "IG4X"))
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIsNone(e.call_raw)

    def test_entries_are_validated(self):
        import datetime
        [e] = heard.entries_from_transcript(CLEAR, AT)
        self.assertIsInstance(e.start_utc, datetime.datetime)
        with self.assertRaises(ValueError):
            heard.entries_from_transcript(CLEAR, "not a time")
        with self.assertRaises(ValueError):
            heard.entries_from_transcript(CLEAR, AT, rx_mhz=-1)

    def test_shape_the_logbook_refuses_stays_unknown(self):
        c = Candidate(call="ABCDEFGHIJK", first_word=0, last_word=3, confidence=0.9,
                      ambiguous=False, alternatives=())
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIsNone(e.call_raw)

    def test_long_note_is_cut(self):
        c = Candidate(call=None, first_word=0, last_word=9, confidence=0.1, ambiguous=True,
                      alternatives=tuple(f"X{i}AAA" for i in range(60)))
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertLessEqual(len(e.notes), heard.MAX_NOTE)
        self.assertTrue(e.notes.endswith("…"))

    def test_record_into_logbook(self):
        lb = Logbook(":memory:")
        ids = heard.record(lb, CLEAR + " and " + AMBIGUOUS, AT, rx_mhz=145.5, path=Path.DIRECT)
        self.assertEqual(len(ids), 2)
        kinds = sorted(e.kind.value for e in lb.entries())
        self.assertEqual(kinds, ["rx_event", "swl"])
        self.assertEqual(lb.history(ids[0])[0]["by"], "asr")
        self.assertEqual(lb.entries(Kind.QSO), [])
        self.assertEqual(heard.record(lb, "silence", AT), [])
        with self.assertRaises(ValueError):
            heard.record(lb, CLEAR, "not a time")
        self.assertEqual(len(lb.entries()), 2)
        with self.assertRaises(TypeError):
            heard.record(lb, CLEAR, AT, by="operator")      # the author is always asr

    def test_duplicates_are_skipped(self):
        lb = Logbook(":memory:")
        twice = CLEAR + " " + CLEAR
        self.assertEqual(len(heard.record(lb, twice, AT, rx_mhz=145.5)), 1)
        self.assertEqual(heard.record(lb, CLEAR, "2026-12-26T14:00:40Z", rx_mhz=145.5), [])
        self.assertEqual(len(heard.record(lb, CLEAR, "2026-12-26T14:01:00Z", rx_mhz=145.5)), 1)
        self.assertEqual(len(heard.record(lb, CLEAR, AT, rx_mhz=433.5)), 1)        # other band
        self.assertEqual(len(heard.record(lb, CLEAR, AT, rx_mhz=145.5, mode="FM")), 1)  # other mode
        self.assertEqual(len(heard.record(lb, CLEAR, AT, rx_mhz=145.5, skip_duplicates=False)), 1)
        self.assertEqual(heard.record(lb, CLEAR, AT, rx_mhz=145.5, mode="fm"), [])   # mode case
        self.assertEqual(len(lb.entries(Kind.SWL)), 5)

    def test_existing_qso_counts_as_duplicate(self):
        from borg.logbook import Entry
        lb = Logbook(":memory:")
        qid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=AT, call_raw="DL1ABC", rx_mhz=145.5,
                           tx_mhz=145.5))
        lb.confirm_qso(qid, "op", "DL0XX", at="2026-12-26T14:05:00Z")
        self.assertEqual(heard.record(lb, CLEAR, AT, rx_mhz=145.5), [])
        self.assertEqual([e.kind for e in lb.entries()], [Kind.QSO])

    def test_rx_events_without_call_are_never_merged(self):
        lb = Logbook(":memory:")
        self.assertEqual(len(heard.record(lb, AMBIGUOUS + " and " + AMBIGUOUS, AT)), 2)
        self.assertEqual(len(heard.record(lb, AMBIGUOUS, AT)), 1)
        self.assertEqual(len(lb.entries(Kind.RX_EVENT)), 3)

    def test_record_refuses_anything_but_swl_or_rx_event(self):
        from borg.logbook import Entry
        lb = Logbook(":memory:")
        for kind in (Kind.QSO_CANDIDATE, Kind.QSO):
            bad = Entry(kind=kind, start_utc=AT, call_raw="DL1ABC", own_call="DL0XX",
                        operator_confirmed_by="op", operator_confirmed_at=AT)
            with mock.patch.object(heard, "entries_from_transcript", return_value=[bad]):
                with self.subTest(kind=kind.value):
                    with self.assertRaises(ValueError):
                        heard.record(lb, "x", AT)
        self.assertEqual(lb.entries(), [])


class AddHeardCliTests(unittest.TestCase):
    def run_cli(self, *argv, stdin=""):
        import contextlib
        import io
        from borg.logbook.__main__ import main
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(pathlib.Path(self.tmp.name) / "log.sqlite")

    def tearDown(self):
        self.tmp.cleanup()

    def entries(self):
        lb = Logbook(self.db)
        try:
            return lb.entries()
        finally:
            lb.close()

    def test_add_heard_text(self):
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--freq-mhz", "145.5",
                                    "--mode", "fm", "--text", CLEAR + " and " + AMBIGUOUS)
        self.assertEqual(code, 0)
        self.assertEqual(len(out.split()), 2)
        es = self.entries()
        self.assertEqual(sorted(e.kind.value for e in es), ["rx_event", "swl"])
        self.assertEqual({e.mode for e in es}, {"FM"})
        self.assertEqual({e.source for e in es}, {"asr"})
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--freq-mhz", "145.5",
                                    "--mode", "FM", "--text", CLEAR)
        self.assertEqual((code, out), (0, ""))          # duplicate skipped

    def test_add_heard_role_options(self):
        prof = pathlib.Path(self.db).parent / "rep.json"
        prof.write_text('{"contract": "borg.station.repeaters", "repeaters": [{"id": "DB0SE"}]}')
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                    "--own-call", "DH0KP", "--repeaters", str(prof),
                                    "--text", "DB0SE this is DL1ABC for DH0KP")
        self.assertEqual(code, 0)
        self.assertEqual([ln.split("\t")[4].split(";")[0] for ln in out.splitlines()],
                         ["role repeater", "role station", "role own"])
        code, _, err = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                    "--repeaters", str(prof) + ".missing", "--text", CLEAR)
        self.assertEqual(code, 1)
        self.assertIn("repeater profile", err)
        for body in ("[]", "{}", '{"contract": "borg.station.repeaters", "repeaters": [{"id": 5}]}',
                     '{"contract": "borg.station.repeaters", "repeaters": 3}', "not json"):
            prof.write_text(body)
            with self.subTest(body=body):
                code, _, err = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                            "--repeaters", str(prof), "--text", CLEAR)
                self.assertEqual(code, 1, err)
                self.assertIn("error: repeater profile", err)
                self.assertNotIn("Traceback", err)

    def test_stdin_and_dry_run(self):
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--stdin",
                                    "--dry-run", stdin=AMBIGUOUS)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("new\trx_event\t\t0.350\t"))
        self.assertFalse(pathlib.Path(self.db).exists())       # no file created
        self.assertEqual(self.entries(), [])
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--stdin", stdin=CLEAR)
        self.assertEqual(code, 0)
        self.assertEqual([e.call for e in self.entries()], ["DL1ABC"])
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                    "--text", CLEAR + " and " + CLEAR + " and papa two bravo bravo")
        self.assertEqual(code, 0)
        self.assertEqual([ln.split("\t")[:3] for ln in out.splitlines()],
                         [["duplicate", "swl", "DL1ABC"], ["duplicate", "swl", "DL1ABC"],
                          ["new", "swl", "P2BB"]])
        self.assertEqual(len(self.entries()), 1)

    def test_dry_run_marks_repeat_within_transcript(self):
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                    "--text", CLEAR + " and " + CLEAR)
        self.assertEqual(code, 0)
        self.assertEqual([ln.split("\t")[0] for ln in out.splitlines()], ["new", "duplicate"])

    def test_dry_run_never_changes_the_file(self):
        import hashlib
        import os
        self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--text", CLEAR)
        before = hashlib.sha256(pathlib.Path(self.db).read_bytes()).hexdigest()
        code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                    "--text", CLEAR)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("duplicate\tswl\tDL1ABC"))
        self.assertEqual(hashlib.sha256(pathlib.Path(self.db).read_bytes()).hexdigest(), before)
        os.chmod(self.db, 0o444)                          # read-only file: a dry run still works
        try:
            code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                        "--text", CLEAR)
            self.assertEqual(code, 0)
        finally:
            os.chmod(self.db, 0o644)

    def test_dry_run_into_missing_directory_fails_like_storing(self):
        bad = str(pathlib.Path(self.tmp.name) / "missing" / "log.sqlite")
        for extra in (("--dry-run",), ()):
            with self.subTest(dry_run=bool(extra)):
                code, _, err = self.run_cli("--db", bad, "add-heard", "--utc", AT, *extra,
                                            "--text", CLEAR)
                self.assertEqual(code, 1)
                self.assertIn("cannot open logbook", err)
        self.assertFalse(pathlib.Path(bad).parent.exists())

    def test_plan_matches_record(self):
        lb = Logbook(":memory:")
        heard.record(lb, CLEAR, AT, rx_mhz=145.5)
        text = CLEAR + " and " + AMBIGUOUS + " and papa two bravo bravo and papa two bravo bravo"
        p = heard.plan(lb, text, AT, rx_mhz=145.5)
        self.assertEqual([(e.kind.value, e.call, s) for e, s in p],
                         [("swl", "DL1ABC", "duplicate"), ("rx_event", None, "new"),
                          ("swl", "P2BB", "new"), ("swl", "P2BB", "duplicate")])
        self.assertEqual(len(lb.entries()), 1)                  # plan writes nothing
        self.assertEqual(len(heard.record(lb, text, AT, rx_mhz=145.5)), 2)
        self.assertTrue(all(s == "new" for _, s in heard.plan(lb, text, AT, rx_mhz=145.5,
                                                              skip_duplicates=False)))

    def test_dry_run_note_has_no_tab_or_newline(self):
        c = Candidate(call=None, first_word=0, last_word=1, confidence=0.2, ambiguous=True,
                      alternatives=("A1\tB", "C2\nD"))
        with mock.patch.object(heard, "candidates", return_value=[c]):
            code, out, _ = self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--dry-run",
                                        "--text", "x")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertEqual(len(out.rstrip("\n").split("\t")), 5)

    def test_refusals(self):
        for argv, stdin, expect in (
                (("--text", "  "), "", "empty transcript"),
                (("--stdin",), "x" * 10_001, "longer than"),
                (("--text", CLEAR, "--freq-mhz", "-1"), "", "rx_mhz must be a positive"),
        ):
            with self.subTest(expect=expect):
                code, _, err = self.run_cli("--db", self.db, "add-heard", "--utc", AT, *argv,
                                            stdin=stdin)
                self.assertEqual(code, 1)
                self.assertIn(expect, err)
        code, _, err = self.run_cli("--db", self.db, "add-heard", "--utc", "yesterday",
                                    "--text", CLEAR)
        self.assertEqual(code, 1)
        # A line of its own: stderr may also hold a ResourceWarning of another test's
        # unclosed in-memory logbook, collected while this one runs (found in #113).
        self.assertRegex(err, r"(?m)^error: .*yesterday")
        with self.assertRaises(SystemExit):
            self.run_cli("--db", self.db, "add-heard", "--utc", AT)          # no source
        with self.assertRaises(SystemExit):
            self.run_cli("--db", self.db, "add-heard", "--utc", AT, "--text", "x", "--stdin")
        self.assertEqual(self.entries(), [])

    def test_no_qso_command(self):
        from borg.logbook import __main__ as cli
        src = pathlib.Path(cli.__file__).read_text(encoding="utf-8")
        self.assertNotIn("confirm_qso", src)
        self.assertNotIn("Kind.QSO", src)


class ConfirmHeardTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook(":memory:")
        self.addCleanup(self.lb.close)

    def test_unconfirmed_asr_swl_not_exported(self):
        from borg.logbook import adif
        [sid] = heard.record(self.lb, CLEAR, AT, rx_mhz=145.5, mode="FM")
        self.assertNotIn("DL1ABC", adif.export(self.lb.entries()))
        self.assertIn("<CALL:6>DL1ABC", adif.export(self.lb.entries(), include_unconfirmed_machine=True))
        e = self.lb.confirm_swl(sid, "op")
        self.assertIs(e.kind, Kind.SWL)
        self.assertEqual(e.call_checked_by, "op")
        self.assertIsNone(e.operator_confirmed_by)
        text = adif.export(self.lb.entries())
        self.assertIn("<CALL:6>DL1ABC", text)
        self.assertIn("<SWL:1>Y", text)
        self.assertEqual(self.lb.history(sid)[-1]["by"], "op")

    def test_manual_swl_still_exported(self):
        from borg.logbook import Entry, adif
        self.lb.add(Entry(kind=Kind.SWL, start_utc=AT, call_raw="DK2XY", rx_mhz=145.5, mode="FM"))
        self.assertIn("DK2XY", adif.export(self.lb.entries()))

    def test_confirm_swl_refusals(self):
        from borg.logbook import Entry, LogbookError
        [sid] = heard.record(self.lb, CLEAR, AT, rx_mhz=145.5)
        [rid] = heard.record(self.lb, AMBIGUOUS, AT)
        qid = self.lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=AT, call_raw="DK2XY",
                                rx_mhz=145.5, tx_mhz=145.5))
        for eid, op, expect in ((rid, "op", "only an swl"), (qid, "op", "only an swl"),
                                (sid, " ", "needs the confirming operator"),
                                ("nope", "op", "no entry")):
            with self.subTest(expect=expect):
                with self.assertRaises(LogbookError) as cm:
                    self.lb.confirm_swl(eid, op)
                self.assertIn(expect, str(cm.exception))
        self.lb.confirm_swl(sid, "op")
        with self.assertRaises(LogbookError) as cm:
            self.lb.confirm_swl(sid, "other")
        self.assertIn("already confirmed", str(cm.exception))
        self.assertIs(self.lb.get(qid).kind, Kind.QSO_CANDIDATE)
        self.assertEqual(self.lb.entries(Kind.QSO), [])

    def test_checked_fields_rules(self):
        from borg.logbook import Entry, LogbookError
        base = dict(start_utc=AT, rx_mhz=145.5)
        for kw, expect in (
                (dict(kind=Kind.RX_EVENT, call_checked_by="op", call_checked_at=AT), "only an swl"),
                (dict(kind=Kind.SWL, call_raw="DK2XY", call_checked_by="op"), "go together"),
                (dict(kind=Kind.SWL, call_raw="DK2XY", call_checked_by=" ", call_checked_at=AT),
                 "must name the operator"),
                (dict(kind=Kind.SWL, call_raw="DK2XY", call_checked_by="op",
                      call_checked_at="2026-12-26T13:00:00Z"), "before it was heard")):
            with self.subTest(expect=expect):
                with self.assertRaises(ValueError) as cm:
                    Entry(**base, **kw).validated()
                self.assertIn(expect, str(cm.exception))
        with self.assertRaises(LogbookError):
            self.lb.add(Entry(kind=Kind.SWL, call_raw="DK2XY", call_checked_by="op",
                              call_checked_at=AT, **base))
        [sid] = heard.record(self.lb, CLEAR, AT, rx_mhz=145.5)
        for k in ("call_checked_by", "call_checked_at"):
            with self.subTest(correct=k):
                with self.assertRaises(LogbookError):
                    self.lb.correct(sid, "op", "x", **{k: "op" if k.endswith("by") else AT})
        self.lb.confirm_swl(sid, "op", at="2026-12-26T14:02:00Z")
        e = self.lb.correct(sid, "op", "typo", notes="checked twice")
        self.assertEqual(e.call_checked_by, "op")                 # other fields keep the check
        e = self.lb.correct(sid, "op", "misheard", call_raw="DL1ABD")
        self.assertIsNone(e.call_checked_by)                      # a new call is unchecked
        self.assertIsNone(e.call_checked_at)
        from borg.logbook import adif
        self.assertNotIn("DL1ABD", adif.export(self.lb.entries()))

    def test_source_cannot_be_corrected(self):
        from borg.logbook import LogbookError, adif
        [sid] = heard.record(self.lb, CLEAR, AT, rx_mhz=145.5)
        for src in ("manual", "adif-import", ""):
            with self.subTest(source=src):
                with self.assertRaises(LogbookError) as cm:
                    self.lb.correct(sid, "op", "launder", source=src)
                self.assertIn("source cannot be changed", str(cm.exception))
        self.assertEqual(self.lb.correct(sid, "op", "same", source="asr", notes="n").source, "asr")
        self.assertNotIn("DL1ABC", adif.export(self.lb.entries()))

    def test_cli_confirm_and_export(self):
        import contextlib
        import io
        import tempfile
        from borg.logbook.__main__ import main
        with tempfile.TemporaryDirectory() as d:
            db = str(pathlib.Path(d) / "log.sqlite")

            def run(*argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = main(["--db", db, *argv])
                return code, out.getvalue(), err.getvalue()

            code, out, _ = run("add-heard", "--utc", AT, "--freq-mhz", "145.5", "--text", CLEAR)
            sid = out.strip()
            code, out, err = run("export-adif")
            self.assertEqual(code, 0)
            self.assertNotIn("DL1ABC", out)
            self.assertIn("1 unconfirmed asr swl entries left out", err)
            code, out, err = run("export-adif", "--include-unconfirmed-asr")
            self.assertIn("DL1ABC", out)
            self.assertNotIn("left out", err)
            code, out, _ = run("confirm-swl", "--id", sid, "--operator", "op")
            self.assertEqual((code, out.strip()), (0, f"{sid}\tconfirmed by op"))
            code, out, err = run("export-adif")
            self.assertIn("DL1ABC", out)
            self.assertNotIn("left out", err)
            code, _, err = run("confirm-swl", "--id", sid, "--operator", "op")
            self.assertEqual(code, 1)
            self.assertRegex(err, r"(?m)^error: .*already confirmed")


if __name__ == "__main__":
    unittest.main()
