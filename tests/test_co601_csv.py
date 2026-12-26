# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
from io import StringIO
import unittest

from tools.co601_csv import readings


class OfflineTests(unittest.TestCase):
    def test_mapping(self):
        data = "\ufeffU;T;X\nmV;2026-12-26T12:00:00Z;-1500,0\n"
        result, = readings(StringIO(data), "DC", ("T", "X", "U"), ";", ",")
        self.assertEqual((result["value"], result["unit"], result["live"]), (-1.5, "V", False))

    def test_current(self):
        data = "time,value,unit\n2026-12-26T12:00:00+01:00,2.1,A\n"
        result, = readings(StringIO(data), "AC")
        self.assertEqual((result["value"], result["mode"]), (2.1, "AC"))

    def test_invalid(self):
        for row in ("", "2026-12-26T12:00:00,1,V", "2026-12-26T12:00:00Z,OL,V",
                    "2026-12-26T12:00:00Z,NaN,A", "2026-12-26T12:00:00Z,1,kV",
                    "2026-12-26T12:00:00Z,1"):
            with self.subTest(row=row), self.assertRaises(ValueError):
                list(readings(StringIO("time,value,unit\n" + row), "DC"))
