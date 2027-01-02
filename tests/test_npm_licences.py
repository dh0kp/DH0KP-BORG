# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Licence check over the Astro lockfile (ADR-0020 step 5, #25). Reads metadata only."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import npm_licences as nl  # noqa: E402

LOCK = json.loads((ROOT / "site" / "astro" / "package-lock.json").read_text(encoding="utf-8"))


def lock(**pkgs):
    return {"lockfileVersion": 3, "packages": {"": {"name": "x"},
                                               **{f"node_modules/{k}": v for k, v in pkgs.items()}}}


class RepositoryLockfile(unittest.TestCase):
    def test_every_package_passes(self):
        self.assertEqual(nl.check(LOCK), [])

    def test_every_decision_is_still_needed(self):
        self.assertEqual(nl.unused_decisions(LOCK), [])

    def test_decided_packages_are_build_time_only(self):
        # The copyleft packages must not become required runtime parts of the site build
        # without a new look: only lightningcss itself is a non-optional one.
        for path, p in LOCK["packages"].items():
            if path and not nl.expression_allowed(p["license"]):
                with self.subTest(path):
                    self.assertTrue(p.get("optional") is True or nl.package_name(path) == "lightningcss")


class Rules(unittest.TestCase):
    def test_expressions(self):
        for e in ("MIT", "Apache-2.0 AND MIT", "MIT OR GPL-3.0-only", "BlueOak-1.0.0"):
            self.assertTrue(nl.expression_allowed(e), e)
        for e in ("GPL-3.0-only", "MIT AND LGPL-3.0-or-later", "(MIT OR Apache-2.0)", "MIT WITH x",
                  "UNLICENSED", "SEE LICENSE IN LICENSE", "", None, "mit"):
            self.assertFalse(nl.expression_allowed(e), e)

    def test_missing_and_foreign_licences(self):
        f = nl.check(lock(a={"version": "1", "license": "MIT"}, b={"version": "2"},
                          c={"version": "3", "license": "GPL-3.0-only"}))
        self.assertEqual([(x.package, x.problem.split()[0]) for x in f], [("b", "no"), ("c", "licence")])

    def test_decision_needs_name_and_exact_licence(self):
        ok = lock(lightningcss={"version": "1", "license": "MPL-2.0"})
        self.assertEqual(nl.check(ok), [])
        changed = lock(lightningcss={"version": "1", "license": "MPL-2.0 AND GPL-3.0-only"})
        self.assertEqual(len(nl.check(changed)), 1)
        other = lock(**{"other-css": {"version": "1", "license": "MPL-2.0"}})
        self.assertEqual(len(nl.check(other)), 1)

    def test_nested_package_name(self):
        self.assertEqual(nl.package_name("node_modules/a/node_modules/@s/b"), "@s/b")

    def test_not_a_lockfile(self):
        for bad in ({}, {"lockfileVersion": 2, "packages": {}}, [], {"lockfileVersion": 3}):
            with self.subTest(bad):
                self.assertEqual(nl.check(bad)[0].package, "<lockfile>")


if __name__ == "__main__":
    unittest.main()
