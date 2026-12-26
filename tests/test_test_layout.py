# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Every test file keeps `unittest.main()` last, so running a file directly
runs all of its tests (found in the review of #99)."""
import ast
import pathlib
import unittest

TESTS = pathlib.Path(__file__).resolve().parent


class LayoutTests(unittest.TestCase):
    def test_main_block_is_last(self):
        late = []
        for f in sorted(TESTS.glob("test_*.py")):
            body = ast.parse(f.read_text(encoding="utf-8")).body
            seen = False
            for node in body:
                if isinstance(node, ast.If) and "unittest.main" in ast.unparse(node):
                    seen = True
                elif seen:
                    late.append(f"{f.name}:{node.lineno}")
        self.assertEqual(late, [], "code after the __main__ block is skipped when run directly")


if __name__ == "__main__":
    unittest.main()
