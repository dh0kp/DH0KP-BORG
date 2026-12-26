# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""UART log check of the firmware skeleton (#22). Synthetic logs only: these
tests are not evidence that any board booted."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import fwlog  # noqa: E402
from borg.build_profile import load_board  # noqa: E402

PROFILE = json.loads((ROOT / "hardware/builds/borg-node-esp32-classic-ota.json").read_text())
BOARD, _ = load_board(PROFILE["board_profile"], ROOT)
TABLE = (ROOT / PROFILE["partition_table"]).read_text()
PARTS = [("nvs", 1, 2, 0x9000, 0x4000), ("otadata", 1, 0, 0xD000, 0x2000),
         ("phy_init", 1, 1, 0xF000, 0x1000), ("ota_0", 0, 16, 0x10000, 0x1E0000),
         ("ota_1", 0, 17, 0x1F0000, 0x1E0000), ("coredump", 1, 3, 0x3D0000, 0x10000)]


def log(beats=4, boot=None, parts=PARTS, gap=2000, prefix="ets Jun  8 2016 00:22:57\nrst:0x1\n"):
    lines = [prefix.rstrip("\n")]
    lines.append(boot or "BORG BOOT fw=0.1.0 idf=v5.5.7 model=1 rev=301 cores=2 "
                         "features=0x00000032 flash=4194304 reset=1 radio=off gpio_out=none")
    lines += [f"BORG PART name={n} type={t} subtype={s} offset=0x{o:x} size=0x{z:x}"
              for n, t, s, o, z in parts]
    lines += [f"BORG HB n={i} up_ms={300 + (i - 1) * gap} heap=280000" for i in range(1, beats + 1)]
    return "\n".join(lines) + "\n"


class FwLogTests(unittest.TestCase):
    def test_good_log(self):
        self.assertEqual(fwlog.check(log(), BOARD, TABLE), [])
        s = fwlog.summary(log(), BOARD, TABLE)
        self.assertEqual((s["fw"], s["heartbeats"], s["problems"]), ("0.1.0", 4, []))
        self.assertIn("no RF, PTT, guard", s["scope"])

    def test_ptt_firmware_log_passes(self):
        """Firmware 0.3.x reports GPIO27 open-drain, the RXD pin and extra fields (#30)."""
        boot = ("BORG BOOT fw=0.3.1 idf=v5.5.7 model=1 rev=301 cores=2 features=0x00000032 "
                "flash=4194304 reset=1 radio=off gpio_out=ptt_od:27 rxd=35@9600")
        text = log(boot=boot).replace("heap=280000", "heap=280000 rxd_bytes=0")
        self.assertEqual(fwlog.check(text, BOARD, TABLE), [])

    def test_last_boot_counts(self):
        bad_then_good = log(beats=1).replace("radio=off", "radio=on") + log()
        self.assertEqual(fwlog.check(bad_then_good, BOARD, TABLE), [])
        self.assertTrue(fwlog.check(log() + "BORG BOOT model=1\n", BOARD, TABLE))

    def test_problems(self):
        good = log()
        cases = {
            "no boot": ("", "no 'BORG BOOT'"),
            "radio": (good.replace("radio=off", "radio=on"), "radio must be off"),
            "gpio": (good.replace("gpio_out=none", "gpio_out=4"), "gpio_out must be none"),
            "gpio_pp": (good.replace("gpio_out=none", "gpio_out=ptt_pp:27"), "gpio_out must be none"),
            "model": (good.replace("model=1", "model=2"), "is not ESP32"),
            "rev": (good.replace("rev=301", "rev=300"), "chip revision"),
            "cores": (good.replace("cores=2", "cores=1"), "cores"),
            "flash": (good.replace("flash=4194304", "flash=2097152"), "flash"),
            "missing part": (log(parts=PARTS[:-1]), "coredump missing"),
            "moved part": (good.replace("offset=0x1f0000", "offset=0x200000"), "ota_1: log has"),
            "few beats": (log(beats=2), "2 heartbeats"),
            "gap": (log(gap=5000), "heartbeat gap 5000"),
            "lost line": (good.replace("BORG HB n=2 ", "BORG HB n=7 "), "follows"),
            "unreadable": (good.replace("heap=280000", "heap=x", 1), "unreadable"),
            "panic reset": (good.replace("reset=1 ", "reset=4 "), "reset reason '4'"),
            "watchdog reset": (good.replace("reset=1 ", "reset=6 "), "reset reason '6'"),
            "brownout reset": (good.replace("reset=1 ", "reset=9 "), "reset reason '9'"),
            "no reset field": (good.replace("reset=1 ", ""), "reset reason None"),
            "crash after beats": (good + "Guru Meditation Error: Core  0 panic'ed\n",
                                  "reset or crash after the last boot"),
            "rom reset after": (good + "rst:0xc (SW_CPU_RESET),boot:0x13\n", "reset or crash"),
            "brownout after": (good + "Brownout detector was triggered\n", "reset or crash"),
            "type": (good.replace("name=nvs type=1 subtype=2", "name=nvs type=1 subtype=1"),
                     "nvs: log has type/subtype"),
            "extra part": (good.replace("BORG HB n=1 ", "BORG PART name=x type=1 subtype=2 "
                                        "offset=0x3e0000 size=0x1000\nBORG HB n=1 "),
                           "partition x in the log is not in the table"),
            "board without revision": (good, "no chip.revision"),
            "board revision format": (good, "not in the form vN.M"),
            "duplicate part": (good.replace("BORG HB n=1 ", "BORG PART name=nvs type=1 subtype=2 "
                                            "offset=0x9000 size=0x4000\nBORG HB n=1 "),
                               "nvs appears more than once"),
        }
        no_rev = {**BOARD, "chip": {k: v for k, v in BOARD["chip"].items() if k != "revision"}}
        bad_rev = {**BOARD, "chip": {**BOARD["chip"], "revision": "3.1"}}
        for name, (text, msg) in cases.items():
            with self.subTest(case=name):
                board = {"board without revision": no_rev,
                         "board revision format": bad_rev}.get(name, BOARD)
                problems = fwlog.check(text, board, TABLE)
                self.assertTrue(any(msg in p for p in problems), problems)

    def test_pseudo_partitions_are_ignored(self):
        extra = log().replace("BORG HB n=1 ", "BORG PART name=bootloader type=2 subtype=0 "
                              "offset=0x1000 size=0x7000\nBORG PART name=partition_table type=3 "
                              "subtype=0 offset=0x8000 size=0x1000\nBORG HB n=1 ")
        self.assertEqual(fwlog.check(extra, BOARD, TABLE), [])

    def test_never_raises(self):
        for text in (None, 3, "BORG BOOT\n", "BORG HB n=1\n", "x" * (fwlog.MAX_LOG_BYTES + 1)):
            with self.subTest(text=str(text)[:20]):
                self.assertTrue(fwlog.check(text, BOARD, TABLE))
        self.assertTrue(fwlog.check(log(), {}, "not,a,table"))
        self.assertTrue(fwlog.check(log(), {"chip": "x", "flash": {}}, TABLE))
        self.assertTrue(fwlog.check(log(), {"chip": {"cores": []}, "flash": 3}, TABLE))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            good, bad = pathlib.Path(d) / "good.log", pathlib.Path(d) / "bad.log"
            good.write_text(log())
            bad.write_text(log().replace("radio=off", "radio=on"))
            for path, code in ((good, 0), (bad, 1), (pathlib.Path(d) / "none.log", 2)):
                with self.subTest(path=path.name):
                    r = subprocess.run([sys.executable, str(ROOT / "tools/check_fw_log.py"), str(path)],
                                       capture_output=True, text=True, timeout=30)
                    self.assertEqual(r.returncode, code, r.stderr)


if __name__ == "__main__":
    unittest.main()
