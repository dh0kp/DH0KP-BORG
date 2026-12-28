# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG-01 cutover to the ESP32-S3 N16R8 (#23): profiles, pins, sdkconfig and log check.
Files and synthetic logs only: no build, no device, no evidence that any board booted."""
import copy
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import build_profile as BP  # noqa: E402
from borg import board, fwlog  # noqa: E402

S3 = ROOT / "hardware/builds/borg-node-esp32s3-n16r8-ota.json"
CLASSIC = ROOT / "hardware/builds/borg-node-esp32-classic-ota.json"


def build(path=S3):
    return json.loads(path.read_text())


S3_BOARD, _ = BP.load_board("ESP32-S3-N16R8", ROOT)
S3_TABLE = (ROOT / build()["partition_table"]).read_text()
S3_PARTS = [("nvs", 1, 2, 0x9000, 0x4000), ("otadata", 1, 0, 0xD000, 0x2000),
            ("phy_init", 1, 1, 0xF000, 0x1000), ("ota_0", 0, 16, 0x10000, 0x600000),
            ("ota_1", 0, 17, 0x610000, 0x600000), ("coredump", 1, 3, 0xC10000, 0x10000)]


def s3_log(boot=None, beats=4):
    lines = ["ESP-ROM:esp32s3-20210327", "rst:0x1 (POWERON),boot:0x8 (SPI_FAST_FLASH_BOOT)",
             boot or ("BORG BOOT fw=0.5.0 idf=v5.5.7 model=9 rev=2 cores=2 features=0x00000012 "
                      "flash=16777216 reset=1 radio=off gpio_out=ptt_od:17 rxd=18@9600")]
    lines += [f"BORG PART name={n} type={t} subtype={s} offset=0x{o:x} size=0x{z:x}"
              for n, t, s, o, z in S3_PARTS]
    lines += [f"BORG HB n={i} up_ms={300 + (i - 1) * 2000} heap=8500000 rxd_bytes=0"
              for i in range(1, beats + 1)]
    return "\n".join(lines) + "\n"


class ProfileTests(unittest.TestCase):
    def test_both_builds_pass_and_name_their_ptt(self):
        self.assertEqual(BP.check(build(S3)), [])
        self.assertEqual(BP.check(build(CLASSIC)), [])
        self.assertEqual(BP.ptt_gpio(build(S3)), 17)
        self.assertEqual(BP.ptt_gpio(build(CLASSIC)), 27)            # rollback path unchanged
        self.assertEqual(build(S3)["target"], "esp32s3")

    def test_sdkconfig_matches_each_build(self):
        self.assertEqual(BP.sdkconfig_problems(build(S3)), [])
        self.assertEqual(BP.sdkconfig_problems(build(CLASSIC)), [])

    def test_sdkconfig_mismatch_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            for rel in ("hardware", "firmware/borg-node/sdkconfig.defaults",
                        "firmware/borg-node/sdkconfig.defaults.esp32s3"):
                src, dst = ROOT / rel, root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.is_dir():
                    subprocess.run(["cp", "-r", str(src), str(dst.parent)], check=True)
                else:
                    dst.write_text(src.read_text())
            s3cfg = root / "firmware/borg-node/sdkconfig.defaults.esp32s3"
            s3cfg.write_text(s3cfg.read_text().replace("CONFIG_BORG_PTT_GPIO=17", "CONFIG_BORG_PTT_GPIO=27"))
            p = BP.sdkconfig_problems(build(S3), root)
            self.assertTrue(any("BORG_PTT_GPIO=27" in x for x in p), p)
            s3cfg.unlink()                                             # no S3 overlay: classic table, pins
            p = BP.sdkconfig_problems(build(S3), root)
            self.assertTrue(any("partition table" in x for x in p), p)
            self.assertTrue(any("BORG_RXD_GPIO=35" in x for x in p), p)

    def test_pins_are_checked(self):
        b = build(S3)
        self.assertTrue(BP.check(dict(b, pins="../x.json")))
        self.assertTrue(BP.check(dict(b, pins="hardware/boards/examples/esp32-s3-16m-ota.partitions.csv")))
        self.assertTrue(any("ESP32-CLASSIC-4M-UFL" in p for p in
                            BP.check(dict(b, pins="hardware/boards/examples/borg-01-k1-adapter-v1.1.pins.json"))))
        with self.assertRaises(ValueError):
            BP.ptt_gpio(dict(b, pins="nope.json"))

    def test_s3_board_forbids_flash_psram_usb_and_console(self):
        cls = S3_BOARD["pin_classes"]
        forbidden = {g for c in cls.values() if c["rule"] == "forbidden" for g in c["pins"]}
        self.assertTrue({26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 19, 20, 43, 44} <= forbidden)
        self.assertEqual(S3_BOARD["flash"]["size_mib"], 16)
        self.assertEqual(S3_BOARD["chip"]["revision"], "v0.2")
        for pins in (17, 18):
            self.assertNotIn(pins, forbidden)
        pins = json.loads((ROOT / build()["pins"]).read_text())
        self.assertEqual([f for f in board.check(S3_BOARD, pins) if f.level == "error"], [])
        # The classic radio TXD pin is octal PSRAM on the S3: the rollback file must not fit.
        classic = json.loads((ROOT / build(CLASSIC)["pins"]).read_text())
        self.assertTrue([f for f in board.check(S3_BOARD, dict(classic, profile="ESP32-S3-N16R8"))
                         if f.level == "error"])

    def test_s3_partition_table_uses_16_mib(self):
        self.assertEqual(BP.summary(build())["smallest_app_slot"], 0x600000)
        first = [l for l in S3_TABLE.splitlines() if l and not l.startswith("#")][0]
        self.assertTrue(first.replace(" ", "").startswith("nvs,data,nvs,0x9000,"), first)


class S3LogTests(unittest.TestCase):
    def test_s3_log_passes_with_gpio17(self):
        self.assertEqual(fwlog.check(s3_log(), S3_BOARD, S3_TABLE, ptt_gpio=17), [])

    def test_s3_log_rejects_classic_values(self):
        p = fwlog.check(s3_log(), S3_BOARD, S3_TABLE)                 # default 27
        self.assertTrue(any("ptt_od:27" in x for x in p), p)
        bad = s3_log(boot="BORG BOOT fw=0.5.0 idf=v5.5.7 model=1 rev=301 cores=2 features=0x0 "
                          "flash=4194304 reset=1 radio=off gpio_out=ptt_od:17 rxd=18@9600")
        p = fwlog.check(bad, S3_BOARD, S3_TABLE, ptt_gpio=17)
        self.assertTrue(any("chip model" in x for x in p), p)
        self.assertTrue(any("chip revision" in x for x in p), p)
        self.assertTrue(any("4194304" in x and "16 MiB" in x for x in p), p)
        self.assertTrue(fwlog.check(s3_log(), S3_BOARD, S3_TABLE, ptt_gpio="17"))
        b = copy.deepcopy(S3_BOARD)
        b["chip"]["model"] = "ESP32-H2"
        self.assertTrue(any("esp_chip_model_t" in x for x in fwlog.check(s3_log(), b, S3_TABLE, 17)))

    def test_cli_takes_ptt_from_the_build(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "s3.log"
            path.write_text(s3_log())
            r = subprocess.run([sys.executable, str(ROOT / "tools/check_fw_log.py"), str(path), str(S3)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = subprocess.run([sys.executable, str(ROOT / "tools/check_fw_log.py"), str(path), str(CLASSIC)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)


class FirmwareSourceTests(unittest.TestCase):
    def test_pins_come_from_kconfig(self):
        src = (ROOT / "firmware/borg-node/main/main.c").read_text()
        self.assertIn("#define PTT_GPIO CONFIG_BORG_PTT_GPIO", src)
        self.assertIn("#define RXD_GPIO CONFIG_BORG_RXD_GPIO", src)
        k = (ROOT / "firmware/borg-node/main/Kconfig.projbuild").read_text()
        self.assertIn("default 27", k)
        self.assertIn("default 35", k)

    def test_s3_console_stays_on_uart0(self):
        cfg = (ROOT / "firmware/borg-node/sdkconfig.defaults.esp32s3").read_text()
        for line in ("CONFIG_ESP_CONSOLE_UART_DEFAULT=y", "CONFIG_ESP_CONSOLE_SECONDARY_NONE=y",
                     "CONFIG_SPIRAM_MODE_OCT=y", "CONFIG_ESPTOOLPY_FLASHSIZE_16MB=y"):
            self.assertIn(line, cfg.splitlines())
        base = (ROOT / "firmware/borg-node/sdkconfig.defaults").read_text()
        self.assertNotIn("CONFIG_IDF_TARGET=", base)                  # the build profile sets it

    def test_build_script_selects_the_profile(self):
        sh = (ROOT / "tools/build_firmware.sh").read_text()
        self.assertIn("BORG_BUILD_PROFILE", sh)
        self.assertIn('-D IDF_TARGET="$TARGET"', sh)
        self.assertIn("sdkconfig_problems", sh)
        self.assertIn("--network=none", sh)


if __name__ == "__main__":
    unittest.main()
