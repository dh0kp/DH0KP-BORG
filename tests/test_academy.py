# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG ACADEMY (#52): Morse, phonetics, question catalogues, progress and badges."""
import copy
import datetime as dt
import json
import pathlib
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import upstream as up  # noqa: E402
from borg.academy import morse as M  # noqa: E402
from borg.academy import phonetic as P  # noqa: E402
from borg.academy import progress as G  # noqa: E402
from borg.academy import qso_sim as QS  # noqa: E402
from borg.academy import questions as Q  # noqa: E402
from borg.identity import session as IS  # noqa: E402
from borg.logbook import Entry, Kind, Logbook, Path  # noqa: E402

DEMO = ROOT / "contracts" / "question-catalogs" / "synthetic-demo.v1.json"
DAY = dt.date(2026, 12, 27)
T0 = datetime(2026, 12, 27, 18, 30, tzinfo=timezone.utc)


class MorseTests(unittest.TestCase):
    def test_round_trip_all_characters(self):
        text = "".join(M.CHARS)
        self.assertEqual(M.decode(M.encode(text)), text)
        self.assertEqual(M.encode("cq de q1test"), "-.-. --.- / -.. . / --.- .---- - . ... -")
        self.assertEqual(M.decode(M.encode("Q1TEST/P 5NN TU")), "Q1TEST/P 5NN TU")
        self.assertEqual(M.decode(""), "")

    def test_prosigns_are_one_character_without_gap(self):
        self.assertEqual(M.encode("<SK>"), "...-.-")
        self.assertEqual(M.encode("<AR>"), M.encode("+"))
        self.assertEqual(M.encode("<BT>"), "-...-")
        self.assertEqual(M.decode("...-.-"), "<SK>")
        self.assertEqual(M.decode(".-.-."), "+")
        self.assertEqual(M.decode(".-.-.", prefer_prosigns=True), "<AR>")
        self.assertEqual(M.decode(M.encode("TU <SK>"), prefer_prosigns=True), "TU <SK>")
        t = M.Timing(20)
        plan = M.keying_plan("<SK>", t)
        offs = [ms for on, ms in plan if not on]
        self.assertEqual(set(offs), {t.element_gap_ms})  # no inter-character gap inside a prosign
        self.assertIn(t.char_gap_ms, [ms for on, ms in M.keying_plan("SK", t) if not on])
        self.assertAlmostEqual(M.plan_units(plan, t), M.plan_units(M.keying_plan("SK", t), t) - 2)

    def test_unknown_input_raises(self):
        for bad in ("Ä", "#", "<XX>", "<AR", "€"):
            with self.subTest(bad):
                with self.assertRaises(M.MorseError):
                    M.encode(bad)
        for bad in ("........-", ".-x", "-- / / --", "......."):
            with self.subTest(bad):
                with self.assertRaises(M.MorseError):
                    M.decode(bad)

    def test_paris_timing(self):
        t = M.Timing(20)
        self.assertEqual(t.dot_ms, 60.0)
        self.assertEqual(t.dash_ms, 180.0)
        self.assertEqual((t.char_gap_ms, t.word_gap_ms), (180.0, 420.0))
        plan = M.keying_plan("PARIS PARIS", t)
        self.assertAlmostEqual(M.plan_units(plan, t), 50 + 43)  # second word without trailing gap
        self.assertAlmostEqual(sum(ms for _, ms in plan) + t.word_gap_ms, 2 * 60000 / 20)
        ons = [on for on, _ in plan]
        self.assertTrue(all(a != b for a, b in zip(ons, ons[1:])))
        self.assertTrue(ons[0] and ons[-1])

    def test_farnsworth(self):
        t = M.Timing(18, effective_wpm=5)
        u_c = 1200 / 18
        u_f = (60000 / 5 - 37200 / 18) / 19
        self.assertAlmostEqual(t.dot_ms, u_c)
        self.assertAlmostEqual(t.char_gap_ms, 3 * u_f)
        self.assertAlmostEqual(t.word_gap_ms, 7 * u_f)
        # ARRL/KE3Z form: total spacing per PARIS word t_a = (60c - 37.2s)/(sc) seconds
        self.assertAlmostEqual(19 * u_f, (60 * 18 - 37.2 * 5) / (5 * 18) * 1000)
        plan = M.keying_plan("PARIS PARIS", t)
        self.assertAlmostEqual(sum(ms for _, ms in plan) + t.word_gap_ms, 2 * 60000 / 5)
        self.assertEqual(M.Timing(20, 20).char_gap_ms, M.Timing(20).char_gap_ms)
        for bad in ((20, 25), (0,), (-5,), (float("nan"),), (True,)):
            with self.subTest(bad):
                with self.assertRaises(M.MorseError):
                    M.Timing(*bad)

    def test_tone_bytes_only(self):
        t = M.Timing(20)
        plan = M.keying_plan("E E", t)  # 60 on, 420 off, 60 on = 540 ms
        pcm = M.tone_pcm16(plan, sample_rate=8000, freq_hz=700)
        self.assertIsInstance(pcm, bytes)
        self.assertEqual(len(pcm), round(0.540 * 8000) * 2)
        s = struct.unpack(f"<{len(pcm) // 2}h", pcm)
        self.assertEqual(s[0], 0)                       # ramp starts at zero
        self.assertTrue(all(v == 0 for v in s[480:480 + 3360]))  # key up is silent
        self.assertLessEqual(max(abs(v) for v in s), round(0.5 * 32767))
        self.assertLess(abs(s[479]), 200)               # ramp ends near zero
        self.assertEqual(len(M.tone_pcm16(plan, sample_rate=16000)), round(0.540 * 16000) * 2)
        for kw in ({"sample_rate": 44100}, {"freq_hz": 4000}, {"amplitude": 1.5}):
            with self.subTest(kw):
                with self.assertRaises(M.MorseError):
                    M.tone_pcm16(plan, **kw)

    def test_koch_exercise_deterministic(self):
        a = M.koch_exercise(5, seed=52, groups=20)
        self.assertEqual(a, M.koch_exercise(5, seed=52, groups=20))
        self.assertNotEqual(a, M.koch_exercise(5, seed=53, groups=20))
        self.assertEqual(set(a.replace(" ", "")) <= set("KMURE"), True)
        self.assertEqual([len(g) for g in a.split()], [5] * 20)
        self.assertEqual(M.koch_chars(2), ["K", "M"])
        self.assertFalse(M.KOCH_ORDER["verified"])
        self.assertIn("Koch", M.KOCH_ORDER["method"])
        with self.assertRaises(M.MorseError):
            M.koch_chars(1)
        with self.assertRaises(M.MorseError):
            M.koch_exercise(5, seed=None)

    def test_levenshtein_and_cer(self):
        self.assertEqual(M.levenshtein("kitten", "sitting"), 3)
        self.assertEqual(M.levenshtein("", "abc"), 3)
        self.assertEqual(M.levenshtein("abc", "abc"), 0)
        self.assertEqual(M.char_error_rate("KMKMK", "kmkmk"), 0.0)
        self.assertAlmostEqual(M.char_error_rate("KMUR", "KMR"), 0.25)
        self.assertAlmostEqual(M.char_error_rate("AB  CD", "AB CX"), 0.2)
        with self.assertRaises(M.MorseError):
            M.char_error_rate("", "X")


class PhoneticTests(unittest.TestCase):
    def test_callsign(self):
        self.assertEqual(P.spell_callsign("Q1TEST"), "Quebec One Tango Echo Sierra Tango")
        self.assertEqual(P.spell_callsign("q0test/p"),
                         "Quebec Zero Tango Echo Sierra Tango Stroke Papa")
        self.assertEqual(P.spell("359", icao_digits=True), ["Tree", "Fife", "Niner"])
        self.assertEqual(P.spell("AJX"), ["Alfa", "Juliett", "X-ray"])
        self.assertEqual(len(P.LETTERS), 26)
        self.assertEqual(P.unspell("quebec one tango echo sierra tango"), "Q1TEST")
        self.assertEqual(P.unspell(["Alpha", "Niner", "Stroke", "Papa"]), "A9/P")

    def test_errors(self):
        for bad in ("Q1-TEST", "QTEST", "", "Q1/", "Ä1A"):
            with self.subTest(bad):
                with self.assertRaises(P.PhoneticError):
                    P.spell_callsign(bad)
        with self.assertRaises(P.PhoneticError):
            P.spell("A#")
        with self.assertRaises(P.PhoneticError):
            P.unspell("Alfa Banana")


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.doc = Q.load(DEMO)

    def test_demo_catalog(self):
        self.assertEqual(Q.validate(self.doc), [])
        meta = self.doc["catalog"]
        self.assertEqual((meta["licence"], meta["source"], meta["rights_checked"], meta["synthetic"]),
                         ("GPL-3.0-or-later", "DH0KP-BORG synthetic", True, True))
        self.assertEqual({q["category"] for q in self.doc["questions"]}, set(Q.CATEGORIES))

    def test_rights_unchecked_refused(self):
        d = copy.deepcopy(self.doc)
        d["catalog"]["rights_checked"] = False
        with self.assertRaises(Q.CatalogError):
            Q.check(d)
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "c.json"
            p.write_text(json.dumps(d), encoding="utf-8")
            with self.assertRaises(Q.CatalogError):
                Q.load(p)
            loaded = Q.load(p, allow_unchecked_synthetic=True)  # explicit synthetic mode
            self.assertIs(loaded["catalog"]["rights_checked"], False)
        d["catalog"]["synthetic"] = False  # synthetic mode only for synthetic catalogues
        with self.assertRaises(Q.CatalogError):
            Q.check(d, allow_unchecked_synthetic=True)
        with self.assertRaises(Q.CatalogError):
            Q.simulate_exam(d, seed=1, per_category=1, pass_ratio=0.5)

    def test_metadata_rules(self):
        cases = {
            "no source": lambda m: m.pop("source"),
            "bad licence": lambda m: m.update(licence="GPL 3 or so"),
            "unknown licence but checked": lambda m: m.update(licence="unknown"),
            "rights not bool": lambda m: m.update(rights_checked="yes"),
            "bad class": lambda m: m.update({"class": "B"}),
            "no version": lambda m: m.update(version=""),
        }
        for name, change in cases.items():
            with self.subTest(name):
                d = copy.deepcopy(self.doc)
                change(d["catalog"])
                self.assertTrue(Q.validate(d))
        d = copy.deepcopy(self.doc)
        d["catalog"].update(licence="unknown", rights_checked=False)
        self.assertEqual(Q.validate(d), [])
        for ok in ("MIT", "CC-BY-SA-4.0", "GPL-2.0-or-later WITH Classpath-exception-2.0",
                   "(MIT OR Apache-2.0) AND CC0-1.0"):
            self.assertTrue(Q._is_spdx(ok), ok)
        for bad in ("", "MIT OR", "(MIT", "AND", "MIT MIT"):
            self.assertFalse(Q._is_spdx(bad), bad)

    def test_exactly_one_correct_answer(self):
        for n_correct in (0, 2):
            with self.subTest(n_correct):
                d = copy.deepcopy(self.doc)
                for i, o in enumerate(d["questions"][0]["options"]):
                    o["correct"] = i < n_correct
                self.assertTrue(any("exactly one correct" in p for p in Q.validate(d)))
                with self.assertRaises(Q.CatalogError):
                    Q.check(d)
        d = copy.deepcopy(self.doc)
        d["questions"][1]["id"] = d["questions"][0]["id"]
        self.assertTrue(any("duplicate id" in p for p in Q.validate(d)))
        d = copy.deepcopy(self.doc)
        d["questions"][0]["category"] = "politik"
        self.assertTrue(Q.validate(d))

    def test_exam_simulation_deterministic(self):
        a = Q.simulate_exam(self.doc, seed=7, per_category=2, pass_ratio=0.75)
        b = Q.simulate_exam(self.doc, seed=7, per_category=2, pass_ratio=0.75)
        self.assertEqual([q["id"] for q in a.questions], [q["id"] for q in b.questions])
        self.assertEqual(len(a.questions), 6)
        self.assertEqual({q["category"] for q in a.questions}, set(Q.CATEGORIES))
        right = {q["id"]: next(o["id"] for o in q["options"] if o["correct"]) for q in a.questions}
        r = Q.grade(a, right)
        self.assertEqual((r["correct"], r["total"], r["passed"], r["official"]), (6, 6, True, False))
        self.assertIn("not an official", r["note"])
        half = dict(list(right.items())[:4])
        r = Q.grade(a, half)
        self.assertEqual((r["correct"], r["passed"]), (4, False))
        self.assertEqual(len(r["wrong"]), 2)
        with self.assertRaises(Q.CatalogError):
            Q.simulate_exam(self.doc, seed=7, per_category=50, pass_ratio=0.75)
        with self.assertRaises(Q.CatalogError):
            Q.simulate_exam(self.doc, seed=7, per_category=1, pass_ratio=0)
        with self.assertRaises(Q.CatalogError):
            Q.grade(a, {"NOPE": "a"})

    def test_leitner(self):
        plan = Q.LeitnerPlan.for_catalog(self.doc)
        self.assertEqual(len(plan.due(DAY)), len(self.doc["questions"]))
        c = plan.review("T-001", True, DAY)
        self.assertEqual((c.box, c.next_due), (2, DAY + timedelta(days=2)))
        self.assertNotIn("T-001", plan.due(DAY + timedelta(days=1)))
        self.assertIn("T-001", plan.due(DAY + timedelta(days=2)))
        for _ in range(10):
            c = plan.review("T-001", True, DAY)
        self.assertEqual((c.box, c.next_due), (5, DAY + timedelta(days=16)))
        c = plan.review("T-001", False, DAY)
        self.assertEqual((c.box, c.next_due), (1, DAY + timedelta(days=1)))
        self.assertEqual(plan.due(DAY)[0], "B-001")  # lowest box first, then id
        with self.assertRaises(Q.CatalogError):
            plan.review("T-001", True, T0)  # datetime, not a date
        with self.assertRaises(Q.CatalogError):
            plan.review("X-999", True, DAY)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        self.cand = self.lb.add(Entry(kind=Kind.QSO_CANDIDATE, call_raw="q0test", start_utc=T0,
                                      rx_mhz=438.95, tx_mhz=431.35, mode="FM", path=Path.REPEATER,
                                      repeater_id="REPEATER-TEST"))
        self.swl = self.lb.add(Entry(kind=Kind.SWL, call_raw="q1test", start_utc=T0, rx_mhz=145.5))

    def _confirm(self):
        self.lb.confirm_qso(self.cand, operator="op", own_call="N0CALL",
                            at=T0 + timedelta(minutes=5))

    def test_simulation_never_gives_first_contact(self):
        g = G.Progress()
        for i in range(20):
            g.record_simulation("qso_sim", 1.0, DAY, scenario=f"s{i}")
            g.record_practice("morse", 1.0, DAY, wpm=20, effective_wpm=15)
        self.assertEqual(g.real_confirmed, ())
        self.assertEqual(g.stats(), {"practice": 20, "simulation": 20, "real_confirmed": 0})
        b = G.evaluate(g, self.lb)
        self.assertFalse(b["FIRST CONTACT"]["earned"])
        self.assertTrue(b["WORLD EXPLORER"]["earned"])
        self.assertTrue(b["MORSE OPERATOR"]["earned"])
        self.assertFalse(hasattr(g, "record_real"))
        with self.assertRaises(G.ProgressError):
            g.record_simulation("real_confirmed", 1.0, DAY)
        with self.assertRaises(G.ProgressError):
            g.record_simulation("qso_sim", 1.0, DAY, scenario="x", transmitted=True)
        with self.assertRaises(G.ProgressError):
            g.record_practice("morse", 1.0, DAY, wpm=20, ptt=True)

    def test_real_confirmed_only_from_logbook_qso(self):
        g = G.Progress()
        for eid in (self.cand, self.swl, "no-such-id", None):
            with self.subTest(eid):
                with self.assertRaises(G.ProgressError):
                    g.link_real_qso(self.lb, eid)
        self.assertEqual(g.real_confirmed, ())
        self._confirm()
        ref = g.link_real_qso(self.lb, self.cand)
        self.assertEqual(g.link_real_qso(self.lb, self.cand), ref)
        self.assertEqual(g.real_confirmed, (ref,))
        self.assertFalse(G.evaluate(g)["FIRST CONTACT"]["earned"])  # no logbook to check against
        self.assertTrue(G.evaluate(g, self.lb)["FIRST CONTACT"]["earned"])
        self.lb.retract_qso(self.cand, operator="op", reason="test")
        self.assertFalse(G.evaluate(g, self.lb)["FIRST CONTACT"]["earned"])

    def test_badge_rules(self):
        g = G.Progress()
        b = G.evaluate(g, self.lb)
        self.assertEqual(set(b), set(G.BADGES))
        self.assertFalse(any(v["earned"] for v in b.values()))
        self.assertEqual(b["LICENSE READY"]["note"], G.LICENSE_READY_NOTE)
        self.assertIn("not an official", b["LICENSE READY"]["note"])
        for _ in range(3):
            g.record_practice("morse", 0.95, DAY, wpm=20, effective_wpm=8)   # too slow overall
            g.record_practice("band_plan", 0.9, DAY)
            g.record_practice("exam_topic", 0.8, DAY, category="technik")
        for _ in range(9):
            g.record_practice("signal_id", 0.9, DAY)
        for s in (0.9, 0.8, 0.75):
            g.record_simulation("exam", s, DAY, catalog_id="borg-synthetic-demo", catalog_class="N")
        b = G.evaluate(g, self.lb)
        self.assertFalse(b["MORSE OPERATOR"]["earned"])
        self.assertTrue(b["BAND MASTER"]["earned"])
        self.assertTrue(b["ENGINEER"]["earned"])
        self.assertFalse(b["SIGNAL HUNTER"]["earned"])
        self.assertTrue(b["LICENSE READY"]["earned"])
        self.assertEqual(b["LICENSE READY"]["classes"], ["N"])
        self.assertFalse(b["FIRST CONTACT"]["earned"])
        g.record_simulation("exam", 0.5, DAY, catalog_id="borg-synthetic-demo", catalog_class="N")
        self.assertFalse(G.evaluate(g, self.lb)["LICENSE READY"]["earned"])
        for bad in ({"score": 1.5}, {"score": True}, {"on": T0}):
            with self.subTest(bad):
                kw = dict(skill="band_plan", score=1.0, on=DAY)
                kw.update(bad)
                with self.assertRaises(G.ProgressError):
                    g.record_practice(**kw)


class RegistryTests(unittest.TestCase):
    def test_academy_sources_discovered_only(self):
        reg = up.load()
        self.assertEqual(up.validate(reg), [])
        ids = {e["id"] for e in up.by_issue(reg, 52)}
        self.assertEqual(ids, {"50ohm-de", "bnetza-fragenkatalog", "lcwo-net", "ebook2cw",
                               "morse-runner", "rufzxp"})
        for e in up.by_issue(reg, 52):
            with self.subTest(e["id"]):
                self.assertEqual(e["status"], "discovered")
                self.assertEqual(e["issues"], [52, 46])
                self.assertIsNone(e["canonical_url"])
                self.assertIn("URL to be verified", e["notes"])
                self.assertFalse(up.may_integrate(e))


class ProgressPersistenceTests(unittest.TestCase):
    """Saving and loading progress (#52): kinds stay separate, records are checked
    again, real contacts come back only through the logbook."""
    setUp = ProgressTests.setUp          # same synthetic logbook, without rerunning its tests
    _confirm = ProgressTests._confirm

    def sample(self):
        g = G.Progress()
        g.record_practice("morse", 0.95, DAY, wpm=20, effective_wpm=13)
        g.record_practice("exam_topic", 0.8, DAY, category="technik")
        g.record_simulation("qso_sim", 0.9, DAY, scenario="repeater-call")
        g.record_simulation("exam", 0.8, DAY, catalog_id="synthetic-demo", catalog_class="N")
        self._confirm()
        g.link_real_qso(self.lb, self.cand)
        return g

    def test_roundtrip_file(self):
        import os
        g = self.sample()
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "progress.json"
            G.save(g, path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.listdir(d), ["progress.json"])        # no temp file left
            h, skipped = G.load(path, self.lb)
        self.assertEqual(skipped, [])
        self.assertEqual((h.practice, h.simulation, h.real_confirmed),
                         (g.practice, g.simulation, g.real_confirmed))
        self.assertEqual(G.evaluate(h, self.lb), G.evaluate(g, self.lb))

    def test_real_contacts_only_through_the_logbook(self):
        doc = G.to_dict(self.sample())
        h, skipped = G.from_dict(doc)                                  # no logbook
        self.assertEqual((h.real_confirmed, skipped), ((), [self.cand]))
        self.assertFalse(G.evaluate(h)["FIRST CONTACT"]["earned"])
        self.lb.retract_qso(self.cand, "op", "test")
        h, skipped = G.from_dict(doc, self.lb)                         # retracted
        self.assertEqual((h.real_confirmed, skipped), ((), [self.cand]))
        doc["real_confirmed"] = [self.swl, "no-such-entry"]            # not a qso
        h, skipped = G.from_dict(doc, self.lb)
        self.assertEqual(skipped, [self.swl, "no-such-entry"])
        self.assertEqual(len(h.practice), 2)                           # the rest is kept

    def test_records_are_checked_again(self):
        good = G.to_dict(self.sample())

        def bad(change):
            d = copy.deepcopy(good)
            change(d)
            return d
        cases = {
            "ptt detail": lambda d: d["simulation"][0]["details"].update(ptt=True),
            "transmitted": lambda d: d["practice"][0]["details"].update(transmitted=1),
            "score": lambda d: d["practice"][0].update(score=1.5),
            "bool score": lambda d: d["practice"][0].update(score=True),
            "skill kind": lambda d: d["practice"].append(dict(d["simulation"][0])),
            "date": lambda d: d["practice"][0].update(on="27.12.2026"),
            "extra key": lambda d: d["practice"][0].update(who="N0CALL"),
            "top key": lambda d: d.update(name="someone"),
            "format": lambda d: d.update(format="other"),
            "version": lambda d: d.update(version=2),
            "bool version": lambda d: d.update(version=True),
            "ref type": lambda d: d.update(real_confirmed=[1]),
            "list type": lambda d: d.update(practice={}),
            "detail named on": lambda d: d["practice"][0]["details"].update(on="x"),
            "detail named skill": lambda d: d["practice"][0]["details"].update(skill="x"),
            "detail named self": lambda d: d["practice"][0]["details"].update(self="x"),
            "detail named score": lambda d: d["practice"][0]["details"].update(score=1),
            "surrogate scenario": lambda d: d["simulation"][0]["details"].update(scenario="\ud800"),
            "surrogate catalog": lambda d: d["simulation"][1]["details"].update(catalog_id="a\udfff"),
            "surrogate id": lambda d: d.update(real_confirmed=["\ud800"]),
            "huge score": lambda d: d["practice"][0].update(score=10 ** 400),
            "huge wpm": lambda d: d["practice"][0]["details"].update(wpm=10 ** 400),
            "too many": lambda d: d.update(simulation=[d["simulation"][0]] * (G.MAX_RECORDS + 1)),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(G.ProgressError):
                    G.from_dict(bad(change), self.lb)

    def test_unexpected_logbook_error_is_a_progress_error(self):
        from unittest import mock
        doc = G.to_dict(self.sample())
        with mock.patch.object(self.lb, "get", side_effect=RuntimeError("db gone")):
            with self.assertRaisesRegex(G.ProgressError, "cannot be checked"):
                G.from_dict(doc, self.lb)

    def test_surrogates_refused_in_the_live_api(self):
        g = G.Progress()
        with self.assertRaises(G.ProgressError):
            g.record_simulation("qso_sim", 1.0, DAY, scenario="\ud800")
        with self.assertRaises(G.ProgressError):
            g.link_real_qso(self.lb, "\ud800")

    def test_save_never_writes_what_load_refuses(self):
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "progress.json"
            g = self.sample()
            G.save(g, path)
            before = path.read_bytes()
            with mock.patch.object(G, "MAX_FILE", 200):
                with self.assertRaisesRegex(G.ProgressError, "not saved"):
                    G.save(g, path)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(os.listdir(d), ["progress.json"])
            fifo = pathlib.Path(d) / "fifo"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(G.ProgressError, "not a regular file"):
                G.load(fifo)

    def test_live_api_limits(self):
        from unittest import mock
        g = G.Progress()
        with mock.patch.object(G, "MAX_RECORDS", 2):
            g.record_practice("phonetic", 1.0, DAY)
            g.record_practice("phonetic", 1.0, DAY)
            with self.assertRaisesRegex(G.ProgressError, "maximum"):
                g.record_practice("phonetic", 1.0, DAY)
            self.assertEqual(len(g.practice), 2)
        with self.assertRaises(G.ProgressError):
            g.record_simulation("qso_sim", 1.0, DAY, scenario="x" * (G.MAX_TEXT + 1))
        with self.assertRaises(G.ProgressError):
            g.link_real_qso(self.lb, "x" * (G.MAX_TEXT + 1))

    def test_unexpected_error_in_a_record_is_a_progress_error(self):
        from unittest import mock
        doc = G.to_dict(self.sample())
        with mock.patch.object(G, "_activity", side_effect=OverflowError("x")):
            with self.assertRaisesRegex(G.ProgressError, r"practice\[0\]: invalid record"):
                G.from_dict(doc, self.lb)

    def test_bad_files(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "p.json"
            for name, raw, msg in (("dup", b'{"format": 1, "format": 2}', "duplicate key"),
                                   ("nan", b'{"x": NaN}', "non-finite"),
                                   ("deep", b"[" * 100_000, "not valid JSON"),
                                   ("utf8", b"\xff", "not valid JSON"),
                                   ("big", b" " * (G.MAX_FILE + 1), "larger than")):
                with self.subTest(case=name):
                    p.write_bytes(raw)
                    with self.assertRaisesRegex(G.ProgressError, msg):
                        G.load(p)
            with self.assertRaises(G.ProgressError):
                G.load(pathlib.Path(d) / "missing.json")

    def test_leftover_temp_file_does_not_block_saving(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "progress.json"
            with mock.patch("secrets.token_hex", return_value="0" * 16):
                (pathlib.Path(d) / ("progress.json.tmp-" + "0" * 16)).write_text("crash")
                with self.assertRaises(FileExistsError):
                    G.save(G.Progress(), path)                 # same suffix: refused, not reused
            G.save(G.Progress(), path)                         # a new random suffix works
            self.assertEqual(G.load(path)[0].stats(),
                             {"practice": 0, "simulation": 0, "real_confirmed": 0})

    def test_save_syncs_the_directory(self):
        from unittest import mock
        import os
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "progress.json"
            with mock.patch.object(G, "_fsync_dir", wraps=G._fsync_dir) as sync:
                G.save(G.Progress(), path)
            sync.assert_called_once_with(os.path.abspath(d))

    def test_failed_save_keeps_the_old_file(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "progress.json"
            G.save(self.sample(), path)
            before = path.read_bytes()
            with mock.patch("os.fsync", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    G.save(G.Progress(), path)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(sorted(p.name for p in pathlib.Path(d).iterdir()), ["progress.json"])


class QsoSimTests(unittest.TestCase):
    """Simulated QSO scenarios (#52): identification per #51, simulation only."""
    VOICE = ["Q1TEST this is Q0TEST/Trainee, good evening",
             "Thanks, you are 59 here, over",
             "73, Q0TEST/Trainee, out"]

    def test_full_score_and_marked_as_simulation(self):
        r = QS.grade(QS.SCENARIOS["simplex-voice-trainee"], self.VOICE)
        self.assertEqual(r["score"], 1.0)
        self.assertTrue(r["passed"])
        self.assertEqual(r["faults"], [])
        self.assertEqual(r["identifier"], "Q0TEST/Trainee")
        self.assertIs(r["simulated"], True)
        self.assertIs(r["real_operation"], False)
        self.assertIs(r["transmitted"], False)
        self.assertIn("not a real contact", r["note"])
        cw = QS.grade(QS.SCENARIOS["cw-trainee"], ["Q1TEST DE Q0TEST/T K", "UR 5NN 5NN",
                                                   "TU 73 DE Q0TEST/T SK"])
        self.assertEqual(cw["score"], 1.0)
        lic = QS.grade(QS.SCENARIOS["simplex-voice"], ["N0CALL this is Q2TEST", "you are 57",
                                                       "Q2TEST out"])
        self.assertEqual(lic["score"], 1.0)

    def test_suffix_comes_from_identity(self):
        for s in QS.SCENARIOS.values():
            with self.subTest(s.id):
                want = s.own_call + IS.suffix_for(s.emission) if s.trainee else s.own_call
                self.assertEqual(s.own_identifier, want)

    def test_wrong_identifier_forms_are_faults(self):
        sc = QS.SCENARIOS["simplex-voice-trainee"]
        for bad in ("Q0TEST", "Q0TEST/T", "Q0TEST/TRAINEE", "q0test/Trainee", "Q0TEST/Trainee/P",
                    "Q9/Q0TEST/Trainee"):
            with self.subTest(bad):
                turns = [f"Q1TEST this is {bad}", "you are 59", f"73 {bad} out"]
                r = QS.grade(sc, turns)
                self.assertFalse(r["checks"]["opening_identification"])
                self.assertFalse(r["checks"]["closing_identification"])
                self.assertFalse(r["checks"]["no_wrong_identifier"])
                self.assertEqual(r["score"], 0.0)
                self.assertIn(f"wrong identifier {bad!r}, expected 'Q0TEST/Trainee'", r["faults"])
        # A correct identifier does not hide a wrong one in another turn.
        r = QS.grade(sc, self.VOICE[:1] + ["Q0TEST you are 59"] + self.VOICE[2:])
        self.assertTrue(r["checks"]["opening_identification"])
        self.assertFalse(r["checks"]["no_wrong_identifier"])
        self.assertEqual(r["score"], 0.0)   # 4 of 5 checks, still no WORLD EXPLORER credit
        # CW suffix in a voice scenario and the voice suffix in a CW one.
        r = QS.grade(QS.SCENARIOS["cw-trainee"], ["Q1TEST DE Q0TEST/Trainee K", "5NN",
                                                  "Q0TEST/Trainee SK"])
        self.assertFalse(r["checks"]["opening_identification"])
        self.assertFalse(r["checks"]["no_wrong_identifier"])

    def test_missing_elements(self):
        sc = QS.SCENARIOS["simplex-voice-trainee"]
        r = QS.grade(sc, ["this is Q0TEST/Trainee", "good evening", "out"])
        self.assertEqual({k for k, v in r["checks"].items() if not v},
                         {"partner_called", "report_given", "closing_identification"})
        self.assertEqual(r["score"], 0.0)
        self.assertFalse(r["passed"])
        # Identification complete: the other checks are graded.
        r = QS.grade(sc, ["this is Q0TEST/Trainee", "you are 59", "Q0TEST/Trainee out"])
        self.assertEqual((r["score"], r["passed"]), (0.8, False))
        r = QS.grade(sc, ["this is Q0TEST/Trainee", "Q0TEST/Trainee out"])
        self.assertEqual(r["score"], 0.6)
        # A voice report is two digits; 599 or 5NN is not one, nor is 0 in the first place.
        for rep in ("599", "5NN", "09", "60"):
            with self.subTest(rep):
                r = QS.grade(sc, [self.VOICE[0], f"you are {rep}", self.VOICE[2]])
                self.assertFalse(r["checks"]["report_given"])
        r = QS.grade(QS.SCENARIOS["cw-trainee"], ["Q1TEST DE Q0TEST/T", "UR 59",
                                                  "Q0TEST/T SK"])
        self.assertFalse(r["checks"]["report_given"])

    def test_scenarios_are_synthetic_and_checked(self):
        ok = dict(id="x", title="t", emission="voice", own_call="Q0TEST", partner_call="Q1TEST",
                  trainee=True)
        QS.Scenario(**ok)
        for k, v in (("own_call", "DL1ABC"), ("own_call", "DN0TST"), ("partner_call", "Q1test"),
                     ("partner_call", "Q1TEST\n"), ("partner_call", "Q0TEST"),
                     ("emission", "digital"), ("emission", "ssb"), ("trainee", 1),
                     ("id", "X"), ("id", "x\n"), ("title", " "), ("partner_turns", ["a"]),
                     ("partner_turns", ("",))):
            with self.subTest((k, v)):
                with self.assertRaises(QS.SimulationError):
                    QS.Scenario(**dict(ok, **{k: v}))
        with self.assertRaises(QS.SimulationError):
            QS.grade(QS.SCENARIOS["cw-trainee"], "Q1TEST DE Q0TEST/T")
        for bad in ([], [" "], [None], ["x" * (QS.MAX_TURN_LEN + 1)]):
            with self.subTest(bad):
                with self.assertRaises(QS.SimulationError):
                    QS.grade(QS.SCENARIOS["cw-trainee"], bad)
        with self.assertRaises(QS.SimulationError):
            QS.grade(QS.SCENARIOS["cw-trainee"], ["x"] * (QS.MAX_TURNS + 1))
        with self.assertRaises(QS.SimulationError):
            QS.grade("cw-trainee", [])

    def test_record_only_as_simulation(self):
        g = G.Progress()
        r = QS.grade(QS.SCENARIOS["simplex-voice-trainee"], self.VOICE)
        a = QS.record(g, r, DAY)
        self.assertEqual((a.kind, a.skill, a.score, a.get("scenario")),
                         ("simulation", "qso_sim", 1.0, "simplex-voice-trainee"))
        self.assertEqual(g.stats(), {"practice": 0, "simulation": 1, "real_confirmed": 0})
        self.assertFalse(G.evaluate(g, Logbook())["FIRST CONTACT"]["earned"])
        for k, v in (("simulated", False), ("real_operation", True), ("transmitted", True),
                     ("scenario", None)):
            with self.subTest(k):
                with self.assertRaises(QS.SimulationError):
                    QS.record(g, dict(r, **{k: v}), DAY)
        with self.assertRaises(QS.SimulationError):
            QS.record(g, {k: v for k, v in r.items() if k != "transmitted"}, DAY)
        self.assertEqual(g.stats()["simulation"], 1)

    def test_no_hardware_or_network_imports(self):
        src = (ROOT / "src" / "borg" / "academy" / "qso_sim.py").read_text(encoding="utf-8")
        imports = {line.split()[1] for line in src.splitlines()
                   if line.startswith(("import ", "from "))}
        self.assertEqual(imports, {"__future__", "datetime", "re", "dataclasses",
                                   "borg.identity.session"})


if __name__ == "__main__":
    unittest.main()
