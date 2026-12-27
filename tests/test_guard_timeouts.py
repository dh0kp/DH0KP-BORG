# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Station timeout relations (#5). Checks relations only, no measured values."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.guard import MotorConfig, TxConfig, timeout_findings  # noqa: E402


class TimeoutFindingsTests(unittest.TestCase):
    def test_defaults_are_consistent(self):
        self.assertEqual(timeout_findings(TxConfig(), MotorConfig(), tick_s=0.5), [])

    def test_k1_profile_needs_tx_timeout_within_radio_tot(self):
        f = timeout_findings(TxConfig(), tick_s=0.5, radio_tot_s=15)
        self.assertTrue(any("radio TOT" in x for x in f))
        self.assertEqual(timeout_findings(TxConfig(tx_timeout_s=14), tick_s=0.5, radio_tot_s=15), [])

    def test_f1_tick_period(self):
        self.assertTrue(any(x.startswith("F1") for x in timeout_findings(TxConfig(), tick_s=0.6)))

    def test_order_of_timeouts(self):
        self.assertTrue(timeout_findings(TxConfig(link_timeout_s=200), tick_s=0.5))
        self.assertTrue(timeout_findings(TxConfig(tx_timeout_s=400), tick_s=0.5))
        self.assertTrue(timeout_findings(TxConfig(lockout_on_tx_timeout=False), tick_s=0.5))
        self.assertTrue(timeout_findings(motor=MotorConfig(motion_timeout_s=400), tick_s=0.5))
        self.assertTrue(timeout_findings(motor=MotorConfig(reverse_dead_time_s=0), tick_s=0.5))

    def test_motion_timeout_against_full_turn(self):
        self.assertTrue(timeout_findings(motor=MotorConfig(), tick_s=0.5, motor_full_turn_s=30))
        self.assertEqual(timeout_findings(motor=MotorConfig(), tick_s=0.5, motor_full_turn_s=45), [])

    def test_bad_inputs(self):
        self.assertEqual(timeout_findings(TxConfig(), tick_s=0), ["tick_s must be > 0"])
        self.assertTrue(timeout_findings(TxConfig(), tick_s=0.5, radio_tot_s=0))


if __name__ == "__main__":
    unittest.main()
