# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Identity records (#51): users, roles, licences, callsigns, training authorizations.

Each fact is a separate record (rule I2 in docs/IDENTITY.md). A role never
implies a licence, a licence never implies a callsign, and a record counts only
if the station operator has entered and verified it. Nothing is assumed.

Pure data and logic: no I/O, no network. Dates are passed in by the caller.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import os
import re
import threading
from dataclasses import dataclass, field
from enum import Enum

USER_ID = re.compile(r"^u-[a-z0-9][a-z0-9-]{0,62}\Z")
CALLSIGN = re.compile(r"^[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,4}[A-Z]\Z")
# AfuV §19(3) as a reference (no interpretation): DN0AAA-DN8ZZZ training callsigns
# that were actually assigned stay valid until 2028-12-31 at the latest.
DN_TRAINING = re.compile(r"^DN[0-8][A-Z]{3}\Z")
DN_TRAINING_SUNSET = _dt.date(2028, 12, 31)


class IdentityError(ValueError):
    pass


class Role(str, Enum):
    ADMIN = "admin"
    LICENSED_OPERATOR = "licensed-operator"
    INSTRUCTOR = "instructor"
    TRAINEE = "trainee"
    OBSERVER = "observer"


class LicenceClass(str, Enum):
    N = "N"
    E = "E"
    A = "A"


class CallsignKind(str, Enum):
    PERSONAL = "personal"
    CLUB = "club"
    TRAINING = "training"


def _check_user_id(uid) -> str:
    if not isinstance(uid, str) or not USER_ID.match(uid):
        raise IdentityError(f"user id must be pseudonymous like 'u-…', got {uid!r}")
    return uid


def _in_window(day: _dt.date, start: _dt.date, end: _dt.date | None) -> bool:
    if not isinstance(day, _dt.date):
        return False
    return start <= day and (end is None or day <= end)


@dataclass(frozen=True)
class User:
    """A pseudonymous account. Holds roles only, no personal data."""
    user_id: str
    roles: frozenset = frozenset()

    def __post_init__(self):
        _check_user_id(self.user_id)
        object.__setattr__(self, "roles", frozenset(Role(r) for r in self.roles))

    def has(self, role: Role) -> bool:
        return Role(role) in self.roles


@dataclass(frozen=True)
class LicenceRecord:
    """Licence class entered by the operator. Counts only when verified."""
    user_id: str
    licence_class: LicenceClass
    valid_from: _dt.date
    valid_until: _dt.date | None = None
    verified_by_operator: bool = False

    def __post_init__(self):
        _check_user_id(self.user_id)
        object.__setattr__(self, "licence_class", LicenceClass(self.licence_class))

    def valid_on(self, day: _dt.date) -> bool:
        return self.verified_by_operator and _in_window(day, self.valid_from, self.valid_until)


@dataclass(frozen=True)
class CallsignAssignment:
    """A callsign assignment as entered by the operator (never assumed)."""
    callsign: str
    kind: CallsignKind
    holder_id: str
    valid_from: _dt.date
    valid_until: _dt.date | None = None
    verified_by_operator: bool = False
    operators: frozenset = frozenset()  # club callsigns: listed operators; no callsign: lease (#51)

    def __post_init__(self):
        cs = self.callsign.upper() if isinstance(self.callsign, str) else ""
        if not CALLSIGN.match(cs):
            raise IdentityError(f"not a callsign shape: {self.callsign!r}")
        object.__setattr__(self, "callsign", cs)
        object.__setattr__(self, "kind", CallsignKind(self.kind))
        _check_user_id(self.holder_id)
        object.__setattr__(self, "operators", frozenset(_check_user_id(u) for u in self.operators))

    @property
    def effective_until(self) -> _dt.date | None:
        """Entered end date, capped at the DN sunset for DN0AAA-DN8ZZZ."""
        if DN_TRAINING.match(self.callsign):
            return min(self.valid_until or DN_TRAINING_SUNSET, DN_TRAINING_SUNSET)
        return self.valid_until

    def valid_on(self, day: _dt.date) -> bool:
        return self.verified_by_operator and _in_window(day, self.valid_from, self.effective_until)

    def usable_by(self, user_id: str) -> bool:
        """Holder or listed club operator. Not used for `callsign:` leases:
        `assignment.AssignmentCheck` grants those to the holder only (#51,
        operator decision 2026-12-31)."""
        return user_id == self.holder_id or (self.kind is CallsignKind.CLUB and user_id in self.operators)


@dataclass(frozen=True)
class TrainingAuthorization:
    """The operator's record that a user may act as instructor (separate from the role)."""
    instructor_id: str
    valid_from: _dt.date
    valid_until: _dt.date | None = None
    verified_by_operator: bool = False

    def __post_init__(self):
        _check_user_id(self.instructor_id)

    def valid_on(self, day: _dt.date) -> bool:
        return self.verified_by_operator and _in_window(day, self.valid_from, self.valid_until)


# Test/development parameters only; a deployment may raise them.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


@dataclass(frozen=True, repr=False)
class Credential:
    """Local password credential: only an scrypt hash with a random salt is kept."""
    user_id: str
    salt: bytes
    digest: bytes

    @classmethod
    def create(cls, user_id: str, password: str) -> "Credential":
        if not isinstance(password, str) or len(password) < 12:
            raise IdentityError("password must be a string of at least 12 characters")
        salt = os.urandom(16)
        return cls(_check_user_id(user_id), salt, _scrypt(password, salt))

    def verify(self, password: str) -> bool:
        if not isinstance(password, str):
            return False
        return hmac.compare_digest(self.digest, _scrypt(password, self.salt))

    def __repr__(self) -> str:
        return f"Credential(user_id={self.user_id!r}, scheme='scrypt', digest=<redacted>)"


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R,
                          p=SCRYPT_P, dklen=32)


@dataclass
class IdentityStore:
    """In-memory directory of the separate records. Thread-safe.

    `epoch(user_id)` increases on every change to a user's roles or records, so
    a session can detect a role change and lock (rule I5).
    """
    _users: dict = field(default_factory=dict)
    _licences: dict = field(default_factory=dict)
    _callsigns: dict = field(default_factory=dict)
    _training: dict = field(default_factory=dict)
    _credentials: dict = field(default_factory=dict, repr=False)
    _epochs: dict = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def _bump(self, uid: str) -> None:
        self._epochs[uid] = self._epochs.get(uid, 0) + 1

    def epoch(self, user_id: str) -> int:
        with self._lock:
            return self._epochs.get(user_id, 0)

    def add_user(self, user: User) -> None:
        with self._lock:
            if user.user_id in self._users:
                raise IdentityError(f"user exists: {user.user_id}")
            self._users[user.user_id] = user
            self._bump(user.user_id)

    def set_roles(self, user_id: str, roles) -> User:
        with self._lock:
            u = User(self.user(user_id).user_id, frozenset(roles))
            self._users[user_id] = u
            self._bump(user_id)
            return u

    def remove_user(self, user_id: str) -> None:
        with self._lock:
            self._users.pop(user_id, None)
            self._credentials.pop(user_id, None)
            self._bump(user_id)

    def user(self, user_id: str) -> User:
        with self._lock:
            try:
                return self._users[user_id]
            except KeyError:
                raise IdentityError(f"unknown user {user_id!r}") from None

    def users(self) -> list:
        with self._lock:
            return list(self._users.values())

    def _require(self, uid: str) -> None:
        if uid not in self._users:
            raise IdentityError(f"unknown user {uid!r}")

    def set_licence(self, rec: LicenceRecord | None, user_id: str | None = None) -> None:
        with self._lock:
            uid = rec.user_id if rec else user_id
            self._require(uid)
            if rec is None:
                self._licences.pop(uid, None)
            else:
                self._licences[uid] = rec
            self._bump(uid)

    def licence(self, user_id: str, day: _dt.date) -> LicenceRecord | None:
        """The verified licence valid on `day`, else None (never derived from roles)."""
        with self._lock:
            rec = self._licences.get(user_id)
        return rec if rec is not None and rec.valid_on(day) else None

    def add_callsign(self, a: CallsignAssignment) -> None:
        with self._lock:
            self._require(a.holder_id)
            if a.callsign in self._callsigns:
                raise IdentityError(f"callsign already assigned in this store: {a.callsign}")
            self._callsigns[a.callsign] = a
            self._bump(a.holder_id)

    def callsign(self, callsign: str) -> CallsignAssignment | None:
        with self._lock:
            return self._callsigns.get(str(callsign).upper())

    def set_training(self, t: TrainingAuthorization | None, user_id: str | None = None) -> None:
        with self._lock:
            uid = t.instructor_id if t else user_id
            self._require(uid)
            if t is None:
                self._training.pop(uid, None)
            else:
                self._training[uid] = t
            self._bump(uid)

    def training(self, user_id: str, day: _dt.date) -> TrainingAuthorization | None:
        with self._lock:
            t = self._training.get(user_id)
        return t if t is not None and t.valid_on(day) else None

    def set_password(self, user_id: str, password: str) -> None:
        with self._lock:
            self._require(user_id)
            self._credentials[user_id] = Credential.create(user_id, password)

    def login(self, user_id: str, password: str) -> User | None:
        """Local authentication. Returns the user or None. Grants nothing by itself."""
        with self._lock:
            cred = self._credentials.get(user_id)
            user = self._users.get(user_id)
        if cred is None or user is None or not cred.verify(password):
            return None
        return user

    def export_profile(self, user_id: str) -> dict:
        """JSON-safe profile of one user, without credentials (rule I8)."""
        with self._lock:
            u = self.user(user_id)
            lic = self._licences.get(user_id)
            calls = sorted(a.callsign for a in self._callsigns.values() if a.holder_id == user_id)
            tr = self._training.get(user_id)
        return {
            "contract": "borg.identity.profile", "version": "0.1",
            "user_id": u.user_id,
            "roles": sorted(r.value for r in u.roles),
            "licence": None if lic is None else {
                "class": lic.licence_class.value, "valid_from": lic.valid_from.isoformat(),
                "valid_until": lic.valid_until.isoformat() if lic.valid_until else None,
                "verified_by_operator": lic.verified_by_operator},
            "callsigns": calls,
            "training_authorization": None if tr is None else {
                "valid_from": tr.valid_from.isoformat(),
                "valid_until": tr.valid_until.isoformat() if tr.valid_until else None,
                "verified_by_operator": tr.verified_by_operator},
        }
