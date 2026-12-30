# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""UV-5R raw image -> channel list via upstream CHIRP (#207 A). Runs without CHIRP; the real
decode test runs only where the pinned CHIRP is importable. Synthetic images only."""
import builtins
import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
import warnings
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from borg import radio_clone, radio_image  # noqa: E402
import radio_image as radio_image_cli  # noqa: E402

UNIQUE = b"BFB298"                           # fits only CHIRP's UV-5R (#252)
IDENT = bytes.fromhex("aa000000000000dd")        # synthetic, only the 0xDD end is checked
HAVE_CHIRP = importlib.util.find_spec("chirp") is not None
NO_CHIRP = {m: None for m in ("chirp", "chirp.directory", "chirp.memmap", "chirp.drivers",
                              "chirp.drivers.uv5r")}


def blank(fw=b"SYNTH-N5RV"):
    img = bytearray(IDENT + b"\xff" * (radio_clone.IMAGE_SIZE - 8))
    img[radio_image.FW_OFFSET:radio_image.FW_OFFSET + len(fw)] = fw
    return bytes(img)


@contextlib.contextmanager
def keep_underscore():
    had, old = hasattr(builtins, "_"), getattr(builtins, "_", None)
    try:
        yield
    finally:
        if had:
            builtins._ = old
        elif hasattr(builtins, "_"):
            del builtins._


def mem(number, empty=False, **kw):
    m = dict(number=number, empty=empty, name="", freq=0, duplex="", offset=0, tmode="",
             rtone=88.5, ctone=88.5, dtcs=23, rx_dtcs=23, dtcs_polarity="NN", cross_mode="Tone->Tone",
             mode="FM", power=None, skip="")
    m.update(kw)
    return types.SimpleNamespace(**m)


class FakeRadio:
    VENDOR, MODEL = "Fake", "UV-5R"
    MEMS = {0: mem(0, name="RPT   ", freq=145_600_000, duplex="-", offset=600_000, tmode="Tone",
                   rtone=71.9, mode="NFM", power="Low", skip="S"),
            1: mem(1, freq=433_500_000),
            2: mem(2, empty=True),
            3: mem(3, freq=145_500_000, duplex="split", offset=435_000_000, tmode="DTCS", dtcs=754,
                   rx_dtcs=754, power="High"),
            4: mem(4, freq=446_006_250, duplex="off", offset=0)}
    seen = None

    def __init__(self, mmap):
        type(self).seen = mmap

    @classmethod
    def match_model(cls, data, filename):
        return b"N5RV" in data

    def get_features(self):
        return types.SimpleNamespace(memory_bounds=(0, 4))

    def get_memory(self, n):
        return self.MEMS[n]


class Other(FakeRadio):
    MODEL = "UV-82"

    @classmethod
    def match_model(cls, data, filename):
        raise RuntimeError("detection failed")    # must count as no match


FAKE = types.SimpleNamespace(classes=[Other, FakeRadio], MemoryMapBytes=lambda b: ("mmap", b),
                             commit=None)


class RegistryTests(unittest.TestCase):
    def test_pinned_commit_matches_registry_gate(self):
        from borg import upstream
        e, = [x for x in upstream.load()["entries"] if x["id"] == "kk7ds-chirp"]
        self.assertTrue(upstream.may_integrate(e))       # ADR-0005: used only from approved-for-simulation
        self.assertEqual(e["upstream"]["pinned_commit"], radio_image.CHIRP_COMMIT)
        self.assertIn(radio_image.CHIRP_COMMIT, e["pinned_version"])


class CheckImageTests(unittest.TestCase):
    def test_valid_image_facts(self):
        f = radio_image.check_image(blank())
        self.assertEqual(f["size"], 0x1948)
        self.assertEqual(f["ident"], IDENT.hex())
        self.assertEqual(f["firmware"], "SYNTH-N5RV")
        self.assertEqual(len(f["sha256"]), 64)
        self.assertEqual(radio_image.FW_OFFSET, 0x1838)
        self.assertIsNone(radio_image.check_image(blank(fw=b""))["firmware"])

    def test_wrong_size_and_ident_rejected(self):
        for data in (b"", blank()[:-1], blank() + b"\x00", blank()[:0x1808]):
            with self.subTest(len(data)), self.assertRaisesRegex(radio_image.ImageError, "bytes"):
                radio_image.check_image(data)
        bad = b"\xaa" * 8 + blank()[8:]
        with self.assertRaisesRegex(radio_image.ImageError, "ident"):
            radio_image.check_image(bad)

    def test_size_checked_before_chirp_is_needed(self):
        with mock.patch.dict(sys.modules, NO_CHIRP), keep_underscore():
            with self.assertRaises(radio_image.ImageError):
                radio_image.decode(b"\xff" * 10)


class ChirpMissingTests(unittest.TestCase):
    def test_clear_message_with_pinned_install(self):
        with mock.patch.dict(sys.modules, NO_CHIRP), keep_underscore():
            with self.assertRaises(radio_image.ChirpMissing) as cm:
                radio_image.decode(blank())
        msg = str(cm.exception)
        self.assertIn("CHIRP is not importable", msg)
        self.assertIn("git+https://github.com/kk7ds/chirp@" + radio_image.CHIRP_COMMIT, msg)
        self.assertIn("virtual environment", msg)

    def test_cli_exit_2_without_chirp_and_on_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "x.img"
            p.write_bytes(blank())
            for args in ([str(p)], [str(pathlib.Path(d) / "missing.img")]):
                err = io.StringIO()
                with self.subTest(args), mock.patch.dict(sys.modules, NO_CHIRP), keep_underscore(), \
                        contextlib.redirect_stderr(err):
                    self.assertEqual(radio_image_cli.main(args), 2)
                self.assertTrue(err.getvalue().startswith("radio_image: "))


class FakeDriverTests(unittest.TestCase):
    def test_json_shape_is_configuration(self):
        res = radio_image.decode(blank(), chirp=FAKE)
        self.assertEqual(json.loads(json.dumps(res)), res)
        self.assertEqual(res["schema"], "borg.radio-image.channels.v1")
        self.assertEqual(res["kind"], "configuration")
        self.assertIs(res["live"], False)
        self.assertIn("Not the radio's active channel", res["note"])
        self.assertEqual(res["decoder"], {"upstream": "kk7ds-chirp", "pinned": radio_image.CHIRP_COMMIT,
                                          "installed": None, "driver": "chirp.drivers.uv5r",
                                          "vendor": "Fake", "model": "UV-5R"})
        self.assertEqual(FakeRadio.seen, ("mmap", blank()))
        self.assertEqual(res["bounds"], [0, 4])
        self.assertEqual(res["empty"], 1)
        self.assertEqual([c["number"] for c in res["channels"]], [0, 1, 3, 4])
        keys = {"number", "name", "rx_freq_hz", "duplex", "offset_hz", "tx_freq_hz", "tmode", "rtone_hz",
                "ctone_hz", "dtcs", "rx_dtcs", "dtcs_polarity", "cross_mode", "mode", "power", "skip"}
        for c in res["channels"]:
            self.assertEqual(set(c), keys)
        c0, c1, c3, c4 = res["channels"]
        self.assertEqual((c0["name"], c0["rx_freq_hz"], c0["duplex"], c0["offset_hz"], c0["tx_freq_hz"]),
                         ("RPT", 145_600_000, "-", 600_000, 145_000_000))
        self.assertEqual((c0["tmode"], c0["rtone_hz"], c0["mode"], c0["power"], c0["skip"]),
                         ("Tone", 71.9, "NFM", "Low", "S"))
        self.assertEqual((c1["tx_freq_hz"], c1["power"], c1["skip"]), (433_500_000, None, ""))
        self.assertEqual((c3["duplex"], c3["offset_hz"], c3["tx_freq_hz"], c3["dtcs"]),
                         ("split", 0, 435_000_000, 754))
        self.assertEqual((c4["duplex"], c4["tx_freq_hz"]), ("off", None))   # TX inhibited

    def test_model_choice(self):
        self.assertEqual(radio_image.decode(blank(), model="UV-82", chirp=FAKE)["decoder"]["model"], "UV-82")
        with self.assertRaisesRegex(radio_image.ImageError, "no model 'X'.*UV-5R, UV-82"):
            radio_image.decode(blank(), model="X", chirp=FAKE)
        with self.assertRaisesRegex(radio_image.ImageError, "recognises no UV-5R model"):
            radio_image.decode(blank(fw=b"UNKNOWN"), chirp=FAKE)


M291 = bytes.fromhex("50bbff20120725")       # the magics as in radio_clone.MAGICS
MORIG = bytes.fromhex("50bbff0125984d")
M82 = bytes.fromhex("50bbff20130105")


def family(name, model, basetype, idents):
    """A synthetic class shaped like CHIRP's uv5r classes: substring match on the firmware field."""
    def match_model(cls, data, filename):
        fw = data[radio_image.FW_OFFSET:radio_image.FW_OFFSET + radio_image.FW_LEN]
        return len(data) == radio_clone.IMAGE_SIZE and any(b in fw for b in cls._basetype)
    return type(name, (FakeRadio,), {"VENDOR": "Synth", "MODEL": model, "_basetype": basetype,
                                     "_idents": idents, "match_model": classmethod(match_model)})


UV5R = family("UV5R", "UV-5R", [b"BFB", b"N5RV"], [M291, MORIG])
F8HP = family("F8HP", "BF-F8HP", [b"N5RV"], [M291])
X3 = family("X3", "UV-82X3", [b"HN5RV01"], [M82])
FAMILY = types.SimpleNamespace(classes=[Other, UV5R, X3, F8HP], MemoryMapBytes=lambda b: ("mmap", b),
                               commit=None)


class AmbiguityTests(unittest.TestCase):
    """#252: one firmware string can fit several CHIRP models (substring match); never pick silently."""

    def test_hn5rv011_fits_three_models(self):
        c = radio_image.candidates(blank(fw=b"HN5RV011"), chirp=FAMILY)
        self.assertEqual([x["model"] for x in c], ["UV-5R", "UV-82X3", "BF-F8HP"])
        self.assertEqual(c[0]["basetype_hits"], ["N5RV"])
        self.assertEqual(c[1]["basetype_hits"], ["HN5RV01"])
        self.assertIsNone(c[0]["handshake"])
        self.assertEqual(c[1]["idents"], [M82.hex()])

    def test_ambiguous_image_is_refused_without_model(self):
        with self.assertRaisesRegex(radio_image.ImageError, "several CHIRP models.*UV-5R, UV-82X3, BF-F8HP"):
            radio_image.decode(blank(fw=b"HN5RV011"), chirp=FAMILY)

    def test_magic_narrows_but_may_leave_two(self):
        c = radio_image.candidates(blank(fw=b"HN5RV011"), chirp=FAMILY, magic=M291)
        self.assertEqual([(x["model"], x["handshake"]) for x in c],
                         [("UV-5R", True), ("UV-82X3", False), ("BF-F8HP", True)])
        with self.assertRaisesRegex(radio_image.ImageError, "UV-5R, BF-F8HP"):
            radio_image.decode(blank(fw=b"HN5RV011"), chirp=FAMILY, magic=M291)
        res = radio_image.decode(blank(fw=b"HN5RV011"), chirp=FAMILY, magic=M82)
        self.assertEqual(res["decoder"]["model"], "UV-82X3")
        res = radio_image.decode(blank(fw=b"HN5RV011"), chirp=FAMILY, magic=MORIG)
        self.assertEqual(res["decoder"]["model"], "UV-5R")

    def test_unambiguous_and_explicit(self):
        self.assertEqual(radio_image.decode(blank(fw=b"BFB298"), chirp=FAMILY)["decoder"]["model"], "UV-5R")
        res = radio_image.decode(blank(fw=b"HN5RV011"), model="BF-F8HP", chirp=FAMILY)
        self.assertEqual(res["decoder"]["model"], "BF-F8HP")
        with self.assertRaisesRegex(radio_image.ImageError, "recognises no UV-5R model"):
            radio_image.decode(blank(fw=b"XYZ"), chirp=FAMILY)

    def test_magic_matching_no_candidate_keeps_the_ambiguity(self):
        with self.assertRaisesRegex(radio_image.ImageError, "several"):
            radio_image.decode(blank(fw=b"HN5RV011"), chirp=FAMILY, magic=b"\x00" * 7)

    def test_cli_candidates_and_bad_magic(self):
        with tempfile.TemporaryDirectory() as t:
            f = pathlib.Path(t) / "x.img"
            f.write_bytes(blank(fw=b"HN5RV011"))
            out = io.StringIO()
            with mock.patch.object(radio_image, "load_chirp", return_value=FAMILY), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(radio_image_cli.main([str(f), "--candidates", "--magic", M291.hex()]), 0)
            res = json.loads(out.getvalue())
            self.assertEqual(res["schema"], "borg.radio-image.candidates.v1")
            self.assertEqual(len(res["candidates"]), 3)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(radio_image_cli.main([str(f), "--magic", "zz"]), 2)
                self.assertEqual(radio_image_cli.main([str(f), "--candidates", "--diff", str(f)]), 2)
                self.assertEqual(radio_image_cli.main([str(f), "--diff", str(f), "--bytes", "--magic", "00"]), 2)


class SequenceTests(unittest.TestCase):
    """#252 test window: a row of images read in order, one change per step, compared bit by bit."""

    def _img(self, **pokes):
        img = bytearray(blank())
        for off, v in pokes.items():
            img[int(off[1:])] = v
        return bytes(img)

    def test_bits_and_addresses(self):
        a, b = blank(), self._img(o3860=0x05, o3879=0x80)
        ch = radio_image.bit_changes(a, b)
        self.assertEqual([(c["offset"], c["address"], c["address_hex"]) for c in ch],
                         [(3860, 0x0F0C, "0x0F0C"), (3879, 0x0F1F, "0x0F1F")])
        self.assertEqual((ch[0]["old"], ch[0]["new"], ch[0]["bits"]), ("11111111", "00000101", [7, 6, 5, 4, 3, 1]))
        self.assertEqual(ch[1]["bits"], [7, 6, 5, 4, 3, 2, 1, 0][1:])      # 0xff -> 0x80: bits 6..0
        aux = radio_clone.IMAGE_SIZE - 1
        self.assertEqual(radio_image.bit_changes(a, self._img(**{f"o{aux}": 0}))[0]["address"], 0x1FFF)
        self.assertIsNone(radio_image.bit_changes(a, self._img(o0=0x00))[0]["address"])   # inside the ident

    def test_sequence_steps_and_undo(self):
        base = blank()
        one = self._img(o3879=0x7F)
        two = self._img(o3879=0x7F, o3900=0x00)
        r = radio_image.sequence([("0.img", base), ("1.img", one), ("2.img", two), ("3.img", base)])
        self.assertEqual(r["schema"], "borg.radio-image.sequence.v1")
        self.assertEqual([s["bytes_changed"] for s in r["steps"]], [1, 1, 2])
        self.assertEqual(r["steps"][1]["changes"][0]["offset"], 3900)       # only what changed in this step
        self.assertEqual([s["equals_earlier"] for s in r["steps"]], [None, None, "0.img"])
        self.assertEqual(json.loads(json.dumps(r)), r)

    def test_sequence_needs_two_valid_images(self):
        with self.assertRaises(radio_image.ImageError):
            radio_image.sequence([("0.img", blank())])
        with self.assertRaises(radio_image.ImageError):
            radio_image.sequence([("0.img", blank()), ("1.img", b"short")])

    def test_cli_sequence(self):
        with tempfile.TemporaryDirectory() as t:
            fs = []
            for k, img in enumerate((blank(), self._img(o3879=0x7F), blank())):
                f = pathlib.Path(t) / f"{k}.img"
                f.write_bytes(img)
                fs.append(str(f))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(radio_image_cli.main([fs[0], "--sequence", *fs[1:]]), 0)
            res = json.loads(out.getvalue())
            self.assertEqual(res["steps"][1]["equals_earlier"], "0.img")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(radio_image_cli.main([fs[0], "--sequence", fs[1], "--model", "UV-5R"]), 2)


class DiffTests(unittest.TestCase):
    """#207 A: compare two images offline, read only."""

    def test_byte_ranges_map_to_radio_addresses(self):
        a = blank()
        b = bytearray(a)
        b[8 + 0x0010:8 + 0x0014] = b"\x00" * 4            # main area, radio 0x0010..0x0013
        b[8 + 0x1800 + 0x20] = 0x01                          # aux area, radio 0x1EE0
        r = radio_image.byte_ranges(a, bytes(b))
        self.assertEqual(r, [{"offset": 0x18, "length": 4, "address": 0x0010},
                             {"offset": 0x1828, "length": 1, "address": 0x1EE0}])
        self.assertEqual(radio_image.byte_ranges(a, a), [])
        with self.assertRaises(radio_image.ImageError):
            radio_image.byte_ranges(a, a[:-1])

    def test_channel_diff(self):
        old = radio_image.decode(blank(), chirp=FAKE)
        new = json.loads(json.dumps(old))
        new["image"]["sha256"] = "n"
        new["channels"] = [c for c in new["channels"] if c["number"] != 1]           # removed 1
        new["channels"][0]["rx_freq_hz"] = 145_625_000                               # changed 0
        new["channels"].append(dict(new["channels"][-1], number=9))                  # added 9
        d = radio_image.diff(old, new)
        self.assertEqual((d["kind"], d["live"]), ("configuration", False))
        self.assertEqual([c["number"] for c in d["added"]], [9])
        self.assertEqual([c["number"] for c in d["removed"]], [1])
        self.assertEqual(d["changed"], [{"number": 0, "fields": {"rx_freq_hz": [145_600_000, 145_625_000]}}])
        self.assertEqual(radio_image.diff(old, old)["changed"], [])

    def test_cli_byte_diff_needs_no_chirp(self):
        cli = radio_image_cli
        with tempfile.TemporaryDirectory() as d:
            a, b = pathlib.Path(d) / "a.img", pathlib.Path(d) / "b.img"
            a.write_bytes(blank())
            b.write_bytes(blank(fw=b"SYNTH-N5RW"))
            out = io.StringIO()
            with mock.patch.dict(sys.modules, NO_CHIRP), contextlib.redirect_stdout(out):
                self.assertEqual(cli.main([str(a), "--diff", str(b), "--bytes"]), 0)
            r, = json.loads(out.getvalue())["ranges"]
            self.assertEqual(r["address"], 0x1EC0 + 48 + 9)


@unittest.skipUnless(HAVE_CHIRP, "CHIRP not installed (optional, see docs/UPSTREAM.md)")
class RealChirpTests(unittest.TestCase):
    """Synthetic images only: a blank image, then one channel written into it by CHIRP itself.
    The firmware string must fit exactly one CHIRP model (#252): N5RV fits UV-5R and BF-F8HP."""

    def test_blank_image_and_one_channel_roundtrip(self):
        with keep_underscore(), warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)    # CHIRP's own byte-API notices
            ch = radio_image.load_chirp()
            res = radio_image.decode(blank(fw=UNIQUE), chirp=ch)
            for mod in ("serial", "requests", "wx", "lark", "yattag", "suds"):    # review #211
                self.assertNotIn(mod, sys.modules)
            self.assertEqual((res["decoder"]["vendor"], res["decoder"]["model"]), ("Baofeng", "UV-5R"))
            self.assertEqual((res["bounds"], res["empty"], res["channels"]), ([0, 127], 128, []))

            from chirp import chirp_common
            cls = next(c for c in ch.classes if c.MODEL == "UV-5R")
            radio = cls(ch.MemoryMapBytes(blank(fw=UNIQUE)))
            m = chirp_common.Memory()
            m.number, m.name, m.freq, m.duplex, m.offset = 5, "SYNTH", 145_600_000, "-", 600_000
            m.tmode, m.rtone, m.mode, m.skip = "Tone", 71.9, "NFM", "S"
            m.power = radio.get_features().valid_power_levels[1]
            radio.set_memory(m)
            res = radio_image.decode(radio.get_mmap().get_packed(), chirp=ch)
        self.assertEqual(res["empty"], 127)
        c, = res["channels"]
        self.assertEqual((c["number"], c["name"], c["rx_freq_hz"], c["duplex"], c["offset_hz"],
                          c["tx_freq_hz"], c["tmode"], c["rtone_hz"], c["mode"], c["power"], c["skip"]),
                         (5, "SYNTH", 145_600_000, "-", 600_000, 145_000_000, "Tone", 71.9, "NFM", "Low", "S"))
        self.assertEqual(res["kind"], "configuration")
        with keep_underscore(), warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            d = radio_image.diff(radio_image.decode(blank(fw=UNIQUE), chirp=ch), res)
        self.assertEqual(([c["number"] for c in d["added"]], d["removed"], d["changed"]), ([5], [], []))

    def test_hn5rv011_is_ambiguous_in_real_chirp(self):
        # review #253: the static finding (uv5r.py @ CHIRP_COMMIT) checked against CHIRP itself
        with keep_underscore(), warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            ch = radio_image.load_chirp()
            img = blank(fw=b"HN5RV011")
            models = {c["model"] for c in radio_image.candidates(img, chirp=ch)}
            self.assertTrue({"UV-5R", "BF-F8HP", "UV-82X3"} <= models, models)
            with self.assertRaisesRegex(radio_image.ImageError, "several CHIRP models"):
                radio_image.decode(img, chirp=ch)
            with self.assertRaisesRegex(radio_image.ImageError, "several CHIRP models"):
                radio_image.decode(img, chirp=ch, magic=M291)           # UV-5R and BF-F8HP both send it
            self.assertEqual(radio_image.decode(img, chirp=ch, model="UV-5R")["decoder"]["model"], "UV-5R")
            self.assertEqual([c["model"] for c in radio_image.candidates(blank(fw=UNIQUE), chirp=ch)], ["UV-5R"])


if __name__ == "__main__":
    unittest.main()
