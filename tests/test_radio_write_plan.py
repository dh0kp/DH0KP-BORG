# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated selective write of a UV-5R clone image (#252). Synthetic images only."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import radio_clone, radio_image  # noqa: E402
from borg.radio_write_plan import WINDOWS, apply_simulated, plan  # noqa: E402

IDENT = bytes.fromhex("aa000000000000dd")


def blank(fw=b"SYNTH-N5RV", ident=IDENT):
    img = bytearray(ident + b"\xff" * (radio_clone.IMAGE_SIZE - 8))
    img[radio_image.FW_OFFSET:radio_image.FW_OFFSET + len(fw)] = fw
    return bytes(img)


def poke(img, addr, data):
    b = bytearray(img)
    b[addr + 8:addr + 8 + len(data)] = data
    return bytes(b)


class Plan(unittest.TestCase):
    def test_one_channel_change_is_one_block(self):
        old = blank()
        new = poke(old, 0x0012, b"\x12\x34")             # inside block 0x0010
        p = plan(old, new)
        self.assertEqual([b["address"] for b in p["blocks"]], ["0x0010"])
        self.assertTrue(p["release_required"] and p["simulation"])
        self.assertEqual(p["readback"][0]["expect"], p["blocks"][0]["write"])
        self.assertEqual(p["restore"][0]["write"], "ff" * 16)

    def test_apply_gives_the_new_image_and_restore_the_old(self):
        old = blank()
        new = poke(poke(old, 0x0000, b"\x01"), 0x1000, b"NAME")
        p = plan(old, new)
        self.assertEqual(apply_simulated(old, p), new)
        back = bytearray(new)
        for r in p["restore"]:
            o = int(r["address"], 16) + 8
            back[o:o + 16] = bytes.fromhex(r["write"])
        self.assertEqual(bytes(back), old)

    def test_change_across_a_block_boundary(self):
        old = blank()
        p = plan(old, poke(old, 0x001E, b"\x00\x00\x00\x00"))
        self.assertEqual([b["address"] for b in p["blocks"]], ["0x0010", "0x0020"])

    def test_aux_block_refused(self):
        old = blank()
        new = bytearray(old)
        new[-1] = 0x00                                    # last aux byte (band limits, settings)
        with self.assertRaisesRegex(ValueError, "aux block"):
            plan(old, bytes(new))

    def test_gaps_refused(self):
        old = blank()
        for addr in (0x0CF0, 0x0CFF, 0x0DF0):
            with self.subTest(addr=hex(addr)), self.assertRaisesRegex(ValueError, "upload windows"):
                plan(old, poke(old, addr, b"\x00"))

    def test_allow_narrows(self):
        old = blank()
        new = poke(old, 0x1000, b"X")
        with self.assertRaisesRegex(ValueError, "allowed ranges"):
            plan(old, new, allow=[(0x0000, 0x0800)])
        self.assertEqual(len(plan(old, new, allow=[(0x1000, 0x1800)])["blocks"]), 1)

    def test_bad_allow_refused(self):
        old = blank()
        new = poke(old, 0x0000, b"\x01")
        for bad in ([(0, 5)], [(16, 0)], [(0,)], [("0", "16")], [(-16, 16)]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                plan(old, new, allow=bad)

    def test_other_radio_refused(self):
        with self.assertRaisesRegex(ValueError, "not one radio"):
            plan(blank(), poke(blank(fw=b"SYNTH-OTHER"), 0x0000, b"\x01"))
        other = bytes.fromhex("bb000000000000dd")
        with self.assertRaisesRegex(ValueError, "not one radio"):
            plan(blank(), poke(blank(ident=other), 0x0000, b"\x01"))

    def test_identical_refused(self):
        with self.assertRaisesRegex(ValueError, "identical"):
            plan(blank(), blank())

    def test_not_an_image_refused(self):
        with self.assertRaises(ValueError):
            plan(b"\x00" * 10, blank())

    def test_apply_checks_backup(self):
        old = blank()
        p = plan(old, poke(old, 0x0000, b"\x01"))
        with self.assertRaises(ValueError):
            apply_simulated(poke(old, 0x0100, b"\x02"), p)

    def test_windows_match_clone_module(self):
        self.assertEqual(WINDOWS, ((0x0000, 0x0CF0), (0x0D00, 0x0DF0), (0x0E00, 0x1800)))

    def test_no_device_access(self):
        import ast
        tree = ast.parse((ROOT / "src/borg/radio_write_plan.py").read_text())
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {f"{n.module}:{a.name}" for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom) for a in n.names}
        self.assertEqual(imported, {"__future__:annotations", "hashlib", "None:radio_clone",
                                    "radio_image:_address", "radio_image:check_image"})
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name) and n.value.id == "radio_clone"}
        self.assertEqual(used, {"WRITE_SIZE", "UPLOAD_MAIN", "MAIN"})       # constants only
        self.assertFalse([n for n in ast.walk(tree) if isinstance(n, ast.Call)
                          and isinstance(n.func, ast.Name) and n.func.id == "open"])

if __name__ == "__main__":
    unittest.main()
