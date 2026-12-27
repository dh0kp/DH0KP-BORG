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
        def tot(tx_s):
            return [x for x in timeout_findings(TxConfig(tx_timeout_s=tx_s), tick_s=0.5, radio_tot_s=15)
                    if "radio TOT" in x]
        self.assertTrue(tot(120))
        self.assertTrue(tot(15))           # equal: the guard acts a tick late, the radio ends first
        self.assertTrue(tot(14.5))         # 14.5 + 0.5 is not below 15
        self.assertEqual(tot(14), [])

    def test_f1_tick_period(self):
        self.assertTrue(any(x.startswith("F1") for x in timeout_findings(TxConfig(), tick_s=0.6)))

    def test_order_of_timeouts(self):
        def only(findings, text):
            self.assertTrue(findings, text)
            self.assertTrue(all(text in x for x in findings), findings)
        only(timeout_findings(TxConfig(link_timeout_s=200), tick_s=0.5), "link_timeout_s must be shorter")
        only(timeout_findings(TxConfig(tx_timeout_s=400), tick_s=0.5), "tx_timeout_s must be shorter than arm")
        only(timeout_findings(TxConfig(lockout_on_tx_timeout=False), tick_s=0.5), "lockout_on_tx_timeout")
        only(timeout_findings(motor=MotorConfig(motion_timeout_s=400), tick_s=0.5), "motion_timeout_s must be")
        only(timeout_findings(motor=MotorConfig(reverse_dead_time_s=0), tick_s=0.5), "reverse_dead_time_s")

    def test_motion_timeout_against_full_turn(self):
        self.assertTrue(timeout_findings(motor=MotorConfig(), tick_s=0.5, motor_full_turn_s=30))
        self.assertEqual(timeout_findings(motor=MotorConfig(), tick_s=0.5, motor_full_turn_s=45), [])

    def test_bad_inputs(self):
        self.assertEqual(timeout_findings(TxConfig(), tick_s=0), ["tick_s must be a number > 0"])
        self.assertEqual(timeout_findings(TxConfig(), tick_s=True), ["tick_s must be a number > 0"])
        self.assertEqual(timeout_findings(TxConfig(), tick_s=0.5, radio_tot_s=float("inf")),
                         ["radio_tot_s must be a number > 0"])
        self.assertEqual(timeout_findings(TxConfig(arm_timeout_s=float("inf")), tick_s=0.5),
                         ["arm_timeout_s must be finite"])
        huge = TxConfig(tx_timeout_s=10 ** 400, arm_timeout_s=10 ** 401)   # direct call, no profile
        self.assertEqual(timeout_findings(huge, tick_s=0.05, radio_tot_s=15),
                         ["arm_timeout_s, tx_timeout_s must be finite"])
        self.assertEqual(timeout_findings(TxConfig(), tick_s=0.5, radio_tot_s="15"),
                         ["radio_tot_s must be a number > 0"])
        self.assertEqual(timeout_findings(motor=MotorConfig(), tick_s=0.5, motor_full_turn_s=0),
                         ["motor_full_turn_s must be a number > 0"])


if __name__ == "__main__":
    unittest.main()
