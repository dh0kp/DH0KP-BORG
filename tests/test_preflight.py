# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Preflight (#24) is read-only and reports without host details."""
import importlib.util
import errno
import io
import json
import os
import re
import pathlib
import socket
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("preflight", ROOT / "tools" / "preflight.py")
pf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pf)


class PreflightTests(unittest.TestCase):
    def test_python_and_root_checks(self):
        self.assertTrue(pf.check_python((3, 13, 5))["ok"])
        self.assertFalse(pf.check_python((3, 9, 0))["ok"])
        self.assertFalse(pf.check_not_root(0)["ok"])
        self.assertTrue(pf.check_not_root(1000)["ok"])

    def test_port_check_detects_busy_port_and_releases_it(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        try:
            self.assertFalse(pf.check_port_free(port)["ok"])
        finally:
            s.close()
        self.assertTrue(pf.check_port_free(port)["ok"])
        self.assertTrue(pf.check_port_free(port)["ok"])  # first check did not keep it

    def test_data_dir_checks_and_nothing_created(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "a", "b")
            res = pf.check_data_dir(target, 1)
            self.assertFalse(res[0]["ok"])  # missing dir would break ReadWritePaths=
            self.assertTrue(res[1]["ok"])
            self.assertFalse(os.path.exists(os.path.join(d, "a")))  # read-only: nothing created
            self.assertTrue(pf.check_data_dir(d, 1)[0]["ok"])
            self.assertFalse(pf.check_data_dir(d, 10 ** 12)[1]["ok"])
            f = os.path.join(d, "file")
            open(f, "w").close()
            self.assertEqual(pf.check_data_dir(f, 1)[0]["detail"], "exists but is not a directory")

    def test_port_check_tolerates_time_wait(self):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        c = socket.create_connection(("127.0.0.1", port))
        conn, _ = srv.accept()
        conn.close()  # server side closes first -> TIME_WAIT on the server port
        c.close()
        srv.close()
        self.assertTrue(pf.check_port_free(port)["ok"])

    def test_memory_parsing(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("MemTotal: 4000000 kB\nMemAvailable: 1048576 kB\n")
        try:
            self.assertTrue(pf.check_memory(512, f.name)["ok"])
            self.assertFalse(pf.check_memory(2048, f.name)["ok"])
        finally:
            os.unlink(f.name)
        self.assertFalse(pf.check_memory(1, "/nonexistent/meminfo")["ok"])

    def test_json_output_has_no_host_details(self):
        with tempfile.TemporaryDirectory() as d:
            buf = io.StringIO()
            with redirect_stdout(buf):
                pf.main(["--json", "--port", "0", "--data", d, "--min-mem-mb", "1"])
            out = buf.getvalue()
        doc = json.loads(out)
        self.assertEqual(doc["preflight"], "borg-core")
        details = " ".join(c["detail"] for c in doc["checks"])
        for secret in (d, os.path.expanduser("~")):
            self.assertNotIn(secret, out)
        # Word match, so a host called e.g. "core" does not clash with fixed words.
        self.assertIsNone(re.search(rf"(?<![\w.-]){re.escape(socket.gethostname())}(?![\w.-])", details))

    def test_port_check_sees_ipv6_listener(self):
        if not socket.has_ipv6:
            self.skipTest("no IPv6")
        try:
            s = socket.socket(socket.AF_INET6)
        except OSError:
            self.skipTest("IPv6 disabled in the kernel")
        try:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            s.bind(("::1", 0))
        except OSError:
            s.close()
            self.skipTest("no IPv6 loopback")
        s.listen()
        port = s.getsockname()[1]
        try:
            if pf._bind_error(socket.AF_INET, "127.0.0.1", port) is not None:
                self.skipTest("IPv4 side of the port taken by chance")
            res = pf.check_port_free(port)
        finally:
            s.close()
        self.assertFalse(res["ok"], "IPv6 listener not detected")
        self.assertIn("IPv6", res["detail"])

    def test_port_check_survives_missing_ipv6(self):
        real = socket.socket

        def no_v6(family=socket.AF_INET, *a, **kw):
            if family == socket.AF_INET6:
                raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
            return real(family, *a, **kw)

        from unittest import mock
        with mock.patch.object(pf.socket, "socket", no_v6):
            res = pf.check_port_free(0)
        self.assertTrue(res["ok"], res)

    def test_unit_template_is_hardened_and_loopback_only(self):
        unit = (ROOT / "deploy" / "systemd" / "borg-core.service").read_text()
        for line in ("NoNewPrivileges=yes", "PrivateDevices=yes", "DevicePolicy=closed",
                     "ProtectSystem=strict", "IPAddressDeny=any", "IPAddressAllow=localhost",
                     "CapabilityBoundingSet=", "MemoryMax=", "CPUQuota=", "ExecStartPre="):
            with self.subTest(line=line):
                self.assertIn(line, unit)
        self.assertNotIn("User=root", unit)
        self.assertIn("TEMPLATE ONLY", unit)


if __name__ == "__main__":
    unittest.main()
