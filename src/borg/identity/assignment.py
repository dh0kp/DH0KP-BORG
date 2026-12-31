# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Who may hold a `callsign:` lease (#51). Simulation only.

`AssignmentCheck(store)` is the assignment lookup a `LeaseManager` takes for
`callsign:` resources. It adds no policy of its own; it only combines what the
identity layer already decides:

* `CallsignAssignment.valid_on(day)`: verified, within `valid_from` and the
  entered end date, and for DN0AAA-DN8ZZZ not after 2028-12-31 (AfuV §19(3)
  reference);
* `CallsignAssignment.usable_by(user_id)`: the holder, or a listed operator of
  a club callsign;
* `TrainingSession.precondition(now, day)`: a trainee may use the callsign of
  the instructor who supervises an active session for exactly this callsign.

Everything else is refused (deny by default). A positive answer is no TX
permission (ADR-0007).
"""
from __future__ import annotations

import datetime as _dt
import threading

from .model import IdentityStore


class AssignmentCheck:
    def __init__(self, store: IdentityStore, sessions=()):
        self.store = store
        self._sessions = list(sessions)
        self._lock = threading.Lock()

    def add_session(self, session) -> None:
        """Register a supervised training session (from `session.start`)."""
        with self._lock:
            self._sessions.append(session)

    def __call__(self, holder_id: str, callsign: str, now: float,
                 day: _dt.date) -> tuple[bool, str]:
        if not isinstance(day, _dt.date) or isinstance(day, _dt.datetime):
            return False, "no valid date given"
        a = self.store.callsign(callsign)
        if a is None:
            return False, f"callsign {callsign} not assigned in the identity store"
        if not a.valid_on(day):
            return False, f"callsign {a.callsign} not valid on {day.isoformat()}"
        if a.usable_by(holder_id):
            return True, f"assignment of {a.callsign} usable by {holder_id}"
        with self._lock:
            sessions = [s for s in self._sessions
                        if s.trainee_id == holder_id and s.callsign == a.callsign]
        for s in sessions:
            ok, _why = s.precondition(now, day)
            if ok:
                return True, (f"trainee {holder_id} in supervised session {s.session_id} "
                              f"under {s.instructor_id}")
        return False, f"{holder_id} may not use callsign {a.callsign}"
