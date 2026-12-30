# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Public content and privacy gate (#25 section 5): rules, images, allowlist, fail closed.

Every secret-like value below is synthetic and assembled at run time, so that
this file itself passes the gate.
"""
import io
import json
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zlib
from contextlib import redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from borg import publicgate as G  # noqa: E402
import public_gate as cli  # noqa: E402

DOT = "."


def ip(*parts):
    return DOT.join(str(p) for p in parts)


def rules(text, path="notes.md"):
    return [f.rule for f in G.scan_text(path, text)]


# ---------------------------------------------------------------- image builders

def tiff(gps):
    """Little-endian TIFF with one IFD0 entry (Orientation) plus GPS pointer if asked."""
    entries = [(0x0112, 3, 1, 1)]
    if gps:
        entries.append((0x8825, 4, 1, 0))
    body = struct.pack("<H", len(entries))
    for tag, typ, count, value in entries:
        body += struct.pack("<HHII", tag, typ, count, value)
    return b"II*\x00" + struct.pack("<I", 8) + body + b"\x00\x00\x00\x00"


def segment(marker, payload):
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def jpeg(*segments):
    sos = segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
    return b"\xff\xd8" + segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00") + \
        b"".join(segments) + sos + b"\x12\x34\x56" + b"\xff\xd9"


def chunk(ctype, body):
    return struct.pack(">I", len(body)) + ctype + body + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF)


def png(*extra):
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    idat = chunk(b"IDAT", zlib.compress(b"\x00\x00"))
    return b"\x89PNG\r\n\x1a\n" + ihdr + b"".join(extra) + idat + chunk(b"IEND", b"")


def webp(*chunks):
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def riff_chunk(ctype, body):
    pad = b"\x00" if len(body) & 1 else b""
    return ctype + struct.pack("<I", len(body)) + body + pad


def gif(*blocks):
    head = b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0)
    image = b"\x2c" + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\x02\x02\x44\x01\x00"
    return head + b"".join(blocks) + image + b"\x3b"


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def put(self, rel, data):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return rel

    def allow(self, entries):
        self.put(G.ALLOWLIST, json.dumps({"version": 1, "entries": entries}))

    def scan(self, *rels):
        return [(f.path, f.rule) for f in G.run(self.dir, list(rels))]


# ---------------------------------------------------------------- text rules

class SecretRules(unittest.TestCase):
    def test_private_key(self):
        for kind in ("", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED "):
            with self.subTest(kind=kind):
                self.assertIn("secret-private-key", rules("-----BEGIN " + kind + "PRIVATE KEY-----"))
        self.assertEqual(rules("-----BEGIN " + "PUBLIC KEY-----"), [])
        self.assertEqual(rules("-----BEGIN " + "CERTIFICATE-----"), [])

    def test_tokens(self):
        body = "A1b2C3d4" * 5
        for token in ("gh" + "p_" + body[:36], "gh" + "o_" + body[:36], "github" + "_pat_" + body[:30],
                      "xo" + "xb-" + "1234567890-abcdef", "AK" + "IA" + "ABCDEFGHIJ234567",
                      "AI" + "za" + "B" * 35):
            with self.subTest(token=token[:5]):
                self.assertEqual(rules("value " + token + " end"), ["secret-token"])
        self.assertEqual(rules("the ghp_ prefix and AKIA are documented"), [])
        self.assertEqual(rules("gh" + "p_" + "short"), [])

    def test_generic_assignment(self):
        real = "S3cr" + "etValue42"
        for line in ('password = "%s"', "api_key: '%s'", '"token": "%s"', 'wifi_psk="%s"',
                     "client_secret := '%s'", 'CONFIG_WIFI_PASSWORD="%s"'):
            with self.subTest(line=line):
                self.assertEqual(rules(line % real), ["secret-assignment"])

    def test_placeholders_are_not_secrets(self):
        for value in ("", "<your-password>", "${BORG_TOKEN}", "$PW", "xxx", "XXXXXX", "changeme",
                      "***", "...", "{{ secret }}", "%s", "x", "abc"):
            with self.subTest(value=value):
                self.assertEqual(rules('password = "%s"' % value), [])

    def test_bare_assignment_only_outside_code(self):
        line = "API_" + "KEY=" + "Zq7" + "Vb9Lm2"
        self.assertEqual(rules(line, "monitor.env"), ["secret-assignment"])
        self.assertEqual(rules(line, "tool.py"), [])
        self.assertEqual(rules("TOKEN = os.environ['BORG_TOKEN']", "tool.py"), [])
        self.assertEqual(rules("API_KEY=${BORG_KEY}", "monitor.env"), [])

    def test_wifi_psk(self):
        self.assertEqual(rules("    psk=" + "hunter2" + "hunter2", "wpa_supplicant.conf"), ["wifi-psk"])
        self.assertEqual(rules('wpa_passphrase="' + "corr" + 'ect-horse"', "hostapd.conf"), ["wifi-psk"])
        self.assertEqual(rules("psk=<passphrase>", "wpa_supplicant.conf"), [])
        self.assertEqual(rules('char psk[65] = {0};', "wifi.c"), [])


class InfraRules(unittest.TestCase):
    def test_private_ipv4(self):
        for addr in (ip(10, 1, 2, 3), ip(172, 16, 0, 9), ip(172, 31, 255, 1), ip(192, 168, 1, 20),
                     ip(100, 64, 0, 1), ip(100, 127, 3, 4), ip(169, 254, 7, 7)):
            with self.subTest(addr=addr):
                self.assertEqual(rules("host " + addr + "."), ["private-ipv4"])
                self.assertEqual(rules("net " + addr + "/24"), ["private-ipv4"])

    def test_allowed_ipv4(self):
        for addr in ("127.0.0.1", "127.8.9.1", "0.0.0.0", "192.0.2.1", "198.51.100.7", "203.0.113.9",
                     "8.8.8.8", ip(172, 32, 0, 1), ip(100, 128, 0, 1), "1.2.3.4.5", "v10.2.3"):
            with self.subTest(addr=addr):
                self.assertEqual(rules("host " + addr), [])

    def test_ipv6(self):
        ula = "fd" + "12:3456:789a::1"
        link = "fe" + "80::1%eth0"
        self.assertEqual(rules("addr " + ula), ["private-ipv6"])
        self.assertEqual(rules("addr " + link), ["private-ipv6"])
        self.assertEqual(rules("addr [" + "fe" + "bf::2]:80"), ["private-ipv6"])
        for allowed in ("::1", "2001:db8::1", "2001:db8:0:1::5", "::", "12:34:56", "fe80"):
            with self.subTest(addr=allowed):
                self.assertEqual(rules("addr " + allowed), [])

    def test_tailnet(self):
        self.assertEqual(rules("open https://borg." + "tail1234" + ".ts" + ".net/"), ["tailnet-name"])
        self.assertEqual(rules("a name under *.ts" + ".net is private"), [])
        self.assertEqual(rules("tailscale serve publishes the page"), [])

    def test_mac(self):
        mac = ":".join(["3c", "71", "bf", "12", "34", "56"])
        self.assertEqual(rules("mac " + mac), ["mac-address"])
        self.assertEqual(rules("mac " + mac.replace(":", "-").upper()), ["mac-address"])
        for text in ("12:34:56", "2026-12-30 12:34:56.789", "de ad be ef 00 11 22 33",
                     "01:02:03:04:05:06:07:08", "aa:bb:cc:dd:ee", "00:00:5e:00:53:01",
                     "ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00", "0x3c71bf123456", "aa-bb:cc-dd:ee-ff"):
            with self.subTest(text=text):
                self.assertEqual(rules(text), [])

    def test_serial_by_id(self):
        concrete = "/dev/serial/by-id/" + "usb-Silicon_Labs_CP2102_0001-if00-port0"
        self.assertEqual(rules("port " + concrete), ["serial-by-id"])
        for text in ("/dev/serial/by-id/<device>", "/dev/serial/by-id/usb-*", "/dev/serial/by-id/",
                     "ls /dev/serial/by-id/ first", "/dev/serial/by-id/${PORT}", "/dev/ttyUSB0"):
            with self.subTest(text=text):
                self.assertEqual(rules(text), [])

    def test_coordinates(self):
        lat, lon = "52." + "5200", "13." + "4050"
        self.assertEqual(rules(f"at {lat}, {lon}"), ["coordinates"])
        self.assertEqual(rules(f"[{lat};-{lon}]"), ["coordinates"])
        for text in ("52.52, 13.40", "0.1357, 0.1378", "123.4567, 200.1234", "v1.2345, 2.3456x",
                     "freq 14.0740 MHz"):
            with self.subTest(text=text):
                self.assertEqual(rules(text), [])

    def test_line_numbers(self):
        text = "ok\nok\nhost " + ip(10, 0, 0, 7) + "\n"
        self.assertEqual([(f.line, f.rule) for f in G.scan_text("a.md", text)], [(3, "private-ipv4")])


# ---------------------------------------------------------------- images

class Images(Tmp):
    def test_clean_images(self):
        for name, data in (("a.jpg", jpeg()), ("b.png", png()), ("c.webp", webp(riff_chunk(b"VP8L", b"\x2f\x00"))),
                           ("d.gif", gif(b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00")), ("e.tif", tiff(False))):
            with self.subTest(name=name):
                self.assertEqual(self.scan(self.put(name, data)), [])

    def test_jpeg_exif_and_gps(self):
        self.assertEqual(self.scan(self.put("x.jpg", jpeg(segment(0xE1, b"Exif\x00\x00" + tiff(False))))),
                         [("x.jpg", "metadata")])
        self.assertEqual(sorted(self.scan(self.put("g.jpeg", jpeg(segment(0xE1, b"Exif\x00\x00" + tiff(True)))))),
                         [("g.jpeg", "metadata"), ("g.jpeg", "metadata-gps")])

    def test_jpeg_xmp_iptc(self):
        xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><exif:GPSLatitude>1</exif:GPSLatitude></x:xmpmeta>"
        self.assertEqual(sorted(self.scan(self.put("x.jpg", jpeg(segment(0xE1, xmp))))),
                         [("x.jpg", "metadata"), ("x.jpg", "metadata-gps")])
        self.assertEqual(self.scan(self.put("i.jpg", jpeg(segment(0xED, b"Photoshop 3.0\x00")))),
                         [("i.jpg", "metadata")])

    def test_png_metadata(self):
        self.assertEqual(sorted(self.scan(self.put("g.png", png(chunk(b"eXIf", tiff(True)))))),
                         [("g.png", "metadata"), ("g.png", "metadata-gps")])
        self.assertEqual(self.scan(self.put("e.png", png(chunk(b"eXIf", tiff(False))))), [("e.png", "metadata")])
        self.assertEqual(self.scan(self.put("x.png", png(chunk(b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<x/>")))),
                         [("x.png", "metadata")])
        self.assertEqual(self.scan(self.put("t.png", png(chunk(b"tEXt", b"Author\x00someone")))),
                         [("t.png", "metadata")])

    def test_webp_and_gif_metadata(self):
        self.assertEqual(sorted(self.scan(self.put("w.webp", webp(riff_chunk(b"VP8L", b"\x2f"),
                                                                  riff_chunk(b"EXIF", tiff(True)))))),
                         [("w.webp", "metadata"), ("w.webp", "metadata-gps")])
        self.assertEqual(self.scan(self.put("c.gif", gif(b"\x21\xfe\x03abc\x00"))), [("c.gif", "metadata")])

    def test_tiff_gps(self):
        self.assertEqual(sorted(self.scan(self.put("g.tif", tiff(True)))), [("g.tif", "metadata"), ("g.tif", "metadata-gps")])

    def test_broken_images_fail_closed(self):
        good_png = png()
        bad_crc = good_png[:29] + bytes([good_png[29] ^ 1]) + good_png[30:]
        for name, data in (("trunc.jpg", jpeg()[:30]), ("noeoi.jpg", jpeg()[:-2]), ("text.jpg", b"not a jpeg"),
                           ("crc.png", bad_crc), ("noend.png", good_png[:-12]), ("empty.png", b""),
                           ("bad.webp", b"RIFF\xff\xff\xff\xffWEBP"), ("bad.gif", b"GIF89a"),
                           ("bad.tif", b"II*\x00\xff\xff\x00\x00"), ("exif.jpg", jpeg(segment(0xE1, b"Exif\x00\x00XX")))):
            with self.subTest(name=name):
                self.assertEqual(self.scan(self.put(name, data)), [(name, "image-broken")])


# ---------------------------------------------------------------- fail closed

class FailClosed(Tmp):
    def test_binary_unreviewed(self):
        self.assertEqual(self.scan(self.put("blob.bin", b"\x00\x01\x02")), [("blob.bin", "binary-unreviewed")])
        self.assertEqual(self.scan(self.put("latin.txt", "caf\xe9".encode("latin-1"))),
                         [("latin.txt", "binary-unreviewed")])
        self.assertEqual(self.scan(self.put("nul.md", b"text\x00more")), [("nul.md", "binary-unreviewed")])

    def test_unreadable(self):
        self.assertEqual(self.scan("missing.md"), [("missing.md", "unreadable")])
        (self.dir / "adir").mkdir()
        self.assertEqual(self.scan("adir"), [("adir", "unreadable")])

    def test_git_tracked_but_missing(self):
        if not shutil.which("git"):
            self.skipTest("git not installed")
        subprocess.run(["git", "init", "-q", str(self.dir)], check=True)
        self.put("a.md", "fine\n")
        self.put("b.md", "fine\n")
        subprocess.run(["git", "-C", str(self.dir), "add", "a.md", "b.md"], check=True)
        (self.dir / "b.md").unlink()
        self.assertEqual([(f.path, f.rule) for f in G.run(self.dir)], [("b.md", "unreadable")])

    def test_git_failure_is_exit_2(self):
        with redirect_stdout(io.StringIO()), unittest.mock.patch("sys.stderr", io.StringIO()), \
                unittest.mock.patch.object(G, "git_files", side_effect=subprocess.CalledProcessError(128, "git")):
            self.assertEqual(cli.main(["--root", str(self.dir)]), 2)


# ---------------------------------------------------------------- allowlist

class Allowlist(Tmp):
    def setUp(self):
        super().setUp()
        self.addr = ip(10, 9, 8, 7)
        self.put("tests/t.py", "HOST = '" + self.addr + "'\n")

    def test_valid_entry_suppresses_and_is_used(self):
        self.allow([{"path": "tests/t.py", "rule": "private-ipv4", "match": self.addr,
                     "reason": "synthetic negative test input"}])
        self.assertEqual(self.scan("tests/t.py", G.ALLOWLIST), [])

    def test_glob_and_no_match(self):
        self.allow([{"path": "tests/*.py", "rule": "private-ipv4", "reason": "synthetic negative test input"}])
        self.assertEqual(self.scan("tests/t.py"), [])

    def test_missing_reason(self):
        for entry in ({"path": "tests/t.py", "rule": "private-ipv4"},
                      {"path": "tests/t.py", "rule": "private-ipv4", "reason": " "},
                      {"path": "tests/t.py", "rule": "no-such-rule", "reason": "synthetic negative test input"},
                      {"rule": "private-ipv4", "reason": "synthetic negative test input"},
                      {"path": "tests/t.py", "rule": "private-ipv4", "reason": "synthetic input", "line": 3}):
            with self.subTest(entry=entry):
                self.allow([entry])
                self.assertEqual(sorted(self.scan("tests/t.py")),
                                 [(G.ALLOWLIST, "allowlist-invalid"), ("tests/t.py", "private-ipv4")])

    def test_stale_entry(self):
        self.allow([{"path": "tests/t.py", "rule": "private-ipv4", "match": self.addr,
                     "reason": "synthetic negative test input"},
                    {"path": "tests/t.py", "rule": "mac-address", "reason": "no longer present in the file"}])
        self.assertEqual(self.scan("tests/t.py"), [(G.ALLOWLIST, "allowlist-stale")])

    def test_wrong_match_keeps_finding(self):
        self.allow([{"path": "tests/t.py", "rule": "private-ipv4", "match": ip(10, 0, 0, 1),
                     "reason": "synthetic negative test input"}])
        self.assertEqual(sorted(self.scan("tests/t.py")),
                         [(G.ALLOWLIST, "allowlist-stale"), ("tests/t.py", "private-ipv4")])

    def test_stale_only_for_scanned_paths(self):
        self.allow([{"path": "docs/*.md", "rule": "mac-address", "reason": "not part of this partial scan"}])
        self.put("ok.md", "fine\n")
        self.assertEqual(self.scan("ok.md"), [])

    def test_invalid_json_fails_closed(self):
        self.put(G.ALLOWLIST, "{not json")
        self.assertEqual(self.scan("tests/t.py"),
                         [(G.ALLOWLIST, "allowlist-invalid"), ("tests/t.py", "private-ipv4")])
        self.put(G.ALLOWLIST, json.dumps({"entries": []}))
        self.assertIn((G.ALLOWLIST, "allowlist-invalid"), self.scan("tests/t.py"))

    def test_binary_needs_entry(self):
        self.put("fw.bin", b"\x00\xff")
        self.assertEqual(self.scan("fw.bin"), [("fw.bin", "binary-unreviewed")])
        self.allow([{"path": "fw.bin", "rule": "binary-unreviewed", "reason": "reviewed build artefact, no data"}])
        self.assertEqual(self.scan("fw.bin"), [])


# ---------------------------------------------------------------- output and repo

class Output(Tmp):
    def test_text_and_json_are_masked(self):
        token = "gh" + "p_" + "Q" * 36
        self.put("leak.md", "x\n" + token + "\n")
        out = io.StringIO()
        with redirect_stdout(out), unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(cli.main(["--root", str(self.dir), str(self.dir / "leak.md")]), 1)
        self.assertIn("leak.md:2: secret-token", out.getvalue())
        self.assertNotIn(token, out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["--json", "--root", str(self.dir), str(self.dir)]), 1)
        doc = json.loads(out.getvalue())
        self.assertEqual(doc["count"], 1)
        self.assertEqual(doc["findings"][0]["rule"], "secret-token")
        self.assertNotIn(token, out.getvalue())
        self.assertNotIn("Q" * 9, out.getvalue())

    def test_clean_exit_0(self):
        self.put("ok.md", "loopback 127.0.0.1 and 2001:db8::1\n")
        with redirect_stdout(io.StringIO()), unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(cli.main(["--root", str(self.dir), str(self.dir / "ok.md")]), 0)


def _git_usable(root) -> bool:
    """A working git checkout: an export, a worktree whose main repo is not mounted, or a repo
    git calls dubious (other owner) cannot list files; the CI checkout can."""
    if not shutil.which("git"):
        return False
    try:
        return subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True,
                              timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class Repository(unittest.TestCase):
    @unittest.skipUnless(_git_usable(ROOT), "needs a usable git checkout (the CI step runs the gate itself)")
    def test_repository_is_clean(self):
        findings = G.run(ROOT)
        self.assertEqual([f.format() for f in findings], [])

    def test_allowlist_is_valid_and_small(self):
        entries, problems = G.load_allowlist(ROOT)
        self.assertEqual(problems, [])
        self.assertLessEqual(len(entries), 30)

    def test_ci_runs_gate_before_tests(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("python3 tools/public_gate.py", ci)
        self.assertLess(ci.index("tools/public_gate.py"), ci.index("unittest discover"))

    def test_doc_names_limits_and_stage(self):
        doc = (ROOT / "docs/PUBLIC_GATE.md").read_text(encoding="utf-8")
        for word in ("ADR-0016", "Stage A", "operator contract", "voluntary quality standard",
                     "git history", "visual and rights check", G.ALLOWLIST):
            self.assertIn(word.lower(), doc.lower())
        for rule in G.RULES:
            self.assertIn(f"`{rule}`", doc)


if __name__ == "__main__":
    unittest.main()
