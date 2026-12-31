#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Time every test of the suite and list the slowest ones (#302).

    python3 -B -I tools/test_timing.py                     # whole suite, top 20
    python3 -B -I tools/test_timing.py -p 'test_radio*.py' # some modules
    python3 -B -I tools/test_timing.py --max-seconds 5     # fail on slow tests

Runs the same discovery as `python3 -m unittest discover -s tests`. Prints the
total wall time, the slowest tests and the slowest modules (sum of their tests
without setUpClass time). Exit 0: all tests passed and none is above --max-seconds,
1: a test failed or is too slow, 2: usage error. Timing depends on the host
and its load, so the limit is a guard for lanes, not a test in the suite.
"""
import argparse
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TimingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timings = {}
        self._start = None

    def startTest(self, test):
        self._start = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        if self._start is not None:
            self.timings[test.id()] = time.perf_counter() - self._start
            self._start = None


def module_of(test_id):
    return test_id.split(".", 1)[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-s", "--start", default=str(ROOT / "tests"), help="test directory (default tests/)")
    ap.add_argument("-p", "--pattern", default="test*.py", help="module pattern (default test*.py)")
    ap.add_argument("-n", "--top", type=int, default=20, help="number of tests and modules to list")
    ap.add_argument("--max-seconds", type=float, default=None,
                    help="exit 1 if a single test takes longer than this")
    args = ap.parse_args(argv)
    if args.top < 0 or (args.max_seconds is not None and args.max_seconds <= 0):
        ap.error("--top must be >= 0 and --max-seconds > 0")

    suite = unittest.defaultTestLoader.discover(args.start, pattern=args.pattern, top_level_dir=args.start)
    runner = unittest.TextTestRunner(stream=sys.stderr, verbosity=0, resultclass=TimingResult)
    t0 = time.perf_counter()
    result = runner.run(suite)
    total = time.perf_counter() - t0

    timings = result.timings
    modules = {}
    for tid, sec in timings.items():
        modules[module_of(tid)] = modules.get(module_of(tid), 0.0) + sec
    print(f"total {total:.1f} s, {len(timings)} tests, sum of tests {sum(timings.values()):.1f} s")
    print(f"slowest {args.top} tests:")
    for tid, sec in sorted(timings.items(), key=lambda kv: -kv[1])[:args.top]:
        print(f"  {sec:7.2f} s  {tid}")
    print(f"slowest {args.top} modules (sum of tests):")
    for mod, sec in sorted(modules.items(), key=lambda kv: -kv[1])[:args.top]:
        print(f"  {sec:7.2f} s  {mod}")

    rc = 0 if result.wasSuccessful() else 1
    if args.max_seconds is not None:
        slow = sorted(((s, t) for t, s in timings.items() if s > args.max_seconds), reverse=True)
        for sec, tid in slow:
            print(f"TOO SLOW {sec:.2f} s > {args.max_seconds:g} s: {tid}")
        if slow:
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
