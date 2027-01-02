# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""QSO engine tests (#19). Simulation only; all callsigns are synthetic (N0CALL, Q1TEST, ...)."""
import pathlib
import sys
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg import release_gates as rg  # noqa: E402
from borg.guard import LOCAL, TxConfig, TxState  # noqa: E402
from borg.logbook import Entry, Kind, Logbook  # noqa: E402
from borg.qso import (ENGINE_VERSION, EngineConfig, HeardCall, HeardConfirm,  # noqa: E402
                      HeardRepeatRequest, HeardReport, Mode, OperatorAbort, OperatorApprove,
                      OperatorStartCQ, QsoEngine, SimTxGuard, State, TxComplete, TxStage,
                      Unintelligible)

OWN = "N0CALL"
T0 = datetime(2026, 12, 27, 18, 30, tzinfo=timezone.utc)
GCFG = TxConfig(arm_timeout_s=3600, tx_timeout_s=60, link_timeout_s=3600)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def utc(self):
        return T0 + timedelta(seconds=self.t)

    def advance(self, s):
        self.t += s


class MockGuard:
    """Counts every call. Grants PTT unless told otherwise; `ptt` follows its own state."""
    simulated = False

    def __init__(self, grant=True):
        self.calls = []
        self.grant = grant
        self.keyed = False

    def request_ptt(self, source, now):
        self.calls.append(("request_ptt", source))
        self.keyed = self.grant
        return self.grant

    def release_ptt(self, now):
        self.calls.append(("release_ptt",))
        self.keyed = False

    def authorize(self, source, now):   # must never be called by the engine
        self.calls.append(("authorize", source))
        return False

    @property
    def ptt(self):
        return self.keyed

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)


def sim_guard(clock):
    g = SimTxGuard(GCFG, clock())
    g.set_hw_inhibit(False, clock())
    g.heartbeat(clock())
    g.authorize(LOCAL, clock())   # the local operator arms; the engine never does
    return g


def OPEN_GATE(mode, purpose):  # test double: gate released (never the shipped register)
    return rg.Decision(True, "test")


def engine(mode=Mode.ASSISTED, guard=None, clock=None, **kw):
    clock = clock or Clock()
    kw.setdefault("gate_check", OPEN_GATE)
    cfg = kw.pop("config", EngineConfig(response_timeout_s=30, approval_timeout_s=60,
                                        max_tx_s=30, max_repeats=2))
    return QsoEngine(OWN, mode, clock, clock.utc, guard=guard, config=cfg, **kw), clock


def send(eng, clock=None):
    """ASSISTED: operator approves the pending transmission, channel completes it."""
    tx = eng.pending
    eng.handle(OperatorApprove(tx.tx_id))
    if clock:
        clock.advance(2)
    eng.handle(TxComplete(tx.tx_id))
    return tx


def full_dialog(eng, clock, rst="59", locator="JO31"):
    eng.handle(OperatorStartCQ(rst_sent="57"))
    send(eng, clock)
    eng.handle(HeardCall("Q1TEST", 0.95, to_call=OWN))
    send(eng, clock)
    eng.handle(HeardReport("Q1TEST", 0.9, rst=rst, locator=locator))
    send(eng, clock)
    return eng.handle(HeardConfirm("Q1TEST", 0.9))


class ConstructionTests(unittest.TestCase):
    def test_version_and_idle(self):
        eng, _ = engine(guard=MockGuard())
        self.assertRegex(ENGINE_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertIs(eng.state, State.IDLE)

    def test_autonomous_refused_without_simulation(self):
        c = Clock()
        with self.assertRaises(ValueError):
            QsoEngine(OWN, Mode.AUTONOMOUS, c, c.utc, guard=sim_guard(c))
        with self.assertRaises(ValueError):   # simulation flag alone is not enough
            QsoEngine(OWN, Mode.AUTONOMOUS, c, c.utc, guard=MockGuard(), simulation=True)
        QsoEngine(OWN, Mode.AUTONOMOUS, c, c.utc, guard=sim_guard(c), simulation=True)

    def test_assisted_needs_guard(self):
        with self.assertRaises(ValueError):
            engine(Mode.ASSISTED, guard=None)

    def test_unknown_mode_refused(self):
        with self.assertRaises(ValueError):
            engine("turbo", guard=MockGuard())

    def test_shadow_holds_no_guard(self):
        eng, _ = engine(Mode.SHADOW, guard=MockGuard())
        self.assertIsNone(eng.guard)


class DialogTests(unittest.TestCase):
    def test_complete_qso_yields_candidate_with_received_fields_only(self):
        g = MockGuard()
        lb = Logbook()
        eng, clock = engine(guard=g, logbook=lb)
        self.assertIs(full_dialog(eng, clock), State.DONE)
        [e] = lb.entries()
        self.assertIs(e.kind, Kind.QSO_CANDIDATE)
        self.assertEqual(lb.entries(Kind.QSO), [])
        self.assertEqual((e.call, e.own_call, e.rst_rcvd, e.rst_sent), ("Q1TEST", OWN, "59", "57"))
        self.assertEqual(e.extra["GRIDSQUARE"], "JO31")
        self.assertEqual(e.extra["APP_BORG_QSO_ENGINE"], ENGINE_VERSION)
        self.assertIsNone(e.operator_confirmed_by)
        self.assertIsNone(e.mode)       # not configured, not invented
        self.assertIsNone(e.tx_mhz)
        self.assertEqual(g.count("request_ptt"), 3)
        self.assertEqual(g.count("release_ptt"), 3)
        self.assertEqual(g.count("authorize"), 0)
        self.assertFalse(g.ptt)
        # Confirmation stays with the operator.
        q = lb.confirm_qso(e.id, operator="op", own_call=OWN, at=clock.utc() + timedelta(minutes=1))
        self.assertIs(q.kind, Kind.QSO)

    def test_missing_fields_stay_none(self):
        eng, clock = engine(guard=MockGuard())
        self.assertIs(full_dialog(eng, clock, rst=None, locator=None), State.DONE)
        [e] = eng.candidates
        self.assertIs(e.kind, Kind.QSO_CANDIDATE)
        self.assertIsNone(e.rst_rcvd)
        self.assertNotIn("GRIDSQUARE", e.extra)
        self.assertIsNone(eng.record.locator)

    def test_no_rst_sent_unless_operator_gives_it(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        self.assertNotIn("UR", eng.pending.text)
        send(eng)
        eng.handle(HeardReport("Q1TEST", 0.9, rst="59"))
        send(eng)
        eng.handle(HeardConfirm("Q1TEST", 0.9))
        self.assertIsNone(eng.candidates[0].rst_sent)

    def test_without_logbook_kind_is_candidate(self):
        eng, clock = engine(guard=MockGuard())
        full_dialog(eng, clock)
        self.assertIs(eng.candidates[0].kind, Kind.QSO_CANDIDATE)
        self.assertNotEqual(eng.candidates[0].kind, Kind.QSO)

    def test_partner_repeat_request_resends(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        report = send(eng)
        eng.handle(HeardRepeatRequest("Q1TEST", 0.9))
        self.assertIs(eng.state, State.SEND_REPORT)
        self.assertEqual(eng.pending.text, report.text)
        self.assertNotEqual(eng.pending.tx_id, report.tx_id)


class QrmAndPartialTests(unittest.TestCase):
    def test_qrm_asks_again_and_adopts_nothing(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(Unintelligible())
        self.assertIs(eng.state, State.SEND_AGN)
        self.assertIsNone(eng.record.partner)
        send(eng)
        self.assertIs(eng.state, State.WAIT_CALL)
        eng.handle(HeardCall("Q1TEST", 0.95))
        self.assertEqual(eng.record.partner, "Q1TEST")

    def test_other_station_during_exchange_is_ignored(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        send(eng)
        eng.handle(HeardReport("Q2XYZ", 0.99, rst="59", locator="JO31"))
        self.assertIs(eng.state, State.WAIT_REPORT)
        self.assertIsNone(eng.record.rst_rcvd)
        self.assertIsNone(eng.record.locator)

    def test_call_for_other_station_ignored(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95, to_call="Q3ABC"))
        self.assertIs(eng.state, State.WAIT_CALL)
        self.assertIsNone(eng.record.partner)

    def test_partial_call_never_completed(self):
        for frag, partial in (("Q1T?", False), ("Q1T", True), ("Q1*EST", False), ("?", False)):
            with self.subTest(frag=frag):
                # Q1TEST is a known call: the engine must not use it to complete a fragment.
                eng, clock = engine(guard=MockGuard(), worked={"Q1TEST"})
                eng.worked.discard("Q1TEST")
                eng.handle(OperatorStartCQ())
                send(eng)
                eng.handle(HeardCall(frag, 0.99, partial=partial))
                self.assertIsNone(eng.record.partner)
                self.assertIs(eng.state, State.SEND_AGN)
                self.assertNotIn("Q1TEST", eng.pending.text)
                self.assertNotIn("Q1T", eng.pending.text)

    def test_partial_then_full_call(self):
        lb = Logbook()
        eng, clock = engine(guard=MockGuard(), logbook=lb)
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1T?", 0.99))
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        self.assertEqual(eng.record.partner, "Q1TEST")

    def test_partial_report_sender_not_attributed(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        send(eng)
        eng.handle(HeardReport("Q1T?", 0.99, rst="59"))
        self.assertIsNone(eng.record.rst_rcvd)
        self.assertIs(eng.state, State.SEND_AGN)

    def test_low_confidence_adopts_no_field(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.5))
        self.assertIsNone(eng.record.partner)
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        send(eng)
        eng.handle(HeardReport("Q1TEST", 0.79, rst="59", locator="JO31"))
        self.assertIsNone(eng.record.rst_rcvd)
        self.assertIsNone(eng.record.locator)
        self.assertIs(eng.state, State.SEND_AGN)

    def test_malformed_field_adopts_nothing(self):
        eng, clock = engine(guard=MockGuard())
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        send(eng)
        eng.handle(HeardReport("Q1TEST", 0.99, rst="99", locator="JO31"))   # RST 99 is invalid
        self.assertIsNone(eng.record.rst_rcvd)
        self.assertIsNone(eng.record.locator)
        eng.handle(OperatorAbort())
        eng2, _ = engine(guard=MockGuard())
        eng2.handle(OperatorStartCQ())
        send(eng2)
        eng2.handle(HeardCall("Q1TEST", 0.95))
        send(eng2)
        eng2.handle(HeardReport("Q1TEST", 0.99, rst="59", locator="ZZ99"))
        self.assertIsNone(eng2.record.rst_rcvd)

    def test_too_many_repeats_aborts(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        send(eng)
        for _ in range(2):
            eng.handle(Unintelligible())
            send(eng)
        eng.handle(Unintelligible())
        self.assertIs(eng.state, State.ABORTED)
        self.assertEqual(eng.candidates, [])
        self.assertFalse(g.ptt)


class DupeTests(unittest.TestCase):
    def test_dupe_from_session_list(self):
        eng, clock = engine(guard=MockGuard(), worked={"Q1TEST"})
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.99))
        self.assertIs(eng.state, State.WAIT_CALL)
        self.assertIsNone(eng.record.partner)
        self.assertTrue(any("dupe:Q1TEST" in m for _, m in eng.events))

    def test_dupe_from_logbook(self):
        lb = Logbook()
        lb.add(Entry(kind=Kind.QSO_CANDIDATE, call_raw="Q1TEST", start_utc=T0 - timedelta(days=1),
                     rx_mhz=145.5, tx_mhz=145.5))
        eng, clock = engine(guard=MockGuard(), logbook=lb,
                            config=EngineConfig(rx_mhz=145.5, tx_mhz=145.5))
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.99))
        self.assertIsNone(eng.record.partner)
        eng.handle(HeardCall("Q2ABC", 0.99))
        self.assertEqual(eng.record.partner, "Q2ABC")

    def test_second_qso_same_session_is_dupe(self):
        eng, clock = engine(guard=MockGuard())
        full_dialog(eng, clock)
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.99))
        self.assertIsNone(eng.record.partner)


class OperatorAndTimeoutTests(unittest.TestCase):
    def test_no_tx_without_approval(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        self.assertEqual(eng.pending.kind, "cq")
        self.assertEqual(g.count("request_ptt"), 0)
        eng.handle(TxComplete(eng.pending.tx_id))   # completion without keying is ignored
        self.assertIs(eng.state, State.SEND_CQ)
        self.assertEqual(g.count("request_ptt"), 0)

    def test_stale_approval_does_not_key(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        first = send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        n = g.count("request_ptt")
        eng.handle(OperatorApprove(first.tx_id))   # approval is per transmission
        eng.handle(OperatorApprove(eng.pending.tx_id + 99))
        self.assertEqual(g.count("request_ptt"), n)
        self.assertIs(eng._stage, TxStage.AWAITING_APPROVAL)

    def test_operator_interrupt_while_keyed(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertTrue(g.ptt)
        eng.handle(OperatorAbort())
        self.assertIs(eng.state, State.ABORTED)
        self.assertFalse(g.ptt)
        self.assertEqual(eng.aborted[-1].partner, "Q1TEST")
        self.assertEqual(eng.aborted[-1].reason, "operator")
        self.assertEqual(eng.candidates, [])

    def test_response_timeout_repeats_then_aborts(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        send(eng)
        for _ in range(2):
            clock.advance(31)
            self.assertIs(eng.tick(), State.SEND_AGN)
            send(eng)
        clock.advance(31)
        self.assertIs(eng.tick(), State.ABORTED)
        self.assertTrue(eng.aborted[-1].reason.startswith("too-many-repeats:timeout"))
        self.assertFalse(g.ptt)

    def test_approval_timeout(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        clock.advance(61)
        self.assertIs(eng.tick(), State.ABORTED)
        self.assertEqual(g.count("request_ptt"), 0)

    def test_tx_timeout_releases(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        clock.advance(31)
        self.assertIs(eng.tick(), State.ABORTED)
        self.assertFalse(g.ptt)
        self.assertEqual(g.count("release_ptt"), 1)

    def test_clock_backwards_fails_closed(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        clock.advance(10)
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        clock.t = 5
        self.assertIs(eng.tick(), State.ABORTED)
        self.assertFalse(g.ptt)


class ShadowTests(unittest.TestCase):
    def test_shadow_never_calls_guard(self):
        g = MockGuard()
        lb = Logbook()
        eng, clock = engine(Mode.SHADOW, guard=g, logbook=lb)
        eng.handle(OperatorStartCQ(rst_sent="59"))
        self.assertIs(eng.state, State.WAIT_CALL)   # advisory, operator transmits by hand
        eng.handle(Unintelligible())
        eng.handle(HeardCall("Q1TEST", 0.95))
        eng.handle(HeardRepeatRequest("Q1TEST", 0.9))
        eng.handle(HeardReport("Q1TEST", 0.9, rst="59"))
        for tx in list(eng.proposals):
            eng.handle(OperatorApprove(tx.tx_id))   # approvals change nothing in SHADOW
            eng.handle(TxComplete(tx.tx_id))
        eng.handle(HeardConfirm("Q1TEST", 0.9))
        clock.advance(100)
        eng.tick()
        eng.handle(OperatorAbort())
        self.assertEqual(g.calls, [])
        self.assertEqual(g.count("request_ptt"), 0)
        self.assertTrue(eng.proposals)
        [e] = lb.entries()
        self.assertIs(e.kind, Kind.QSO_CANDIDATE)


class GuardTests(unittest.TestCase):
    def test_assisted_with_real_guard(self):
        clock = Clock()
        g = sim_guard(clock)
        eng, _ = engine(guard=g, clock=clock)
        eng.handle(OperatorStartCQ())
        self.assertIs(g.state, TxState.ARMED)
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertTrue(g.ptt)
        eng.handle(TxComplete(eng.pending.tx_id))
        self.assertFalse(g.ptt)
        self.assertIs(eng.state, State.WAIT_CALL)

    def test_guard_denies_ptt_aborts_without_retry(self):
        g = MockGuard(grant=False)
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertIs(eng.state, State.ABORTED)
        eng.handle(OperatorApprove(1))
        eng.tick()
        self.assertEqual(g.count("request_ptt"), 1)

    def test_local_revoke_aborts_and_no_rerequest(self):
        clock = Clock()
        g = sim_guard(clock)
        eng, _ = engine(guard=g, clock=clock)
        eng.handle(OperatorStartCQ())
        tx = eng.pending
        eng.handle(OperatorApprove(tx.tx_id))
        self.assertTrue(g.ptt)
        g.revoke(clock())   # local emergency stop
        n = sum(1 for _, m in g.events if "keyed" in m)
        clock.advance(1)
        self.assertIs(eng.tick(), State.ABORTED)
        eng.handle(TxComplete(tx.tx_id))
        eng.handle(OperatorApprove(tx.tx_id))
        self.assertEqual(sum(1 for _, m in g.events if "keyed" in m), n)
        self.assertFalse(g.ptt)
        self.assertEqual(eng.aborted[-1].reason, "guard-dropped-ptt")

    def test_hw_inhibit_aborts(self):
        clock = Clock()
        g = sim_guard(clock)
        eng, _ = engine(guard=g, clock=clock)
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        g.set_hw_inhibit(True, clock())
        self.assertIs(eng.handle(TxComplete(eng.pending.tx_id if eng.pending else 1)), State.ABORTED)
        self.assertFalse(g.ptt)

    def test_hw_inhibit_mock_drop(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        g.keyed = False   # guard dropped PTT on its own
        eng.tick()
        self.assertIs(eng.state, State.ABORTED)
        self.assertEqual(g.count("request_ptt"), 1)

    def test_autonomous_simulated_dialog(self):
        clock = Clock()
        g = sim_guard(clock)
        eng = QsoEngine(OWN, Mode.AUTONOMOUS, clock, clock.utc, guard=g, simulation=True)
        eng.handle(OperatorStartCQ())
        self.assertTrue(g.ptt)   # keyed via request_ptt on the simulated guard
        eng.handle(TxComplete(eng.pending.tx_id))
        eng.handle(HeardCall("Q1TEST", 0.95))
        eng.handle(TxComplete(eng.pending.tx_id))
        eng.handle(HeardReport("Q1TEST", 0.95, rst="59"))
        eng.handle(TxComplete(eng.pending.tx_id))
        self.assertIs(eng.handle(HeardConfirm("Q1TEST", 0.95)), State.DONE)
        self.assertIs(eng.candidates[0].kind, Kind.QSO_CANDIDATE)
        self.assertEqual(eng.candidates[0].source, "qso-engine-sim")
        self.assertFalse(g.ptt)


class FailClosedTests(unittest.TestCase):
    def _keyed(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertTrue(g.ptt)
        return eng, g

    def test_unknown_event_types(self):
        @dataclass(frozen=True)
        class Strange:
            confidence: float = 1.0

        class SubCall(HeardCall):
            pass

        for ev in (Strange(), "CQ", None, 42, {"from_call": "Q1TEST"}, SubCall("Q1TEST", 1.0)):
            with self.subTest(ev=ev):
                eng, g = self._keyed()
                self.assertIs(eng.handle(ev), State.ABORTED)
                self.assertFalse(g.ptt)
                self.assertEqual(g.count("request_ptt"), 1)

    def test_malformed_known_events(self):
        for ev in (HeardCall("Q1TEST", 1.5), HeardCall("Q1TEST", float("nan")),
                   HeardCall("Q1TEST", True), HeardCall(123, 0.9), HeardCall("Q1TEST", "high"),
                   HeardCall("Q1TEST", 0.9, partial="no"), OperatorApprove("1"),
                   OperatorStartCQ(rst_sent="999")):
            with self.subTest(ev=ev):
                eng, g = self._keyed()
                eng.handle(ev)
                self.assertIs(eng.state, State.ABORTED)
                self.assertFalse(g.ptt)


class RestartTests(unittest.TestCase):
    def test_restart_open_qso_is_aborted_and_idle(self):
        g = MockGuard()
        eng, clock = engine(guard=g)
        eng.handle(OperatorStartCQ())
        send(eng)
        eng.handle(HeardCall("Q1TEST", 0.95))
        eng.handle(OperatorApprove(eng.pending.tx_id))   # keyed when the process dies
        snap = eng.snapshot()
        g2 = MockGuard()
        c2 = Clock()
        new = QsoEngine.restore(snap, own_call=OWN, mode=Mode.ASSISTED, clock=c2, utc=c2.utc, guard=g2)
        self.assertIs(new.state, State.IDLE)
        self.assertIsNone(new.pending)
        self.assertEqual(g2.calls, [])
        self.assertEqual(new.aborted[-1].partner, "Q1TEST")
        self.assertEqual(new.aborted[-1].reason, "restart")
        new.tick()
        new.handle(OperatorApprove(2))
        self.assertEqual(g2.count("request_ptt"), 0)

    def test_assisted_keys_with_shipped_register_only_after_approval(self):
        # operator released assisted-attended/hf-tx on 2027-01-02 (#17); the single GO stays (#30)
        g = MockGuard()
        eng, clock = engine(guard=g, gate_check=None)   # default: contracts/release-gates.v1.json
        eng.handle(OperatorStartCQ())
        self.assertEqual(g.count("request_ptt"), 0)     # a proposal alone never keys
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertEqual(g.count("request_ptt"), 1)

    def test_assisted_never_keys_with_a_closed_register(self):
        reg = rg.load()
        closed = dict(reg, gates=[dict(x, status="closed") if x["mode"] == "assisted-attended" else x
                                  for x in reg["gates"]])
        g = MockGuard()
        eng, clock = engine(guard=g, gate_check=lambda m, p: rg.check(m, p, closed))
        eng.handle(OperatorStartCQ())
        eng.handle(OperatorApprove(eng.pending.tx_id))
        self.assertEqual(g.count("request_ptt"), 0)
        self.assertEqual(eng.aborted[-1].reason, "release-gate-closed")

    def test_broken_gate_check_fails_closed(self):
        def boom(*a):
            raise RuntimeError("register unreadable")
        for check in (boom, lambda *a: None, lambda *a: rg.Decision("yes", "x"),
                      lambda *a: rg.Decision(False, "closed")):
            with self.subTest(check=check):
                g = MockGuard()
                eng, clock = engine(guard=g, gate_check=check)
                eng.handle(OperatorStartCQ())
                eng.handle(OperatorApprove(eng.pending.tx_id))
                self.assertEqual(g.count("request_ptt"), 0)

    def test_restart_with_garbage_snapshot(self):
        c = Clock()
        for snap in (None, {}, {"format": 99, "state": "send_cq"}, {"format": 1, "state": "x"}):
            with self.subTest(snap=snap):
                g = MockGuard()
                new = QsoEngine.restore(snap, own_call=OWN, mode=Mode.ASSISTED, clock=c,
                                        utc=c.utc, guard=g)
                self.assertIs(new.state, State.IDLE)
                self.assertEqual(g.calls, [])

    def test_restart_after_done(self):
        eng, clock = engine(guard=MockGuard())
        full_dialog(eng, clock)
        c = Clock()
        new = QsoEngine.restore(eng.snapshot(), own_call=OWN, mode=Mode.SHADOW, clock=c, utc=c.utc)
        self.assertIs(new.state, State.IDLE)
        self.assertEqual(new.aborted, [])

    def test_deterministic(self):
        def run():
            eng, clock = engine(guard=MockGuard())
            full_dialog(eng, clock)
            return eng.events, [t.text for t in eng.proposals]
        self.assertEqual(run(), run())


if __name__ == "__main__":
    unittest.main()
