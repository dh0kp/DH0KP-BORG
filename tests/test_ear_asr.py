# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ASR transcript segment v1 and adapters (#277, ADR-0021 step 3).

Synthetic fixtures only (tests/fixtures/asr/README.md); no engine, no model, no audio
device. Callsigns are invented (Q series, N0CALL)."""
import ast
import copy
import hashlib
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import asr, candidates  # noqa: E402
from borg.ear.exchange import extract  # noqa: E402
from borg.logbook import Kind, Logbook, adif, heard  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "asr"
MODEL = hashlib.sha256(b"synthetic model file").hexdigest()
AUDIO = hashlib.sha256(b"synthetic audio file").hexdigest()
META = dict(engine_version="1.9.6", model_id="ggml-base", model_sha256=MODEL, audio_sha256=AUDIO)
START = "2026-12-31T18:00:00Z"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def calls(seg):
    return [c.call for c in candidates(asr.pairs(seg))]


class WhisperTests(unittest.TestCase):
    def test_full_json_joins_tokens_into_words(self):
        segs = asr.from_whisper_cpp(load("whisper-cpp-full.json"), **META)
        self.assertEqual(len(segs), 2)
        for s in segs:
            self.assertEqual(asr.validate(s), [])
        a, b = segs
        self.assertEqual(a["text"], "CQ CQ hier ist Quebec eins Alfa Bravo Charlie")
        self.assertEqual((a["t0_s"], a["t1_s"]), (0.0, 3.6))
        q = a["words"][4]
        self.assertEqual(q, {"text": "Quebec", "t0_s": 1.5, "t1_s": 1.9, "confidence": 0.88})
        self.assertEqual(a["confidence"], 0.86)
        self.assertEqual(a["engine"], {"id": "whisper.cpp", "version": "1.9.6"})
        self.assertEqual(a["provenance"], {"source": "asr", "operator_confirmed": False})
        self.assertEqual(b["words"][0]["text"], "N0CALL")
        self.assertEqual(b["words"][-1]["text"], "neun.")
        self.assertEqual(calls(a), ["Q1ABC"])
        self.assertEqual(calls(b), ["N0CALL", "Q2XYZ"])
        [report] = extract(asr.text(b), mode="phone")
        self.assertEqual((report.kind, report.value), ("report", "59"))

    def test_plain_json_has_words_without_time_or_confidence(self):
        a, b = asr.from_whisper_cpp(load("whisper-cpp-plain.json"), **META, offset_s=10)
        self.assertEqual((a["t0_s"], a["t1_s"]), (10.0, 13.6))
        self.assertIsNone(a["confidence"])
        self.assertTrue(all(w["t0_s"] is None and w["confidence"] is None for w in a["words"]))
        self.assertEqual(asr.pairs(a)[0], "CQ")          # bare word: 1.0, as typed text
        self.assertEqual(calls(a), ["Q1ABC"])
        self.assertEqual(calls(b), ["N0CALL", "Q2XYZ"])

    def test_bad_input_is_refused(self):
        good = load("whisper-cpp-full.json")
        for name, mutate in [
            ("no transcription", lambda d: d.pop("transcription")),
            ("negative offset", lambda d: d["transcription"][0]["offsets"].update({"from": -1})),
            ("p out of range", lambda d: d["transcription"][0]["tokens"][1].update({"p": 1.5})),
            ("token without offsets", lambda d: d["transcription"][0]["tokens"][1].pop("offsets")),
            ("tokens not a list", lambda d: d["transcription"][0].update({"tokens": {}})),
        ]:
            with self.subTest(name):
                d = copy.deepcopy(good)
                mutate(d)
                with self.assertRaises(ValueError):
                    asr.from_whisper_cpp(d, **META)
        with self.assertRaises(ValueError):
            asr.from_whisper_cpp(good, **dict(META, model_sha256="abc"))

    def test_only_control_tokens_give_no_segment(self):
        d = {"transcription": [{"offsets": {"from": 0, "to": 100}, "text": "",
                                "tokens": [{"text": "[_BEG_]", "offsets": {"from": 0, "to": 0}, "p": 1.0}]}]}
        self.assertEqual(asr.from_whisper_cpp(d, **META), [])


class VoskTests(unittest.TestCase):
    def test_words_with_times_and_confidence(self):
        [s] = asr.from_vosk(load("vosk-words.json"), **dict(META, engine_version="0.3.50",
                                                            model_id="vosk-model-small-de-0.15"))
        self.assertEqual(asr.validate(s), [])
        self.assertEqual(s["engine"]["id"], "vosk")
        self.assertEqual((s["t0_s"], s["t1_s"], s["confidence"]), (0.3, 3.81, 0.83))
        self.assertEqual(calls(s), ["Q3ABC"])
        [c] = candidates(asr.pairs(s))
        self.assertEqual(c.confidence, 0.83)

    def test_text_only(self):
        [s] = asr.from_vosk(load("vosk-text.json"), **META)
        self.assertIsNone(s["confidence"])
        self.assertEqual(calls(s), ["Q4KLM"])

    def test_empty_partial_and_alternatives(self):
        self.assertEqual(asr.from_vosk({"text": ""}, **META), [])
        self.assertEqual(asr.from_vosk({"result": [], "text": ""}, **META), [])
        for bad in ({"partial": "quebec"}, {"alternatives": []}, {"result": [{"word": "x"}]},
                    {"result": [{"word": "x", "start": 2, "end": 1, "conf": 1}]}, {}, []):
            with self.subTest(bad):
                with self.assertRaises(ValueError):
                    asr.from_vosk(bad, **META)


class ContractTests(unittest.TestCase):
    def good(self):
        return asr.from_vosk(load("vosk-words.json"), **META)[0]

    def test_rejects_malformed_segments(self):
        for name, mutate in [
            ("confirmed", lambda s: s["provenance"].update({"operator_confirmed": True})),
            ("other source", lambda s: s["provenance"].update({"source": "manual"})),
            ("status", lambda s: s.update({"status": "confirmed"})),
            ("extra field", lambda s: s.update({"transcript_file": "x"})),
            ("text mismatch", lambda s: s.update({"text": "something else"})),
            ("word with space", lambda s: s["words"][0].update({"text": "a b"})),
            ("one time only", lambda s: s["words"][0].update({"t1_s": None})),
            ("reversed times", lambda s: s.update({"t0_s": 9.0})),
            ("bad hash", lambda s: s["audio"].update({"sha256": "X" * 64})),
            ("no words", lambda s: s.update({"words": [], "text": ""})),
            ("conf > 1", lambda s: s["words"][0].update({"confidence": 2})),
            ("bool conf", lambda s: s.update({"confidence": True})),
        ]:
            with self.subTest(name):
                s = self.good()
                mutate(s)
                self.assertTrue(asr.validate(s), name)
        self.assertTrue(asr.validate([]))

    def test_schema_file_matches(self):
        s = json.loads((ROOT / "contracts/asr-transcript-segment.v1.schema.json").read_text())
        self.assertEqual(set(s["required"]), asr.TOP)
        self.assertFalse(s["additionalProperties"])
        self.assertEqual(s["properties"]["status"], {"const": "candidate"})
        prov = s["properties"]["provenance"]["properties"]
        self.assertEqual(prov, {"source": {"const": "asr"}, "operator_confirmed": {"const": False}})
        for key, fields in (("provenance", asr.PROVENANCE), ("engine", asr.ENGINE),
                            ("model", asr.MODEL), ("audio", asr.AUDIO)):
            self.assertEqual(set(s["properties"][key]["required"]), fields, key)
            self.assertFalse(s["properties"][key]["additionalProperties"], key)
        words = s["properties"]["words"]
        self.assertEqual(words["maxItems"], asr.MAX_WORDS)
        self.assertEqual(set(words["items"]["required"]), asr.WORD)

    def test_stdlib_only_no_audio_or_network(self):
        tree = ast.parse((ROOT / "src/borg/ear/asr.py").read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "hashlib", "math", "re"})


class EngineTests(unittest.TestCase):
    PCM = b"\x00\x01" * 800

    def test_fake_engine(self):
        eng = asr.FakeEngine([("Quebec", 0.9, 0.1, 0.4), ("one", 0.8, 0.5, 0.7),
                              ("Alfa Bravo Charlie", 0.95, 0.8, 1.6)])
        [s] = asr.transcribe(eng, self.PCM, 16000)
        self.assertEqual(s["audio"]["sha256"], hashlib.sha256(self.PCM).hexdigest())
        self.assertEqual(len(s["words"]), 5)
        self.assertEqual(calls(s), ["Q1ABC"])
        self.assertEqual(asr.transcribe(asr.FakeEngine([]), self.PCM, 16000), [])

    def test_engine_failures_raise_asr_error(self):
        class Broken:
            id = "broken"

            def transcribe(self, pcm, rate):
                raise RuntimeError("model missing")

        class WrongHash(asr.FakeEngine):
            def transcribe(self, pcm, rate):
                return super().transcribe(b"other", rate)

        class Garbage:
            def transcribe(self, pcm, rate):
                return [{"text": "Q1ABC"}]

        for eng in (Broken(), WrongHash([("x", 1.0, 0, 1)]), Garbage()):
            with self.subTest(type(eng).__name__):
                with self.assertRaises(asr.AsrError):
                    asr.transcribe(eng, self.PCM, 16000)
        with self.assertRaises(ValueError):
            asr.transcribe(asr.FakeEngine([]), b"\x00", 16000)
        with self.assertRaises(ValueError):
            asr.transcribe(asr.FakeEngine([]), self.PCM, 0)


class LogbookTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook(":memory:")
        self.segs = asr.from_whisper_cpp(load("whisper-cpp-full.json"), **META)

    def tearDown(self):
        self.lb.close()

    def test_entries_are_unconfirmed_swl_per_segment(self):
        es = heard.entries_from_segments(self.segs, START, rx_mhz=145.5, mode="FM")
        self.assertEqual([e.call for e in es], ["Q1ABC", "N0CALL", "Q2XYZ"])
        self.assertTrue(all(e.kind is Kind.SWL and e.source == "asr" and e.call_checked_by is None
                            for e in es))
        self.assertEqual(es[0].start_utc.isoformat(), "2026-12-31T18:00:00+00:00")
        self.assertEqual(es[1].start_utc.isoformat(), "2026-12-31T18:00:03+00:00")
        self.assertTrue(es[0].notes.startswith(f"asr whisper.cpp 1.9.6, model ggml-base sha256 "
                                               f"{MODEL[:12]}, segment 0: transcript words 4..8"))
        self.assertTrue(all(len(e.notes) <= heard.MAX_NOTE for e in es))
        self.assertNotIn("hier ist", " ".join(e.notes for e in es))   # no transcript text

    def test_record_then_export_only_after_confirm(self):
        ids = heard.record_segments(self.lb, self.segs, START, rx_mhz=145.5, mode="FM")
        self.assertEqual(len(ids), 3)
        self.assertEqual(heard.record_segments(self.lb, self.segs, START, rx_mhz=145.5, mode="FM"), [])
        self.assertNotIn("Q1ABC", adif.export(self.lb.entries()))
        self.lb.confirm_swl(ids[0], "op")
        out = adif.export(self.lb.entries())
        self.assertIn("Q1ABC", out)
        self.assertNotIn("Q2XYZ", out)

    def test_dry_run_plan_writes_nothing(self):
        planned = heard.plan_segments(self.lb, self.segs, START)
        self.assertEqual([s for _, s in planned], ["new", "new", "new"])
        self.assertEqual(self.lb.entries(), [])

    def test_invalid_segment_is_refused(self):
        bad = copy.deepcopy(self.segs)
        bad[0]["provenance"]["operator_confirmed"] = True
        with self.assertRaises(ValueError):
            heard.entries_from_segments(bad, START)
        with self.assertRaises(ValueError):
            heard.entries_from_segments(self.segs, "2026-12-31T18:00:00")   # no offset


if __name__ == "__main__":
    unittest.main()
