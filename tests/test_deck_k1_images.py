# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only K1 clone image list of the RADIO view (#275, #6, #207): borg.core.k1_images,
GET /v0/radio k1_image and the k1-clone function of the module catalog. Stage A (ADR-0016):
invented image files of random bytes in a temp dir, loopback servers only, no hardware, no RF."""
import hashlib
import http.client
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import radio_clone  # noqa: E402
from borg.core import Registry, deck, k1_images, radio_view  # noqa: E402
from borg.core.__main__ import main as core_main  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402

SIZE = radio_clone.IMAGE_SIZE


def _name(i: int, data: bytes) -> str:
    return f"202612{1 + i // 24:02d}T{i % 24:02d}0000Z-{hashlib.sha256(data).hexdigest()[:8]}.img"


class _Dir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name) / "radio-images"
        self.dir.mkdir()

    def put(self, i: int, data: bytes | None = None, name: str | None = None) -> str:
        data = os.urandom(SIZE) if data is None else data
        name = name or _name(i, data)
        (self.dir / name).write_bytes(data)
        return name

    def view(self, path=None):
        return k1_images.view(k1_images.ImageDir(self.dir if path is None else path))


class ImageListTest(_Dir):
    def test_lists_name_size_time_and_computed_sha256(self):
        data = os.urandom(SIZE)
        name = self.put(3, data)
        v = self.view()
        self.assertTrue(v["available"])
        self.assertEqual(v["source"], {"kind": "image-dir", "status": "ok", "error": None})
        self.assertEqual(v["images"], [{
            "name": name, "size": SIZE, "time_utc": "2026-12-01T03:00:00Z",
            "sha256": hashlib.sha256(data).hexdigest(), "sha8_matches_name": True,
            "same_as_other": False}])
        self.assertEqual(v["skipped"], 0)

    def test_same_sha_as_other_image_is_the_verify_check(self):
        data = os.urandom(SIZE)
        a, b = self.put(1, data), self.put(2, data)
        c = self.put(3)
        by = {im["name"]: im for im in self.view()["images"]}
        self.assertTrue(by[a]["same_as_other"])
        self.assertTrue(by[b]["same_as_other"])
        self.assertFalse(by[c]["same_as_other"])

    def test_content_not_matching_the_name_is_flagged(self):
        name = self.put(1, os.urandom(SIZE), name="20261201T010000Z-00000000.img")
        im = self.view()["images"][0]
        self.assertEqual(im["name"], name)
        self.assertFalse(im["sha8_matches_name"])

    def test_limit_twenty_newest_first(self):
        names = [self.put(i) for i in range(25)]
        v = self.view()
        self.assertEqual(v["limit"], 20)
        self.assertEqual([im["name"] for im in v["images"]], sorted(names, reverse=True)[:20])

    def test_name_filter_uses_the_monitor_pattern(self):
        self.assertIs(k1_images.radio_clone.IMAGE_NAME, radio_clone.IMAGE_NAME)
        good = self.put(1)
        while True:   # sha8 needs a letter, or sha8.upper() is the same valid name (about 2 % of draws)
            data = os.urandom(SIZE)
            sha8 = hashlib.sha256(data).hexdigest()[:8]
            if sha8 != sha8.upper():
                break
        for bad in (f"20261201T010000Z-{sha8}.img.bak", f"x20261201T010000Z-{sha8}.img",
                    f"20261201T010000Z-{sha8.upper()}.img", f"20261201T010000Z-{sha8}.json",
                    "notes.txt", f"20261201T0100Z-{sha8}.img"):
            self.put(0, data, name=bad)
        v = self.view()
        self.assertEqual([im["name"] for im in v["images"]], [good])
        self.assertEqual(v["skipped"], 0)

    def test_symlinks_are_refused(self):
        target = pathlib.Path(self.dir.parent) / "outside.img"
        data = os.urandom(SIZE)
        target.write_bytes(data)
        (self.dir / _name(5, data)).symlink_to(target)
        good = self.put(1)
        v = self.view()
        self.assertEqual([im["name"] for im in v["images"]], [good])
        self.assertEqual(v["skipped"], 1)
        link = pathlib.Path(self.dir.parent) / "link-dir"
        link.symlink_to(self.dir)
        v = self.view(link)
        self.assertFalse(v["available"])
        self.assertIn(v["source"]["error"], ("NotADirectoryError", "OSError"))

    def test_symlink_swapped_in_after_listing_is_not_followed(self):
        data = os.urandom(SIZE)
        name = self.put(1, data)
        target = pathlib.Path(self.dir.parent) / "outside.img"
        target.write_bytes(data)
        real_read = k1_images._read

        def swap(dfd, n):
            (self.dir / n).unlink()
            (self.dir / n).symlink_to(target)
            return real_read(dfd, n)
        with mock.patch.object(k1_images, "_read", swap):
            v = self.view()
        self.assertEqual(v["images"], [])
        self.assertEqual(v["skipped"], 1)
        self.assertTrue((self.dir / name).is_symlink())

    def test_bad_entries_are_skipped(self):
        good = self.put(1)
        self.put(2, os.urandom(SIZE - 1))
        self.put(3, os.urandom(SIZE + 1))
        self.put(4, b"")
        data = os.urandom(SIZE)
        self.put(0, data, name=f"20261399T250000Z-{hashlib.sha256(data).hexdigest()[:8]}.img")
        (self.dir / "20261201T050000Z-0123abcd.img").mkdir()
        os.mkfifo(self.dir / "20261201T060000Z-0123abce.img")
        v = self.view()
        self.assertEqual([im["name"] for im in v["images"]], [good])
        self.assertEqual(v["skipped"], 6)

    def test_reads_at_most_image_size_plus_one(self):
        self.put(1)
        sizes = []
        real = os.read

        def spy(fd, n):
            sizes.append(n)
            return real(fd, n)
        with mock.patch.object(k1_images.os, "read", spy):
            self.view()
        self.assertTrue(sizes)
        self.assertTrue(all(n <= SIZE + 1 for n in sizes))

    def test_missing_dir_is_unavailable_and_never_created(self):
        missing = self.dir.parent / "absent"
        v = self.view(missing)
        self.assertFalse(v["available"])
        self.assertEqual(v["images"], [])
        self.assertEqual(v["source"]["status"], "error")
        self.assertFalse(missing.exists())

    def test_unreadable_or_file_instead_of_dir(self):
        f = self.dir.parent / "plain"
        f.write_bytes(b"x")
        self.assertFalse(self.view(f)["available"])
        self.put(1)
        if os.geteuid() != 0:
            os.chmod(self.dir, 0)
            self.addCleanup(os.chmod, self.dir, 0o700)
            self.assertFalse(self.view()["available"])

    def test_not_configured(self):
        v = k1_images.view(None)
        self.assertFalse(v["available"])
        self.assertEqual(v["source"], {"kind": "none", "status": "none", "error": None})

    def test_no_bytes_no_path_in_output_or_errors(self):
        data = os.urandom(SIZE)
        self.put(1, data)
        for path in (self.dir, self.dir.parent / "absent"):
            out = json.dumps(self.view(path))
            self.assertNotIn(str(self.dir.parent), out)
            self.assertNotIn(self.dir.parent.name, out)
            self.assertNotIn(data.hex()[:64], out)
            self.assertNotIn(str(self.dir.parent), repr(k1_images.ImageDir(path)))

    def test_no_write_methods(self):
        src = pathlib.Path(k1_images.__file__).read_text(encoding="utf-8")
        for w in ("O_WRONLY", "O_RDWR", "O_CREAT", "O_APPEND", "O_TRUNC", "mkdir", "makedirs",
                  "unlink", "rename", "replace(", "remove(", "chmod", "chown", "rmdir",
                  "truncate", "os.write", ".write(", "utime", "symlink_to", "os.symlink", "builtins"):
            self.assertNotIn(w, src)
        public = {n for n in dir(k1_images.ImageDir) if not n.startswith("_")}
        self.assertEqual(public, {"kind", "read"})

    def test_directory_unchanged_by_reads(self):
        for i in range(3):
            self.put(i)
        before = {p.name: (p.stat().st_mtime_ns, p.stat().st_mode) for p in self.dir.iterdir()}
        mode = self.dir.stat().st_mode
        self.view()
        self.assertEqual(before, {p.name: (p.stat().st_mtime_ns, p.stat().st_mode)
                                  for p in self.dir.iterdir()})
        self.assertEqual(mode, self.dir.stat().st_mode)


class RadioViewAndCatalogTest(_Dir):
    def server(self, **kw):
        lock = threading.Lock()
        srv = CoreServer(Registry(heartbeat_ttl_s=5), clock=lambda: 100.0, lock=lock,
                         **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        self.assertEqual(srv.address[0], "127.0.0.1")
        return srv

    @staticmethod
    def get(srv, path):
        h, port = srv.address
        conn = http.client.HTTPConnection(h, port, timeout=10)
        try:
            conn.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{port}")
            conn.endheaders()
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def k1_function(self, srv):
        code, body = self.get(srv, "/v0/deck/modules")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertEqual(deck.validate_manifest(d), [])
        radio = next(m for m in d["modules"] if m["id"] == "radio")
        return radio, next(f for f in d["functions"] if f["id"] == "k1-clone"), body

    def test_radio_view_lists_images_rig_unchanged(self):
        data = os.urandom(SIZE)
        name = self.put(1, data)
        srv = self.server(radio_images=k1_images.ImageDir(self.dir))
        code, body = self.get(srv, "/v0/radio")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertTrue(d["k1_image"]["available"])
        self.assertEqual(d["k1_image"]["images"][0]["name"], name)
        self.assertEqual(d["display_state"], radio_view.UNKNOWN_RX)
        self.assertEqual(d["backend"]["kind"], "none")
        self.assertFalse(d["tx_authority"])
        self.assertTrue(all(a["enabled"] is False for a in d["actions"]))
        self.assertNotIn(str(self.dir.parent).encode(), body)
        self.assertNotIn(data.hex()[:64].encode(), body)

    def test_without_flag_unavailable_as_before(self):
        srv = self.server()
        d = json.loads(self.get(srv, "/v0/radio")[1])
        self.assertFalse(d["k1_image"]["available"])
        radio, fn, _ = self.k1_function(srv)
        self.assertEqual(fn["status"], "tool")
        self.assertIn("--radio-images DIR not configured", fn["missing"])

    def test_catalog_function_stays_tool_and_radio_data_from_rig_only(self):
        self.put(1)
        self.put(2)
        srv = self.server(radio_images=k1_images.ImageDir(self.dir))
        radio, fn, body = self.k1_function(srv)
        self.assertEqual(fn["status"], "tool")
        self.assertIn("RADIO lists 2 saved images", fn["missing"])
        self.assertEqual(radio["state"], "offline")
        self.assertEqual(radio["data"], "offline")
        self.assertNotIn(str(self.dir.parent).encode(), body)

    def test_catalog_unreadable_dir(self):
        srv = self.server(radio_images=k1_images.ImageDir(self.dir.parent / "absent"))
        radio, fn, body = self.k1_function(srv)
        self.assertEqual(fn["status"], "tool")
        self.assertIn("cannot be read (error: FileNotFoundError)", fn["missing"])
        self.assertNotIn(b"absent", body)

    def test_radio_observation_uses_rig_only(self):
        rig_ok = {"backend": {"kind": "rigctld", "status": "ok"}, "display_state": "RX"}
        for k1 in (k1_images.view(None), {"available": True, "images": [{}]}):
            o = deck.radio_observation(dict(rig_ok, k1_image=k1))
            self.assertEqual((o["data"], o["health_state"]), ("live", "ok"))
            o = deck.radio_observation({"backend": {"kind": "none", "status": "none"},
                                        "k1_image": k1})
            self.assertEqual(o["data"], "offline")

    def test_cli_flag_passes_image_dir_without_creating_it(self):
        missing = self.dir.parent / "never-created"
        seen = {}

        class Stop(Exception):
            pass

        def fake_server(*a, **kw):
            seen.update(kw)
            raise Stop
        with mock.patch("borg.core.__main__.CoreServer", fake_server), \
                mock.patch("borg.core.__main__.SimulatedNodes"):
            with self.assertRaises(Stop):
                core_main(["--manifests", str(ROOT / "contracts" / "examples"),
                           "--radio-images", str(missing)])
        self.assertIsInstance(seen["radio_images"], k1_images.ImageDir)
        self.assertFalse(missing.exists())
        self.assertFalse(k1_images.view(seen["radio_images"])["available"])


if __name__ == "__main__":
    unittest.main()
