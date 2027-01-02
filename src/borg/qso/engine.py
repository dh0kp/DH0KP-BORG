# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic QSO state machine with operator modes (issue #19). Simulation only.

The engine is the authority for the dialog, never for transmission:
  * Inputs are structured, already interpreted events with a confidence.
    An interpreter (e.g. ASR/LLM) may produce them, but it is never the
    authority for callsigns, log values or PTT.
  * Fields are adopted only from events at or above `min_confidence` and only
    if well-formed. Partial callsigns ("Q1T?") are never completed. Fields
    that were not received stay None.
  * SHADOW is RX-only: the engine drops any guard reference and only makes
    advisory proposals. ASSISTED keys only after an explicit operator approval
    of exactly one pending transmission, and then only via `request_ptt` on
    the local guard. AUTONOMOUS is refused unless both the engine and the guard
    are explicitly simulated.
  * The local guard alone decides about TX. The engine never authorizes and
    never assumes it transmitted: it reads only `guard.ptt`. If PTT drops
    unexpectedly (revoke, HW inhibit, time-out) the QSO is aborted and PTT is
    not requested again.
  * Any unknown or malformed input fails closed: PTT released, QSO aborted.
  * A finished QSO yields a `qso_candidate` entry, never a `qso`; only the
    operator confirms (Logbook.confirm_qso).
  * With a training session (#51, docs/IDENTITY.md I11) the engine identifies
    with the session's transmission identity (e.g. 'Q0TEST/Trainee') and calls
    `session.check_identity()` before every `request_ptt`. A refusal (locked or
    expired session, emission outside the scope, lost precondition, no usable
    UTC date) aborts the QSO without requesting PTT. The check never permits
    TX: the release gate and the local guard still decide.
No I/O, no threads. Time comes from injected clocks.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Callable

from .. import release_gates
from ..guard import TxGuard
from ..identity.envelope import utc_day
from ..logbook import Entry, Kind, band_for_mhz, normalize_call

ENGINE_VERSION = "0.1.0"
SNAPSHOT_FORMAT = 1
TX_SOURCE = "qso-engine"   # label passed to request_ptt; never "local"

_RST = re.compile(r"[1-5][1-9][1-9]?")
_LOCATOR = re.compile(r"[A-R]{2}[0-9]{2}([A-X]{2})?")
_PARTIAL_MARKS = re.compile(r"[?*._]")


class Mode(str, Enum):
    SHADOW = "shadow"           # RX-only, advisory proposals
    ASSISTED = "assisted"       # TX only after operator approval per transmission
    AUTONOMOUS = "autonomous"   # simulation only


class State(str, Enum):
    IDLE = "idle"
    SEND_CQ = "send_cq"
    WAIT_CALL = "wait_call"
    SEND_REPORT = "send_report"
    WAIT_REPORT = "wait_report"
    SEND_CONFIRM = "send_confirm"
    WAIT_CONFIRM = "wait_confirm"
    SEND_AGN = "send_agn"       # ask the partner to repeat
    DONE = "done"
    ABORTED = "aborted"


class TxStage(str, Enum):
    ADVISORY = "advisory"       # SHADOW: a suggestion for the operator, never keyed
    AWAITING_APPROVAL = "awaiting_approval"
    KEYED = "keyed"


SEND_STATES = (State.SEND_CQ, State.SEND_REPORT, State.SEND_CONFIRM, State.SEND_AGN)
WAIT_STATES = (State.WAIT_CALL, State.WAIT_REPORT, State.WAIT_CONFIRM)
OPEN_STATES = SEND_STATES + WAIT_STATES


# -- events: structured, already interpreted ---------------------------------
@dataclass(frozen=True)
class HeardCall:
    """A station calls (us): 'Q1TEST' or 'N0CALL DE Q1TEST'."""
    from_call: str | None
    confidence: float
    to_call: str | None = None
    partial: bool = False


@dataclass(frozen=True)
class HeardReport:
    from_call: str | None
    confidence: float
    rst: str | None = None
    locator: str | None = None
    partial: bool = False


@dataclass(frozen=True)
class HeardConfirm:
    """Partner acknowledges ('QSL 73')."""
    from_call: str | None
    confidence: float


@dataclass(frozen=True)
class HeardRepeatRequest:
    """Partner asks us to repeat ('AGN?')."""
    from_call: str | None
    confidence: float


@dataclass(frozen=True)
class Unintelligible:
    """QRM/noise/speech that the interpreter could not map to anything."""
    confidence: float = 0.0


@dataclass(frozen=True)
class OperatorStartCQ:
    rst_sent: str | None = None  # report to give, set by the operator; never invented


@dataclass(frozen=True)
class OperatorApprove:
    tx_id: int


@dataclass(frozen=True)
class OperatorAbort:
    reason: str = "operator"


@dataclass(frozen=True)
class TxComplete:
    """The (simulated) channel says the message has been spoken."""
    tx_id: int


HEARD = (HeardCall, HeardReport, HeardConfirm, HeardRepeatRequest, Unintelligible)


@dataclass(frozen=True)
class EngineConfig:
    min_confidence: float = 0.8
    response_timeout_s: float = 30.0
    approval_timeout_s: float = 60.0
    max_tx_s: float = 30.0
    max_repeats: int = 2
    mode_name: str | None = None   # station configuration, e.g. "FM"; never heard
    rx_mhz: float | None = None
    tx_mhz: float | None = None

    def __post_init__(self):
        if not 0.0 < self.min_confidence <= 1.0:
            raise ValueError("min_confidence must be within (0, 1]")
        for name in ("response_timeout_s", "approval_timeout_s", "max_tx_s"):
            v = getattr(self, name)
            if not (isinstance(v, (int, float)) and math.isfinite(v) and v > 0):
                raise ValueError(f"{name} must be > 0")
        if not isinstance(self.max_repeats, int) or self.max_repeats < 0:
            raise ValueError("max_repeats must be an int >= 0")


@dataclass(frozen=True)
class Transmission:
    tx_id: int
    kind: str
    text: str


@dataclass
class QsoRecord:
    partner: str | None = None
    partner_raw: str | None = None
    rst_sent: str | None = None
    rst_rcvd: str | None = None
    locator: str | None = None
    start_utc: datetime | None = None
    end_utc: datetime | None = None
    confidences: list = field(default_factory=list)
    reason: str | None = None


class SimTxGuard(TxGuard):
    """A TxGuard marked as simulated. Required (with simulation=True) for AUTONOMOUS."""
    simulated = True


class QsoEngine:
    def __init__(self, own_call: str, mode: Mode, clock: Callable[[], float],
                 utc: Callable[[], datetime], guard=None, logbook=None,
                 config: EngineConfig | None = None, simulation: bool = False,
                 worked: set | None = None, gate_check: Callable | None = None,
                 session=None, emission: str | None = None):
        self.mode = Mode(mode)
        self.own_call = normalize_call(own_call)
        self.config = config or EngineConfig()
        self.clock = clock
        self.utc = utc
        self.logbook = logbook
        self.simulation = simulation is True
        if self.mode is Mode.SHADOW:
            guard = None   # structural: SHADOW holds no guard, so it cannot key
        elif guard is None or not all(hasattr(guard, a) for a in ("request_ptt", "release_ptt", "ptt")):
            raise ValueError(f"{self.mode.value} needs a local guard with request_ptt/release_ptt/ptt")
        if self.mode is Mode.AUTONOMOUS and not (
                self.simulation and getattr(guard, "simulated", False) is True):
            raise ValueError("AUTONOMOUS is only allowed against an explicitly simulated channel and guard")
        self._guard = guard
        # Training session (#51): the engine sends under the session's identity and
        # checks it before each keying. Without a session nothing changes.
        self.session = session
        self.emission = emission
        self.ident = self.own_call
        if session is not None:
            if not all(hasattr(session, a) for a in ("check_identity", "transmission_identity", "callsign")):
                raise ValueError("session needs check_identity/transmission_identity/callsign")
            if normalize_call(session.callsign) != self.own_call:
                raise ValueError("own_call must be the session's callsign")
            if not isinstance(emission, str):
                raise ValueError("a training session needs the emission (voice, cw or digital)")
            day = utc_day(utc())
            if day is None:
                raise ValueError("a training session needs a timezone-aware UTC clock")
            self.ident = session.transmission_identity(emission, clock(), day)  # refuses if not usable
        self._own_calls = {self.own_call, normalize_call(self.ident)}
        # Regulatory precondition (#17) for ASSISTED keying; default: the shipped
        # register (assisted-attended/hf-tx released by the operator on 2027-01-02).
        self._gate_check = gate_check or release_gates.check
        self.worked = {normalize_call(c) for c in (worked or ())}
        self.events: list = []
        self.proposals: list[Transmission] = []
        self.candidates: list[Entry] = []
        self.aborted: list[QsoRecord] = []
        self._next_tx_id = 1
        self._last_now = None
        self._enter_idle()

    # -- public ----------------------------------------------------------------
    @property
    def guard(self):
        return self._guard

    @property
    def pending(self) -> Transmission | None:
        return self._tx

    def handle(self, event) -> State:
        now = self._now()
        if now is None:
            return self.state
        self._check_guard(now)
        handler = self._HANDLERS.get(type(event))   # exact type: subclasses are unknown
        if handler is None or not self._well_formed(event):
            self._abort(now, "unknown-input")
            return self.state
        handler(self, event, now)
        return self.state

    def tick(self) -> State:
        now = self._now()
        if now is None:
            return self.state
        self._check_guard(now)
        if self.state in SEND_STATES and self._stage is TxStage.AWAITING_APPROVAL:
            if now - self._since >= self.config.approval_timeout_s:
                self._abort(now, "approval-timeout")
        elif self.state in SEND_STATES and self._stage is TxStage.KEYED:
            if now - self._since >= self.config.max_tx_s:
                self._abort(now, "tx-timeout")
        elif self.state in WAIT_STATES and now - self._since >= self.config.response_timeout_s:
            self._log(now, f"timeout:{self.state.value}")
            self._repeat_last(now, "timeout")
        return self.state

    def snapshot(self) -> dict:
        r = self.record
        return {"format": SNAPSHOT_FORMAT, "engine_version": ENGINE_VERSION,
                "state": self.state.value,
                "record": None if r is None else {
                    "partner": r.partner, "rst_sent": r.rst_sent, "rst_rcvd": r.rst_rcvd,
                    "locator": r.locator,
                    "start_utc": r.start_utc.isoformat() if r.start_utc else None}}

    @classmethod
    def restore(cls, snapshot, **kwargs) -> "QsoEngine":
        """Restart: always IDLE, never keyed. An open QSO is recorded as aborted."""
        eng = cls(**kwargs)
        now = eng.clock()
        try:
            ok = (isinstance(snapshot, dict) and snapshot.get("format") == SNAPSHOT_FORMAT)
            state = State(snapshot["state"]) if ok else None
        except (KeyError, ValueError, TypeError):
            ok, state = False, None
        if not ok:
            eng._log(now, "restart:unreadable-snapshot")
            return eng
        if state in OPEN_STATES:
            rec = snapshot.get("record") or {}
            r = QsoRecord(partner=rec.get("partner"), rst_sent=rec.get("rst_sent"),
                          rst_rcvd=rec.get("rst_rcvd"), locator=rec.get("locator"),
                          start_utc=(datetime.fromisoformat(rec["start_utc"])
                                     if rec.get("start_utc") else None),
                          reason="restart")
            eng.aborted.append(r)
            eng._log(now, f"restart:aborted-open-qso:{state.value}")
        else:
            eng._log(now, f"restart:{state.value}")
        return eng

    # -- internals -------------------------------------------------------------
    def _log(self, now, msg: str) -> None:
        self.events.append((now, msg))

    def _now(self):
        now = self.clock()
        if not isinstance(now, (int, float)) or not math.isfinite(now) or (
                self._last_now is not None and now < self._last_now):
            self._abort(self._last_now, "clock-fault")
            return None
        self._last_now = now
        return now

    def _enter_idle(self) -> None:
        self.state = State.IDLE
        self.record: QsoRecord | None = None
        self._tx: Transmission | None = None
        self._stage: TxStage | None = None
        self._resume: State | None = None
        self._since = None
        self.repeats = 0

    def _well_formed(self, ev) -> bool:
        if type(ev) in HEARD:
            c = ev.confidence
            if not isinstance(c, (int, float)) or isinstance(c, bool) or not math.isfinite(c) \
                    or not 0.0 <= c <= 1.0:
                return False
        for name in ("from_call", "to_call", "rst", "locator", "rst_sent"):
            v = getattr(ev, name, None)
            if v is not None and not isinstance(v, str):
                return False
        for name in ("partial",):
            if hasattr(ev, name) and not isinstance(getattr(ev, name), bool):
                return False
        if type(ev) is OperatorStartCQ and ev.rst_sent is not None and not _RST.fullmatch(ev.rst_sent):
            return False
        if hasattr(ev, "tx_id") and (not isinstance(ev.tx_id, int) or isinstance(ev.tx_id, bool)):
            return False
        return True

    def _trusted(self, ev) -> bool:
        return ev.confidence >= self.config.min_confidence

    @staticmethod
    def _full_call(raw, partial: bool):
        """A complete callsign or None. Fragments are never completed or guessed."""
        if raw is None or partial or _PARTIAL_MARKS.search(raw):
            return None
        try:
            return normalize_call(raw)
        except ValueError:
            return None

    def _check_guard(self, now) -> None:
        """Only guard.ptt counts. A drop while keyed aborts; PTT is not requested again."""
        if self.state in SEND_STATES and self._stage is TxStage.KEYED and not self._guard.ptt:
            self._abort(now, "guard-dropped-ptt")

    def _release(self, now) -> None:
        if self._guard is not None and self._stage is TxStage.KEYED:
            self._guard.release_ptt(now)

    def _abort(self, now, reason: str) -> None:
        self._release(now)
        if self.record is not None and self.state in OPEN_STATES:
            self.record.reason = reason
            self.aborted.append(self.record)
        self._log(now, f"abort:{reason}:{self.state.value}")
        self._enter_idle()
        self.state = State.ABORTED

    def _wait(self, now, state: State) -> None:
        self.state, self._tx, self._stage, self._since = state, None, None, now

    def _propose(self, now, state: State, kind: str, text: str, resume: State | None = None) -> None:
        tx = Transmission(self._next_tx_id, kind, text)
        self._next_tx_id += 1
        self.proposals.append(tx)
        self._resume = resume
        self.state, self._tx, self._since = state, tx, now
        self._log(now, f"propose:{tx.tx_id}:{kind}")
        if self.mode is Mode.SHADOW:
            self._stage = TxStage.ADVISORY   # the operator transmits (or not) by hand
            self._after_tx(now)
        elif self.mode is Mode.AUTONOMOUS:
            self._stage = TxStage.AWAITING_APPROVAL
            self._key(now)
        else:
            self._stage = TxStage.AWAITING_APPROVAL

    def _key(self, now) -> None:
        # Not reachable in SHADOW: _stage is ADVISORY there and _guard is None.
        if self.mode is Mode.ASSISTED and not self._gate_open():
            self._log(now, f"release-gate-closed:{self._tx.tx_id}")
            self._abort(now, "release-gate-closed")
            return
        if self.session is not None and not self._identity_ok(now):
            return
        granted = self._guard.request_ptt(TX_SOURCE, now)
        if not granted or not self._guard.ptt:
            self._log(now, f"ptt-denied:{self._tx.tx_id}")
            self._abort(now, "ptt-denied")
            return
        self._stage, self._since = TxStage.KEYED, now
        self._log(now, f"keyed:{self._tx.tx_id}")

    def _identity_ok(self, now) -> bool:
        """Fail closed: any error, a naive clock or a refusal aborts without PTT."""
        try:
            day = utc_day(self.utc())
            ok, why = (False, "no UTC date") if day is None else \
                self.session.check_identity(self.ident, self.emission, now, day)
        except Exception as e:  # noqa: BLE001 - a broken identity check must never key
            ok, why = False, type(e).__name__
        if ok is True:
            return True
        self._log(now, f"identity-refused:{self._tx.tx_id}:{why}")
        self._abort(now, "identity-refused")
        return False

    def _gate_open(self) -> bool:
        """Fail closed: any error or non-Decision answer counts as closed.
        AUTONOMOUS needs no gate here: it only runs against a simulated guard."""
        try:
            d = self._gate_check("assisted-attended", "hf-tx")
        except Exception:  # noqa: BLE001 - a broken gate check must never key
            return False
        return getattr(d, "open", False) is True

    def _after_tx(self, now) -> None:
        nxt = {State.SEND_CQ: State.WAIT_CALL, State.SEND_REPORT: State.WAIT_REPORT,
               State.SEND_CONFIRM: State.WAIT_CONFIRM}.get(self.state, self._resume)
        self._release(now)
        self._wait(now, nxt)

    def _repeat_last(self, now, why: str) -> None:
        self.repeats += 1
        if self.repeats > self.config.max_repeats:
            self._abort(now, f"too-many-repeats:{why}")
            return
        waiting = self.state
        if waiting is State.WAIT_CALL and why == "timeout":
            self._propose(now, State.SEND_CQ, "cq", self._cq_text())
        elif why == "partner-asked":
            last = next(t for t in reversed(self.proposals) if t.kind != "agn")
            send = {State.WAIT_REPORT: State.SEND_REPORT,
                    State.WAIT_CONFIRM: State.SEND_CONFIRM}[waiting]
            self._propose(now, send, last.kind, last.text)
        else:
            self._propose(now, State.SEND_AGN, "agn", self._agn_text(), resume=waiting)

    def _cq_text(self) -> str:
        return f"CQ CQ DE {self.ident} K"

    def _agn_text(self) -> str:
        p = self.record.partner if self.record and self.record.partner else "QRZ"
        return f"{p} DE {self.ident} AGN?"

    def _is_dupe(self, call: str) -> bool:
        if call in self.worked:
            return True
        if self.logbook is None:
            return False
        band = band_for_mhz(self.config.tx_mhz or self.config.rx_mhz)
        for e in self.logbook.entries():
            if e.kind in (Kind.QSO, Kind.QSO_CANDIDATE) and e.call == call and (
                    band is None or e.band is None or e.band == band):
                return True
        return False

    # -- handlers --------------------------------------------------------------
    def _on_start(self, ev: OperatorStartCQ, now) -> None:
        if self.state not in (State.IDLE, State.DONE, State.ABORTED):
            self._log(now, "ignored:start-while-open")
            return
        self._enter_idle()
        self.record = QsoRecord(rst_sent=ev.rst_sent)
        self._propose(now, State.SEND_CQ, "cq", self._cq_text())

    def _on_approve(self, ev: OperatorApprove, now) -> None:
        if (self.mode is not Mode.ASSISTED or self.state not in SEND_STATES
                or self._stage is not TxStage.AWAITING_APPROVAL or self._tx.tx_id != ev.tx_id):
            self._log(now, f"ignored:approve:{ev.tx_id}")   # stale or foreign approval
            return
        self._key(now)

    def _on_tx_complete(self, ev: TxComplete, now) -> None:
        if self.state not in SEND_STATES or self._stage is not TxStage.KEYED or self._tx.tx_id != ev.tx_id:
            self._log(now, f"ignored:tx-complete:{ev.tx_id}")
            return
        self._after_tx(now)

    def _on_abort(self, ev: OperatorAbort, now) -> None:
        self._abort(now, ev.reason if ev.reason else "operator")

    def _on_heard(self, ev, now) -> None:
        if self.state not in WAIT_STATES:
            self._log(now, f"ignored:{type(ev).__name__}:{self.state.value}")
            return
        if isinstance(ev, Unintelligible) or not self._trusted(ev):
            self._log(now, f"qrm:{type(ev).__name__}")
            self._repeat_last(now, "unintelligible")
            return
        if isinstance(ev, HeardCall):
            return self._on_call(ev, now)
        if self.state is State.WAIT_CALL:
            self._log(now, f"ignored:{type(ev).__name__}:{self.state.value}")
            return
        partner = self._full_call(ev.from_call, False)
        if partner is None or partner != self.record.partner:
            # Another station or an incomplete call: never attribute it to the partner.
            self._log(now, f"not-partner:{type(ev).__name__}")
            if self.record.partner is not None and partner is None:
                self._repeat_last(now, "unclear-sender")
            return
        if isinstance(ev, HeardRepeatRequest):
            self._repeat_last(now, "partner-asked")
        elif isinstance(ev, HeardReport) and self.state is State.WAIT_REPORT:
            self._on_report(ev, now)
        elif isinstance(ev, HeardConfirm) and self.state is State.WAIT_CONFIRM:
            self._finish(ev, now)
        else:
            self._log(now, f"ignored:{type(ev).__name__}:{self.state.value}")

    def _on_call(self, ev: HeardCall, now) -> None:
        if self.state is not State.WAIT_CALL:
            self._log(now, "ignored:HeardCall")
            return
        if ev.to_call is not None and self._full_call(ev.to_call, False) not in self._own_calls:
            self._log(now, "not-for-us")
            return
        call = self._full_call(ev.from_call, ev.partial)
        if call is None:
            self._log(now, "partial-call")
            self._repeat_last(now, "partial-call")   # ask again, never complete
            return
        if call in self._own_calls:
            self._log(now, "own-call-heard")
            return
        if self._is_dupe(call):
            self._log(now, f"dupe:{call}")
            return
        r = self.record
        r.partner, r.partner_raw, r.start_utc = call, ev.from_call, self.utc()
        r.confidences.append(ev.confidence)
        self.repeats = 0
        text = f"{call} DE {self.ident} " + (f"UR {r.rst_sent} " if r.rst_sent else "") + "PSE RPT K"
        self._propose(now, State.SEND_REPORT, "report", text)

    def _on_report(self, ev: HeardReport, now) -> None:
        r = self.record
        rst = ev.rst if ev.rst is not None and not ev.partial and _RST.fullmatch(ev.rst) else None
        loc = None
        if ev.locator is not None and not ev.partial:
            cand = ev.locator.strip().upper()
            loc = cand if _LOCATOR.fullmatch(cand) else None
        if (ev.rst is not None and rst is None) or (ev.locator is not None and loc is None):
            self._log(now, "malformed-field")
            self._repeat_last(now, "malformed-field")   # adopt nothing from this event
            return
        r.rst_rcvd, r.locator = rst, loc
        r.confidences.append(ev.confidence)
        self.repeats = 0
        self._propose(now, State.SEND_CONFIRM, "confirm", f"{r.partner} DE {self.ident} QSL 73")

    def _finish(self, ev: HeardConfirm, now) -> None:
        r = self.record
        r.confidences.append(ev.confidence)
        r.end_utc = self.utc()
        c = self.config
        extra = {"APP_BORG_QSO_ENGINE": ENGINE_VERSION, "APP_BORG_QSO_MODE": self.mode.value}
        if self.session is not None:   # provenance (#51): who trained under which identity
            extra.update({"APP_BORG_SESSION": str(getattr(self.session, "session_id", "")),
                          "APP_BORG_IDENT": self.ident,
                          "APP_BORG_INSTRUCTOR": str(getattr(self.session, "instructor_id", "")),
                          "APP_BORG_TRAINEE": str(getattr(self.session, "trainee_id", ""))})
        if r.locator is not None:
            extra["GRIDSQUARE"] = r.locator
        entry = Entry(kind=Kind.QSO_CANDIDATE, start_utc=r.start_utc, end_utc=r.end_utc,
                      call_raw=r.partner_raw, own_call=self.own_call, rst_sent=r.rst_sent,
                      rst_rcvd=r.rst_rcvd, mode=c.mode_name, rx_mhz=c.rx_mhz, tx_mhz=c.tx_mhz,
                      source="qso-engine-sim" if self.simulation else "qso-engine",
                      confidence=min(r.confidences), extra=extra).validated()
        if self.logbook is not None:
            eid = self.logbook.add(entry, by="qso-engine", reason=f"qso engine {ENGINE_VERSION}")
            entry = self.logbook.get(eid)
        self.candidates.append(entry)
        self.worked.add(r.partner)
        self._log(now, f"done:{r.partner}")
        self.state = State.DONE
        self._tx, self._stage = None, None

    _HANDLERS = {
        OperatorStartCQ: _on_start, OperatorApprove: _on_approve, OperatorAbort: _on_abort,
        TxComplete: _on_tx_complete, HeardCall: _on_heard, HeardReport: _on_heard,
        HeardConfirm: _on_heard, HeardRepeatRequest: _on_heard, Unintelligible: _on_heard,
    }
