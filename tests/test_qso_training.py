# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""QSO engine with a training session (#51, docs/IDENTITY.md I11). Simulation only, synthetic data."""
import pathlib
import sys
import unittest
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from borg.identity import session as S  # noqa: E402
from borg.logbook import Logbook  # noqa: E402
from borg.qso import (HeardCall, HeardConfirm, HeardReport, Mode, OperatorApprove,  # noqa: E402
                      OperatorStartCQ, QsoEngine, State, TxComplete)
from test_identity import station, start  # noqa: E402
from test_qso_engine import OPEN_GATE, T0, Clock, MockGuard, engine  # noqa: E402

DAY = T0.date()


def trained(emission="voice", clock=None, **kw):
    clock = clock or Clock()
    s = start(station(), now=clock(), day=DAY, scope=S.Scope("test-hf" if emission != "voice" else "test-vhf",
                                                             emission))
    g = kw.pop("guard", MockGuard())
    eng = QsoEngine("Q0TEST", Mode.ASSISTED, clock, kw.pop("utc", clock.utc), guard=g,
                    gate_check=OPEN_GATE, session=s, emission=emission, **kw)
    return eng, s, g, clock


def approve(eng, clock, s):
    tx = eng.pending
    s.heartbeat(s.instructor_id, clock())           # the instructor is present
    eng.handle(OperatorApprove(tx.tx_id))
    clock.t += 2
    eng.handle(TxComplete(tx.tx_id))
    return tx


class TrainingIdentity(unittest.TestCase):
    def test_sends_under_the_session_identity(self):
        for emission, ident in (("voice", "Q0TEST/Trainee"), ("cw", "Q0TEST/T"), ("digital", "Q0TEST/T")):
            with self.subTest(emission):
                eng, s, g, clock = trained(emission)
                self.assertEqual(eng.ident, ident)
                eng.handle(OperatorStartCQ())
                self.assertEqual(eng.pending.text, f"CQ CQ DE {ident} K")
                eng.handle(OperatorApprove(eng.pending.tx_id))
                self.assertTrue(g.ptt)

    def test_full_dialog_records_provenance(self):
        lb = Logbook()
        eng, s, g, clock = trained(logbook=lb)
        eng.handle(OperatorStartCQ())
        approve(eng, clock, s)
        eng.handle(HeardCall("Q1TEST", 0.95, to_call="Q0TEST/TRAINEE"))   # partner calls the trainee
        self.assertEqual(eng.pending.text, "Q1TEST DE Q0TEST/Trainee PSE RPT K")
        approve(eng, clock, s)
        eng.handle(HeardReport("Q1TEST", 0.9, rst="59"))
        approve(eng, clock, s)
        eng.handle(HeardConfirm("Q1TEST", 0.9))
        c = eng.candidates[-1]
        self.assertEqual(c.extra["APP_BORG_IDENT"], "Q0TEST/Trainee")
        self.assertEqual(c.extra["APP_BORG_SESSION"], s.session_id)
        self.assertEqual(c.extra["APP_BORG_INSTRUCTOR"], s.instructor_id)
        self.assertEqual(c.extra["APP_BORG_TRAINEE"], s.trainee_id)

    def test_stopped_session_aborts_without_ptt(self):
        eng, s, g, clock = trained()
        eng.handle(OperatorStartCQ())
        s.stop(s.trainee_id, clock())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertEqual(g.count("request_ptt"), 0)
        self.assertFalse(g.ptt)
        self.assertIs(eng.state, State.ABORTED)
        self.assertTrue(any(m.startswith("identity-refused:") for _, m in eng.events))

    def test_expired_session_aborts_without_ptt(self):
        eng, s, g, clock = trained()
        eng.handle(OperatorStartCQ())
        clock.t += 700                                   # past the session's maximum duration
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertEqual(g.count("request_ptt"), 0)

    def test_broken_check_or_naive_clock_never_keys(self):
        eng, s, g, clock = trained()
        eng.handle(OperatorStartCQ())
        s.check_identity = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertEqual(g.count("request_ptt"), 0)
        eng2, s2, g2, clock2 = trained()
        eng2.handle(OperatorStartCQ())
        s2.check_identity = lambda *a: (True, "ok")       # only True passes, and the clock must be aware
        eng2.utc = lambda: datetime(2026, 12, 27, 18, 30)
        eng2.handle(OperatorApprove(eng2.pending.tx_id))
        self.assertEqual(g2.count("request_ptt"), 0)
        eng3, s3, g3, _ = trained()
        eng3.handle(OperatorStartCQ())
        s3.check_identity = lambda *a: (1, "truthy is not True")
        eng3.handle(OperatorApprove(eng3.pending.tx_id))
        self.assertEqual(g3.count("request_ptt"), 0)

    def test_construction_refusals(self):
        c = Clock()
        s = start(station(), now=0.0, day=DAY)          # voice session on Q0TEST
        with self.assertRaises(ValueError):             # other callsign
            QsoEngine("N0CALL", Mode.ASSISTED, c, c.utc, guard=MockGuard(), session=s, emission="voice")
        with self.assertRaises(ValueError):             # no emission
            QsoEngine("Q0TEST", Mode.ASSISTED, c, c.utc, guard=MockGuard(), session=s)
        with self.assertRaises(S.SessionRefused):       # emission outside the scope
            QsoEngine("Q0TEST", Mode.ASSISTED, c, c.utc, guard=MockGuard(), session=s, emission="cw")
        with self.assertRaises(ValueError):             # naive clock
            QsoEngine("Q0TEST", Mode.ASSISTED, c, lambda: datetime(2026, 12, 27), guard=MockGuard(),
                      session=s, emission="voice")
        with self.assertRaises(ValueError):             # not a session
            QsoEngine("Q0TEST", Mode.ASSISTED, c, c.utc, guard=MockGuard(), session=object(), emission="voice")

    def test_without_session_nothing_changes(self):
        eng, _ = engine(guard=MockGuard())
        self.assertEqual(eng.ident, eng.own_call)
        self.assertIsNone(eng.session)

    def test_closed_gate_still_wins(self):
        eng, s, g, clock = trained()
        eng._gate_check = lambda *a: None
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertEqual(g.count("request_ptt"), 0)


if __name__ == "__main__":
    unittest.main()
