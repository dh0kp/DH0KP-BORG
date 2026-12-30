# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Wi-Fi agent stage 1 (#22): signed telemetry, replay drop, provisioning limits, firmware source rules."""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import fwlog  # noqa: E402
from borg.node import telemetry as T  # noqa: E402

KEY = bytes(range(32))
WIFI_C = (ROOT / "firmware/borg-node/main/wifi.c").read_text()
MAIN_C = (ROOT / "firmware/borg-node/main/main.c").read_text()
NETCTL_C = (ROOT / "firmware/borg-node/main/netctl.c").read_text()


def dgram(seq, payload="BORG HB n=1 up_ms=67 heap=1 rxd_bytes=0", key=KEY, boot="0a0b0c0d"):
    return T.sign(key, f"BORG/1 node=borg-a1b2c3 boot={boot} seq={seq} {payload}").encode()


class TelemetryTests(unittest.TestCase):
    def test_good_line(self):
        m = T.verify(KEY, dgram(1))
        self.assertEqual((m["node"], m["seq"]), ("borg-a1b2c3", 1))
        self.assertTrue(m["payload"].startswith("BORG HB"))

    def test_wrong_key_tamper_and_junk_are_rejected(self):
        self.assertIsNone(T.verify(bytes(32), dgram(1)))
        d = dgram(1).replace(b"heap=1", b"heap=9")
        self.assertIsNone(T.verify(KEY, d))
        for junk in (b"", b"\xff" * 10, b"BORG/1 x", dgram(1) + b"\n", b"A" * 600, "text"):
            self.assertIsNone(T.verify(KEY, junk))
        self.assertIsNone(T.verify(b"short", dgram(1, key=b"short")))

    def test_replay_and_old_seq_dropped_new_boot_accepted(self):
        rx = T.Receiver(KEY)
        self.assertTrue(rx.accept(dgram(1)))
        self.assertIsNone(rx.accept(dgram(1)))
        self.assertTrue(rx.accept(dgram(3)))
        self.assertIsNone(rx.accept(dgram(2)))
        self.assertTrue(rx.accept(dgram(1, boot="ffff0000")))   # reboot: new boot id
        self.assertEqual(rx.rejected, 2)

    def test_prov_line_limits(self):
        line = T.prov_line("Heimnetz", "geheim123", KEY)
        self.assertEqual(line.split()[0], "PROV")
        self.assertEqual(bytes.fromhex(line.split()[1]), b"Heimnetz")
        self.assertLess(len(line), 300)            # console buffer of the firmware
        self.assertLess(len(T.prov_line("s" * 32, "p" * 63, KEY)), 300)   # longest line fits
        for ssid, psk, key in (("", "geheim123", KEY), ("x" * 33, "geheim123", KEY), ("open", "", KEY),
                               ("a", "kurz", KEY), ("a", "x" * 64, KEY), ("a", "geheim123", b"k" * 8),
                               ("a", "geheim123", b"k" * 16), ("a", "geheim123", b"k" * 64)):
            with self.subTest(ssid=ssid, psk=psk), self.assertRaises(ValueError):
                T.prov_line(ssid, psk, key)


class LinkStatsTests(unittest.TestCase):
    def test_gaps_and_boots(self):
        st = T.LinkStats()
        for seq in (1, 2, 4, 5, 9):
            st.add({"node": "borg-a1b2c3", "boot": "0a", "seq": seq})
        for seq in (1, 2):
            st.add({"node": "borg-a1b2c3", "boot": "0b", "seq": seq})
        a, b = st.summary()
        self.assertEqual((a["received"], a["lost"], a["first_seq"], a["last_seq"]), (5, 4, 1, 9))
        self.assertEqual((b["received"], b["lost"]), (2, 0))

    def test_listener_prints_the_summary(self):
        src = (ROOT / "tools/node_listen.py").read_text()
        self.assertIn("stats.add(msg)", src)
        self.assertIn("stats.summary()", src)


class FirmwareWifiRules(unittest.TestCase):
    def test_nothing_is_read_from_the_network_in_wifi_c(self):
        # the one receiving socket is netctl.c (ADR-0019)
        for word in ("recv(", "recvfrom(", "read(s_sock", "bind(", "listen(", "accept("):
            self.assertNotIn(word, WIFI_C)

    def test_secrets_never_printed(self):
        for call in re.findall(r"printf\((.*?)\);", WIFI_C, re.S):
            for name in ("psk", "s_key", "key,", "ssid,"):
                self.assertNotIn(name, call.split(",", 1)[-1] if "," in call else "")

    def test_review_130_rules(self):
        """#130 review: no open network, re-provisioning needs PROV CLEAR (N6), the NVS
        handle is closed only when opened, and the PTT task never waits for lwIP."""
        # open network only when provisioned explicitly with "-" (0.4.4, ADR-0015)
        self.assertEqual(WIFI_C.count("WIFI_AUTH_OPEN"), 1)
        self.assertIn("open_net ? WIFI_AUTH_OPEN : WIFI_AUTH_WPA2_PSK", WIFI_C)
        self.assertIn("b[1] == '-'", WIFI_C)
        self.assertIn("(lp >= 8 || (open_req && lp == 0))", WIFI_C)
        self.assertIn("need=clear", WIFI_C)
        self.assertIn("if (opened) {", WIFI_C)
        self.assertIn("xQueueSend(s_q, item, 0)", WIFI_C)
        # second review: the driver keeps SSID/PSK in RAM, CLEAR erases the whole partition
        self.assertIn("esp_wifi_set_storage(WIFI_STORAGE_RAM)", WIFI_C)
        clear = WIFI_C[WIFI_C.index('if (strcmp(line + 5, "CLEAR") == 0)'):]
        self.assertIn("nvs_flash_erase()", clear[:400])
        cfg = (ROOT / "firmware/borg-node/sdkconfig.defaults").read_text()
        self.assertIn("CONFIG_ESP_WIFI_NVS_ENABLED=n", cfg)
        self.assertIn("CONFIG_ESP_PHY_CALIBRATION_AND_DATA_STORAGE=n", cfg)
        send = WIFI_C[WIFI_C.index("void wifi_send("):WIFI_C.index("uint32_t wifi_dropped")]
        self.assertNotIn("sendto", send)
        self.assertNotIn("hmac", send.lower())

    def test_prov_releases_ptt_first_and_clear_needs_no_handle(self):
        """#130 review hints: PROV releases and locks PTT before NVS work; CLEAR erases
        without nvs_open; radio=wifi only when the station really started."""
        i = MAIN_C.index('strncmp(line, "PROV ", 5) == 0')
        branch = MAIN_C[i:i + 400]
        self.assertLess(branch.index('ptt_release("prov", &p->keyed)'), branch.index("wifi_console_line(line)"))
        self.assertIn("locked = true", branch)
        clear = WIFI_C[WIFI_C.index('if (strcmp(line + 5, "CLEAR") == 0)'):]
        self.assertLess(clear.index("nvs_flash_erase()"), clear.index("nvs_open("))
        self.assertIn('wifi_radio_on() ? "wifi" : "off"', MAIN_C)
        self.assertIn("s_on = ok && esp_wifi_start() == ESP_OK", WIFI_C)

    def test_passphrase_problem_matches_prov_line_and_hides_the_secret(self):
        for psk in ("", "kurz", "x" * 7, "ä" * 32, "y" * 64, "a\0bcdefgh", "geheim123", "z" * 63, "ä" * 31):
            hint = T.passphrase_problem(psk)
            try:
                T.prov_line("Heimnetz", psk, KEY)
                ok = True
            except ValueError:
                ok = False
            self.assertEqual(hint is None, ok, psk)
            if hint and len(psk) > 3:
                self.assertNotIn(psk, hint)
        self.assertIn("leer", T.passphrase_problem(""))
        self.assertIn("länger", T.passphrase_problem("ä" * 32))

    def test_open_network_only_explicit(self):
        line = T.prov_line("Cafe", "", KEY, open_net=True)
        self.assertEqual(line.split()[2], "-")
        with self.assertRaises(ValueError):
            T.prov_line("Cafe", "", KEY)                       # empty passphrase without open_net
        with self.assertRaises(ValueError):
            T.prov_line("Cafe", "geheim123", KEY, open_net=True)
        self.assertEqual(T.prov_line("Heimnetz", "geheim123", KEY).split()[2], b"geheim123".hex())

    def test_provision_answer_keeps_the_first_copy(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import node_provision as P
        ok = "BORG PROV result=ok ssid_len=6 key_len=32 auth=open restart=yes"
        self.assertEqual(P.prov_answer(ok), ok)
        cut = ("BORG PROV result=ok ssid_len=6 k" * 7)[:200]          # as seen on the bench
        a = P.prov_answer(cut)
        self.assertTrue(a.startswith("BORG PROV result=ok ssid_len=6 k  ("), a)
        self.assertIn("unvollständig", a)
        self.assertIn("result=ok", a)
        rejected = "BORG PROV result=rejected ssid_len=6 key_len=31 auth=wpa2"     # wifi.c: no restart, no reason
        self.assertEqual(P.prov_answer(rejected), rejected)
        self.assertEqual(P.prov_answer("BORG PROV result=cleared restart=yes"), "BORG PROV result=cleared restart=yes")
        self.assertEqual(P.prov_answer("BORG PROV result=rejected reason=provisioned need=clear"),
                         "BORG PROV result=rejected reason=provisioned need=clear")

    def test_provision_tool_checks_before_creating_the_key(self):
        src = (ROOT / "tools/node_provision.py").read_text()
        self.assertLess(src.index("passphrase_problem(psk)"), src.index("load_or_create_key(pathlib"))
        self.assertLess(src.index("return 2"), src.index("SerialLink(a.port, baud=a.baud)"))

    def test_provision_tool_prints_only_firmware_answers(self):
        src = (ROOT / "tools/node_provision.py").read_text()
        prints = re.findall(r"print\((.*?)\)", src)
        self.assertTrue(prints)
        for arg in prints:
            self.assertNotIn("psk", arg)
            self.assertNotIn("line", arg)
            self.assertNotIn("key", arg)

    def test_provisioning_only_from_the_usb_console(self):
        self.assertIn("wifi_console_line(line)", MAIN_C)        # the console task of main.c
        self.assertEqual(WIFI_C.count("wifi_console_line"), 1)   # defined, not called from the network path

    def test_ptt_over_wifi_only_through_the_signed_channel(self):
        # ADR-0019: wifi.c touches no pin; on link loss it only tells netctl, which releases.
        self.assertNotIn("gpio", WIFI_C.lower().replace("esp_wifi", ""))
        self.assertNotIn("ptt_net", WIFI_C)
        self.assertIn("netctl_link_down();", WIFI_C)
        # netctl.c keys only via the PTT task's queue, never a pin, and only after the MAC check
        self.assertNotIn("gpio", NETCTL_C.lower())
        i_mac = NETCTL_C.index("if (!ct_equal(mac, good, 32))")
        self.assertGreater(NETCTL_C.index("ptt_net('K')"), i_mac)
        self.assertIn("ptt_keyed() || s_ota", NETCTL_C)          # no new host session while keyed
        self.assertIn("(uint32_t)seq <= s_seq", NETCTL_C)        # replays dropped
        self.assertIn("(uint32_t)nboot != wifi_boot()", NETCTL_C) # bound to this boot
        # the same task, watchdog and maximum as the console PTT
        self.assertIn('ptt_key(&st.keyed, st.locked, t, &st.since, &st.last_k, "net")', MAIN_C)
        self.assertEqual(MAIN_C.count("now - st.last_k > PTT_WATCHDOG_MS"), 1)

    def test_session_nonce_drawn_by_the_node(self):
        # review of #201: a recorded session must not be replayable into a later one
        self.assertIn("nonce = esp_random();", NETCTL_C)
        self.assertIn("(uint32_t)snonce != s_snonce", NETCTL_C)
        self.assertIn('strcmp(cmd, "sub") != 0 || *args != 0 || ptt_keyed() || s_ota', NETCTL_C)
        self.assertIn("sn != s_snonce", NETCTL_C)               # T audio bound to the session too

    def test_every_sub_in_session_is_acked(self):
        # review of #203: the host learns at once when the node dropped the session
        i = NETCTL_C.index('if (strcmp(cmd, "sub") == 0 && *args == 0) {')
        self.assertIn("session_reply(from, (uint32_t)hboot, s_snonce);", NETCTL_C[i:i + 200])

    def test_link_loss_keeps_locks(self):
        self.assertIn("ptt_net('R');", NETCTL_C)
        self.assertIn('ptt_release("link", &st.keyed);', MAIN_C)

    def test_tx_audio_only_while_keyed(self):
        audio = (ROOT / "firmware/borg-node/main/audio.c").read_text()
        self.assertIn("!ptt_keyed()) {\n        return;", audio)   # VOX: no audio into the mic path
        self.assertIn("uac_host_device_suspend(h);   /* flushes driver ring buffer and endpoint */", audio)
        self.assertIn("if (h == NULL || !ptt_keyed()) {", audio)

    def test_log_check_accepts_wifi_not_bluetooth(self):
        good = ("BORG BOOT fw=0.4.2 idf=v5.5.7 model=1 rev=301 cores=2 features=0x00000032 "
                "flash=4194304 reset=1 radio=wifi gpio_out=ptt_od:27 rxd=35@9600")
        bt = good.replace("radio=wifi", "radio=bt")
        problems = lambda boot: [p for p in fwlog._check(boot + "\n", {}, "") if "radio" in p]  # noqa: E731
        self.assertEqual(problems(good), [])
        self.assertTrue(problems(bt))


if __name__ == "__main__":
    unittest.main()
