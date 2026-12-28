# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""USB host enumeration of the BORG node (#23): source rules only. No device, no build;
not evidence that any USB device enumerates."""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import fwlog  # noqa: E402

FW = ROOT / "firmware/borg-node"
USB_C = (FW / "main/usb.c").read_text()
MAIN_C = (FW / "main/main.c").read_text()


def code(src):
    """Source without comments, so a rule is checked against what is compiled."""
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", src, flags=re.S)


class UsbEnumRules(unittest.TestCase):
    def test_enumerate_only(self):
        c = code(USB_C)
        for call in ("usb_host_interface_claim", "usb_host_transfer_submit", "usb_host_transfer_alloc",
                     "usb_host_endpoint_", "usb_host_lib_set_root_port_power"):
            self.assertNotIn(call, c, call)
        self.assertIn("usb_host_device_close", c)

    def test_no_unit_identifiers_are_printed(self):
        c = code(USB_C)
        self.assertNotIn("str_desc_serial_num", c)
        self.assertNotIn("iSerialNumber", c)

    def test_walk_is_bounded(self):
        self.assertIn("off + p[off] <= c->wTotalLength", USB_C)
        self.assertIn("p[off] >= 2", USB_C)

    def test_off_by_default_on_for_the_s3(self):
        k = (FW / "main/Kconfig.projbuild").read_text()
        block = k[k.index("config BORG_USB_HOST"):]
        self.assertIn("default n", block.split("help")[0])
        self.assertIn("depends on SOC_USB_OTG_SUPPORTED", block)
        self.assertIn("CONFIG_BORG_USB_HOST=y", (FW / "sdkconfig.defaults.esp32s3").read_text().splitlines())
        self.assertNotIn("BORG_USB_HOST", (FW / "sdkconfig.defaults").read_text())
        cm = (FW / "main/CMakeLists.txt").read_text()
        self.assertIn('if(target STREQUAL "esp32s3")', cm)

    def test_main_reports_the_state(self):
        self.assertIn('"BORG USB state=%s mode=enumerate_only\\n"', MAIN_C)
        self.assertIn('printf("BORG USB state=off\\n");', MAIN_C)

    def test_usb_lines_do_not_disturb_the_log_check(self):
        text = ("BORG BOOT fw=0.5.1 idf=v5.5.7 model=9 rev=2 cores=2 features=0x12 flash=16777216 "
                "reset=1 radio=off gpio_out=ptt_od:17 rxd=18@9600\n"
                "BORG USB state=host mode=enumerate_only\n"
                "BORG USB dev addr=1 speed=1 vid=0x8086 pid=0x0808 bcd=0x0110 class=0 configs=1 mps0=64\n"
                "BORG HB n=1 up_ms=300 heap=1\n")
        log = fwlog.parse(text)
        self.assertEqual(len(log["beats"]), 1)
        self.assertEqual(log["parts"], [])


if __name__ == "__main__":
    unittest.main()
