# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RX decode event v1 (#20, ADR-0018): synthetic audio only."""
import ast
import copy
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.academy import morse  # noqa: E402
from borg.ear import events as E  # noqa: E402
from borg.ear.cw import CwDecoder  # noqa: E402

T0 = 1798455599.58          # a segment start (UTC epoch seconds)


def decode(text="DB0SE", wpm=20):
    pcm = morse.tone_pcm16([(False, 400)] + morse.keying_plan(text, morse.Timing(wpm))
                           + [(False, 2500)], 16000, 800, 0.5)
    d = CwDecoder(16000)
    return d, d.feed(0, pcm) + d.flush()


class EventTests(unittest.TestCase):
    def test_builds_a_valid_candidate(self):
        d, ev = decode()
        e = E.cw_event(ev, utc_start=T0, source="rx_monitor", segment_id=1, pitch_hz=d.pitch_hz)
        self.assertEqual(E.validate(e), [])
        self.assertEqual((e["status"], e["kind"], e["result"]["text"]), ("candidate", "cw_decode", "DB0SE"))
        self.assertEqual(e["utc_start"], "2026-12-28T10:59:59.580Z")
        self.assertEqual(e["origin"]["decoder_version"], "1")
        self.assertEqual(e["result"]["chars"][0]["offset_s"], 0.0)
        self.assertEqual(e["quality"], {"unknown_chars": 0, "uncertain_start": False, "masked_marks": 0,
                                        "frames_lost": 0, "carriers": 0})

    def test_unknown_radio_values_stay_null(self):
        d, ev = decode()
        e = E.cw_event(ev, utc_start=T0, source="rx_monitor")
        self.assertEqual(set(e["radio"].values()), {None})
        self.assertIsNone(e["segment_id"])

    def test_radio_values_need_their_configuration(self):
        _, ev = decode()
        with self.assertRaises(ValueError):
            E.cw_event(ev, utc_start=T0, source="rx_monitor", radio={"frequency_hz": 145_650_000})
        e = E.cw_event(ev, utc_start=T0, source="rx_monitor",
                       radio={"frequency_hz": 145_650_000, "mode": "FM",
                              "config_source": "contracts/station/repeaters.v1.json"})
        self.assertEqual(E.validate(e), [])
        with self.assertRaises(ValueError):
            E.cw_event(ev, utc_start=T0, source="rx_monitor", radio={"callsign": "DB0SE"})

    def test_same_decode_same_id(self):
        _, ev = decode()
        a = E.cw_event(ev, utc_start=T0, source="rx_monitor", segment_id=3)
        b = E.cw_event(ev, utc_start=T0, source="rx_monitor", segment_id=3)
        c = E.cw_event(ev, utc_start=T0 + 1, source="rx_monitor", segment_id=3)
        self.assertEqual(a["event_id"], b["event_id"])
        self.assertNotEqual(a["event_id"], c["event_id"])

    def test_very_fast_marks_are_kept(self):
        # Speech or noise can give 15 ms dots and 35 ms dashes: about 120 WPM. A measured
        # value is kept, not refused. Decoder events as CwDecoder emits them (wpm 1.2 / u).
        ev = [{"kind": "char", "t": 0.1, "text": "E", "code": ".", "known": True,
               "wpm": round(1.2 / 0.01, 1), "snr_db": 20.0},
              {"kind": "pause", "t": 0.2, "forced": False, "word_gap": True}]
        e = E.cw_event(ev, utc_start=T0, source="rx_monitor")
        self.assertEqual(e["result"]["wpm"], 120.0)
        self.assertEqual(E.validate(e), [])

    def test_uncertain_start_of_a_later_group_counts(self):
        ev = [{"kind": "char", "t": 0.0, "text": "D", "code": "-..", "known": True, "wpm": 20.0, "snr_db": 30.0},
              {"kind": "pause", "t": 0.5, "forced": False, "word_gap": True},
              {"kind": "char", "t": 3.0, "text": "I", "code": "..", "known": True, "wpm": 20.0,
               "snr_db": 30.0, "uncertain_start": True},
              {"kind": "pause", "t": 3.5, "forced": False, "word_gap": True}]
        e = E.cw_event(ev, utc_start=T0, source="rx_monitor")
        self.assertTrue(e["quality"]["uncertain_start"])
        self.assertEqual([c["uncertain_start"] for c in e["result"]["chars"]], [False, True])

    def test_type_errors_are_not_converted(self):
        _, ev = decode()
        for kw in ({"segment_id": True}, {"segment_id": 3.7}, {"frames_lost": 2.5}, {"frames_lost": True}):
            with self.assertRaises(ValueError, msg=kw):
                E.cw_event(ev, utc_start=T0, source="rx_monitor", **kw)

    def test_no_characters_no_event(self):
        self.assertIsNone(E.cw_event([], utc_start=T0, source="rx_monitor"))

    def test_validator_refuses(self):
        _, ev = decode()
        good = E.cw_event(ev, utc_start=T0, source="rx_monitor")
        for mutate in (lambda e: e.update(status="confirmed"),
                       lambda e: e.update(callsign="DB0SE"),
                       lambda e: e.update(utc_start="2026-12-28T10:59:59"),
                       lambda e: e.update(utc_start="Z"),
                       lambda e: e.update(utc_start="2026-13-28T10:59:59Z"),
                       lambda e: e.update(event_id=e["event_id"].replace("-", "")),
                       lambda e: e.update(event_id="{" + e["event_id"] + "}"),
                       lambda e: e["result"].update(wpm=0),
                       lambda e: e["radio"].update(frequency_hz=145.65),
                       lambda e: e["radio"].update(mode="FM"),               # no config_source
                       lambda e: e["result"]["chars"][0].update(code="x"),
                       lambda e: e["quality"].update(frames_lost=-1),
                       lambda e: e["quality"].update(uncertain_start=1)):
            e = copy.deepcopy(good)
            mutate(e)
            self.assertTrue(E.validate(e), e)

    def test_schema_file_matches(self):
        s = json.loads((ROOT / "contracts/rx-decode-event.v1.schema.json").read_text())
        self.assertEqual(set(s["required"]), E.TOP)
        self.assertFalse(s["additionalProperties"])
        self.assertEqual(s["properties"]["status"], {"const": "candidate"})
        for key, fields in (("origin", E.ORIGIN), ("radio", E.RADIO), ("result", E.RESULT),
                            ("quality", E.QUALITY)):
            self.assertEqual(set(s["properties"][key]["required"]), fields, key)
            self.assertFalse(s["properties"][key]["additionalProperties"], key)
        chars = s["properties"]["result"]["properties"]["chars"]["items"]
        self.assertEqual(set(chars["required"]), E.CHAR)

    def test_rx_only_imports(self):
        tree = ast.parse((ROOT / "src/borg/ear/events.py").read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "math", "re", "uuid", "datetime", "borg.ear.cw"})


if __name__ == "__main__":
    unittest.main()
