# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ALSA card lookup by stable id (#9). Fake sysfs trees only; no sound device."""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
from borg.audio import cards  # noqa: E402


def tree(tc, ids):
    d = tempfile.TemporaryDirectory()
    tc.addCleanup(d.cleanup)              # registered before anything can fail
    root = pathlib.Path(d.name)
    for idx, cid in ids.items():
        (root / f"card{idx}").mkdir()
        (root / f"card{idx}" / "id").write_text(cid + "\n")
    (root / "controlC0").mkdir()            # other sysfs entries are ignored
    return root


class CardTests(unittest.TestCase):
    def test_index_follows_the_id(self):
        root = tree(self, {0: "PCH", 1: "Device"})
        self.assertEqual(cards.cards(root), {"PCH": 0, "Device": 1})
        self.assertEqual(cards.capture_path("Device", root=root), "/dev/snd/pcmC1D0c")
        root2 = tree(self, {0: "Device", 1: "PCH"})      # other probe order after a reboot
        self.assertEqual(cards.capture_path("Device", 0, root=root2), "/dev/snd/pcmC0D0c")

    def test_missing_ambiguous_and_bad_ids(self):
        root = tree(self, {0: "PCH", 1: "Device", 2: "Device"})
        with self.assertRaisesRegex(cards.CardError, "more than one"):
            cards.capture_path("Device", root=root)
        with self.assertRaisesRegex(cards.CardError, "found: Device, PCH"):
            cards.capture_path("Other", root=root)
        for bad in ("../x", "", "a b"):
            with self.subTest(bad), self.assertRaises(cards.CardError):
                cards.capture_path(bad, root=root)
        with self.assertRaises(cards.CardError):
            cards.capture_path("PCH", 32, root=root)
        self.assertEqual(cards.cards(root / "missing"), {})

    def test_rx_monitor_rejects_an_unknown_card(self):
        import rx_monitor
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            rx_monitor.main(["--card-id", "no-such-card-borg-test"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("no sound card", err.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            rx_monitor.main(["--test-tone", "--pcm-device", "1"])
        self.assertIn("only works with --card-id", err.getvalue())


if __name__ == "__main__":
    unittest.main()
