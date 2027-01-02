# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Hamlib rigctld/rotctld adapter (#46 PoC 1): fake daemon locally, Hamlib dummy in CI."""
import pathlib
import shutil
import socket
import subprocess
import sys
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))
from borg import manifest  # noqa: E402
from borg.adapters.hamlib import (HamlibProtocolError, HamlibRprtError, HamlibTimeout,  # noqa: E402
                                  Mode, Position, RigctldClient, RotctldClient,
                                  SafetyRefusal, capability_manifest, require_loopback)
from fake_rigctld import FakeDaemon  # noqa: E402

FORBIDDEN_RIG = ["T", "T 1", "\\set_ptt 1", "\x87", "\\x87", "+T 1", "set_ptt", "L", "U", "w"]
FORBIDDEN_ROT = ["P", "M", "K", "S", "R"]


def wait(pred, timeout=1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class FakeCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDaemon().__enter__()
        self.addCleanup(self.fake.__exit__)

    def rig(self, **kw):
        c = RigctldClient("127.0.0.1", self.fake.port, timeout=kw.pop("timeout", 1.0), **kw)
        self.addCleanup(c.close)
        return c


class ReadTests(FakeCase):
    def test_reads_frequency_mode_ptt(self):
        r = self.rig()
        self.assertEqual(r.get_frequency(), 145000000)
        self.assertEqual(r.get_mode(), Mode("FM", 15000))
        self.assertFalse(r.get_ptt())
        self.assertEqual(self.fake.received, ["+f", "+m", "+t"])

    def test_ptt_not_available_is_unknown_not_released(self):
        """CI finding: Hamlib's dummy rig answers get_ptt with RPRT -11."""
        self.fake.faults["t"] = "enavail"
        r = self.rig()
        self.assertIsNone(r.get_ptt())
        self.assertGreater(r.get_frequency(), 0)   # client still usable afterwards
        self.fake.faults["t"] = "rprt"
        with self.assertRaises(HamlibRprtError):
            r.get_ptt()

    def test_ptt_state_is_reported_not_changed(self):
        self.fake.ptt = 1
        self.assertTrue(self.rig().get_ptt())
        self.assertTrue(all(not l.lstrip("+").startswith("T") for l in self.fake.received))

    def test_rotor_position(self):
        rot = RotctldClient("127.0.0.1", self.fake.port, timeout=1.0)
        self.addCleanup(rot.close)
        self.assertEqual(rot.get_position(), Position(0.0, 0.0))
        self.assertEqual(self.fake.received, ["+p"])


class ParserTests(FakeCase):
    def test_negative_rprt(self):
        self.fake.faults["f"] = "rprt"
        with self.assertRaises(HamlibRprtError) as cm:
            self.rig().get_frequency()
        self.assertEqual(cm.exception.code, -1)

    def test_garbage_missing_header_bad_value(self):
        for cmd, fault, call in (("f", "garbage", "get_frequency"), ("m", "noheader", "get_mode"),
                                 ("f", "badvalue", "get_frequency"), ("t", "badvalue", "get_ptt")):
            with self.subTest(fault=fault, cmd=cmd):
                self.fake.faults = {cmd: fault}
                with self.assertRaises(HamlibProtocolError):
                    getattr(self.rig(), call)()

    def test_timeout_and_recovery(self):
        self.fake.faults["f"] = "hang"
        r = self.rig(timeout=0.3)
        with self.assertRaises(HamlibTimeout):
            r.get_frequency()
        self.fake.faults.clear()  # a fresh connection is used after the failure
        self.assertEqual(r.get_frequency(), 145000000)

    def test_parser_unit_cases(self):
        r = self.rig()
        for reply in ("get_freq:\nFrequency: 1\nFrequency: 2\nRPRT 0\n",   # duplicate
                      "get_freq:\nFrequency: 1\nExtra: 2\nRPRT 0\n",        # extra field
                      "get_mode:\nFrequency: 1\nRPRT 0\n",                  # wrong header
                      "get_freq:\nFrequency: 0\nRPRT 0\n",                  # zero Hz
                      "get_freq:\nRPRT 0\n"):                               # missing field
            with self.subTest(reply=reply):
                self.fake._answer = lambda line, rep=reply: rep
                with self.assertRaises(HamlibProtocolError):
                    r.get_frequency()


class LoopbackTests(unittest.TestCase):
    def test_non_loopback_refused(self):
        for host in ("192.0.2.1", "10.0.0.1", "0.0.0.0", "::", "example.invalid",
                     "localhost", "", "2001:db8::1", None):
            with self.subTest(host=host), self.assertRaises(ValueError):
                RigctldClient(host, 4532)
            with self.subTest(host=host, rot=True), self.assertRaises(ValueError):
                RotctldClient(host, 4533)

    def test_loopback_accepted(self):
        for host in ("127.0.0.1", "::1", "127.0.0.2"):
            self.assertEqual(require_loopback(host), host)

    def test_bad_port(self):
        for port in (0, 70000, "4532", True):
            with self.assertRaises(ValueError):
                RigctldClient("127.0.0.1", port)


class SafetyTests(FakeCase):
    def test_tune_needs_allow_tune(self):
        r = self.rig()
        with self.assertRaises(SafetyRefusal):
            r.set_frequency(14074000)
        with self.assertRaises(SafetyRefusal):
            r.set_mode("USB", 2400)
        self.assertEqual(self.fake.received, [])
        for truthy in (1, "yes"):
            with self.assertRaises(SafetyRefusal):
                self.rig(allow_tune=truthy).set_frequency(14074000)
        self.assertEqual(self.fake.received, [])

    def test_tune_with_allow_tune(self):
        r = self.rig(allow_tune=True)
        r.set_frequency(14074000)
        r.set_mode("USB", 2400)
        self.assertEqual(r.get_frequency(), 14074000)
        self.assertEqual(r.get_mode(), Mode("USB", 2400))
        self.assertEqual(self.fake.received[:2], ["+F 14074000", "+M USB 2400"])

    def test_tune_argument_injection_refused(self):
        r = self.rig(allow_tune=True)
        for bad in ("USB\nT 1", "USB T", "usb", ""):
            with self.subTest(mode=bad), self.assertRaises(ValueError):
                r.set_mode(bad)
        for bad in (0, -1, 1.5, "14074000", True):
            with self.subTest(hz=bad), self.assertRaises(ValueError):
                r.set_frequency(bad)
        with self.assertRaises(SafetyRefusal):
            r._transact("M", "USB\nT", "1")
        self.assertEqual(self.fake.received, [])

    def test_ptt_never_reaches_daemon(self):
        r = self.rig(allow_tune=True)
        self.assertFalse(hasattr(r, "raw"))
        with self.assertRaises(SafetyRefusal):
            r.set_ptt(True)
        for cmd in FORBIDDEN_RIG:
            with self.subTest(cmd=cmd), self.assertRaises(SafetyRefusal):
                r._transact(cmd)
            with self.subTest(cmd=cmd, args=True), self.assertRaises(SafetyRefusal):
                r._transact(cmd, "1")
        r.get_frequency()  # the connection works, so silence above is not an accident
        self.assertTrue(wait(lambda: self.fake.received == ["+f"]))
        self.assertEqual(self.fake.received, ["+f"])

    def test_rotor_motion_never_reaches_daemon(self):
        rot = RotctldClient("127.0.0.1", self.fake.port, timeout=1.0)
        self.addCleanup(rot.close)
        for meth, args in (("set_position", (90.0, 0.0)), ("move", (2, 5)), ("park", ()),
                           ("stop", ())):
            with self.subTest(meth=meth), self.assertRaises(SafetyRefusal):
                getattr(rot, meth)(*args)
        for cmd in FORBIDDEN_ROT + ["f", "F"]:
            with self.subTest(cmd=cmd), self.assertRaises(SafetyRefusal):
                rot._transact(cmd, "90", "0")
        rot.get_position()
        self.assertTrue(wait(lambda: self.fake.received == ["+p"]))
        self.assertEqual(self.fake.received, ["+p"])


class ManifestTests(unittest.TestCase):
    def test_manifest_valid_and_read_only(self):
        doc = capability_manifest()
        self.assertEqual(manifest.validate(doc), [])
        for cap in doc["capabilities"]:
            self.assertEqual(cap["safety_class"], "none")
            self.assertIsNone(manifest.required_safety_class(cap["interface"]))
            self.assertEqual(cap["status"], "simulated")
            self.assertEqual({e["kind"] for e in cap["evidence"]}, {"simulation"})


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _RealDaemon(unittest.TestCase):
    BINARY = ""
    PROBE = b""   # read-only command that the daemon answers

    def start(self):
        exe = shutil.which(self.BINARY)
        if not exe:
            self.skipTest(f"{self.BINARY} not installed (Hamlib runs in CI only)")
        port = _free_port()
        # -m 1: Hamlib dummy model; -T: listen address; -t: TCP port.
        proc = subprocess.Popen([exe, "-m", "1", "-T", "127.0.0.1", "-t", str(port)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)

        def stop():
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
            proc.stderr.close()
        self.addCleanup(stop)
        end = time.monotonic() + 10
        good = 0
        while True:
            if proc.poll() is not None:
                self.fail(f"{self.BINARY} exited: {proc.stderr.read().decode(errors='replace')}")
            try:
                # A full read-only exchange, not only a connect: a daemon that
                # accepts but is not yet serving resets the next connection (CI).
                # Read the whole answer and close cleanly (unread bytes make the
                # kernel send RST), and ask for two good rounds in a row: a
                # single probe still let the first client be reset on CI (#46).
                self._probe(port)
                good += 1
                if good >= 2:
                    return port
            except OSError:
                good = 0
                if time.monotonic() > end:
                    self.fail(f"{self.BINARY} did not listen on port {port}")
                time.sleep(0.1)

    def _probe(self, port):
        """One read-only command, then end our side and read until the daemon closes:
        nothing stays unread, so the close is a clean FIN and never an RST."""
        with socket.create_connection(("127.0.0.1", port), timeout=1.0) as s:
            s.sendall(self.PROBE)
            s.shutdown(socket.SHUT_WR)
            buf = b""
            while True:
                chunk = s.recv(256)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > 4096:
                    raise OSError("answer too long")
            if not buf.strip():
                raise OSError("no answer yet")


class RealRigctldTests(_RealDaemon):
    BINARY = "rigctld"
    PROBE = b"f\n"   # get frequency

    def test_dummy_rig_read_and_tune(self):
        port = self.start()
        with RigctldClient("127.0.0.1", port, timeout=3.0) as ro:
            self.assertGreater(ro.get_frequency(), 0)
            self.assertIsInstance(ro.get_mode(), Mode)
            self.assertIn(ro.get_ptt(), (False, None))   # dummy rig may answer RPRT -11
            with self.assertRaises(SafetyRefusal):
                ro.set_frequency(14074000)
        with RigctldClient("127.0.0.1", port, timeout=3.0, allow_tune=True) as rw:
            rw.set_frequency(14074000)
            self.assertEqual(rw.get_frequency(), 14074000)
            rw.set_mode("USB", 2400)
            self.assertEqual(rw.get_mode().mode, "USB")
            self.assertFalse(rw.get_ptt())


class RealRotctldTests(_RealDaemon):
    BINARY = "rotctld"
    PROBE = b"p\n"   # get position

    def test_dummy_rotor_position_only(self):
        port = self.start()
        with RotctldClient("127.0.0.1", port, timeout=3.0) as rot:
            self.assertIsInstance(rot.get_position(), Position)
            with self.assertRaises(SafetyRefusal):
                rot.set_position(90.0, 0.0)


if __name__ == "__main__":
    unittest.main()
