# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A/B over-the-air update model for the node base (#22). Pure logic, no I/O.

Signature checking is injected: `verify(image_bytes, signature, key_id) -> bool`.
The standard library has no Ed25519, so tests use an HMAC test double. Real
firmware must use an asymmetric signature (e.g. Ed25519 / ECDSA with secure
boot); only the public key lives on the node, and no signing key is ever
committed to this repository (docs/NODE.md, N12).

Image format (reference):
- v1: MAGIC + version (uint32 big endian) + body;
- v2: MAGIC2 + version (uint32 big endian) + board length (1 byte) + board
  profile id (ASCII) + body.
Version and board profile are part of the signed bytes, so neither can be
changed without breaking the signature. A manager bound to a board profile
accepts only v2 images for exactly that profile (N17); this is the "wrong
board" case of the hardware-free CI in #22.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from typing import Callable

MAGIC = b"BORGFW1\0"
MAGIC2 = b"BORGFW2\0"
HEADER_LEN = len(MAGIC) + 4
MAX_BOARD_ID = 64

Verify = Callable[[bytes, bytes, str], bool]


def build_image(version: int, body: bytes, board: str | None = None) -> bytes:
    """Build a reference image (for simulation and tests); v2 if `board` is given."""
    if board is None:
        return MAGIC + int(version).to_bytes(4, "big") + bytes(body)
    b = board.encode("ascii")
    if not 0 < len(b) <= MAX_BOARD_ID:
        raise ValueError(f"board id must be 1..{MAX_BOARD_ID} ASCII characters")
    return MAGIC2 + int(version).to_bytes(4, "big") + bytes([len(b)]) + b + bytes(body)


def image_version(image: bytes):
    if len(image) < HEADER_LEN or image[:len(MAGIC)] not in (MAGIC, MAGIC2):
        return None
    return int.from_bytes(image[len(MAGIC):HEADER_LEN], "big")


def image_board(image: bytes):
    """Board profile id of a v2 image; None for v1, a short or a malformed header."""
    if len(image) <= HEADER_LEN or image[:len(MAGIC2)] != MAGIC2:
        return None
    n = image[HEADER_LEN]
    raw = image[HEADER_LEN + 1:HEADER_LEN + 1 + n]
    if not 0 < n <= MAX_BOARD_ID or len(raw) != n:
        return None
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        return None


def slot_limit(app_slots: dict) -> int:
    """Largest image every app slot can hold, from `borg.partitions.summary()["app_slots"]`."""
    sizes = list(app_slots.values()) if isinstance(app_slots, dict) else []
    if not sizes or not all(type(v) is int and v > HEADER_LEN for v in sizes):
        raise ValueError("app_slots must map names to slot sizes in bytes")
    return min(sizes)


class SlotState(str, Enum):
    EMPTY = "empty"
    WRITING = "writing"        # download in progress; never bootable
    TRIAL = "trial"            # verified, boots once on probation
    CONFIRMED = "confirmed"    # passed the health check
    INVALID = "invalid"        # failed verification, interrupted or rolled back


class OtaError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Slot:
    name: str
    state: SlotState = SlotState.EMPTY
    version: int | None = None
    sha256: str | None = None


class OtaManager:
    """Two slots A/B. `active` runs; `next_boot` is the boot selector (NVS);
    `rollback_counter` is the anti-rollback floor (eFuse-like, only rises)."""

    def __init__(self, verify: Verify, running_version: int, *, trial_period_s: float = 120.0,
                 max_image_bytes: int = 2 * 1024 * 1024, board_profile: str | None = None):
        if not callable(verify):
            raise ValueError("verify must be callable")
        if board_profile is not None and not (isinstance(board_profile, str)
                                              and 0 < len(board_profile) <= MAX_BOARD_ID
                                              and board_profile.isascii()):
            raise ValueError(f"board_profile must be 1..{MAX_BOARD_ID} ASCII characters")
        if type(max_image_bytes) is not int or max_image_bytes <= HEADER_LEN:
            raise ValueError("max_image_bytes must be an int larger than the header")
        self.board_profile = board_profile
        if not trial_period_s > 0:
            raise ValueError("trial_period_s must be > 0")
        self.verify = verify
        self.trial_period_s = trial_period_s
        self.max_image_bytes = max_image_bytes
        self.slots = {"A": Slot("A", SlotState.CONFIRMED, int(running_version)), "B": Slot("B")}
        self.active = "A"
        self.next_boot = "A"
        self.rollback_counter = int(running_version)
        self.trial_started: float | None = None   # set when a TRIAL slot has booted
        self._session: dict | None = None
        self.events: list = []

    # -- queries -----------------------------------------------------------
    @property
    def running_version(self) -> int:
        return self.slots[self.active].version

    @property
    def in_trial(self) -> bool:
        return self.slots[self.active].state is SlotState.TRIAL

    @property
    def busy(self) -> bool:
        return self._session is not None

    def _other(self, name: str) -> str:
        return "B" if name == "A" else "A"

    def _log(self, now, event: str) -> None:
        self.events.append((now, event))

    def trial_expired(self, now: float) -> bool:
        return (self.in_trial and self.trial_started is not None
                and not 0 <= now - self.trial_started <= self.trial_period_s)

    # -- download ----------------------------------------------------------
    def begin(self, *, version: int, size: int, sha256: str, signature: bytes, key_id: str,
              busy: bool, now: float) -> str:
        """Start writing the inactive slot. `busy` is True while TX or motion is active."""
        if busy:
            raise OtaError("busy-tx-or-motion")
        if self._session is not None:
            raise OtaError("in-progress")
        if self.in_trial:
            raise OtaError("trial-pending")  # never overwrite the fallback slot
        if not isinstance(version, int) or isinstance(version, bool):
            raise OtaError("version")
        if version <= self.running_version or version < self.rollback_counter:
            self._log(now, f"reject:downgrade:{version}")
            raise OtaError("downgrade")
        if not isinstance(size, int) or not HEADER_LEN < size <= self.max_image_bytes:
            raise OtaError("size")
        target = self._other(self.active)
        self.slots[target] = Slot(target, SlotState.WRITING)
        if self.next_boot == target:
            self.next_boot = self.active
        self._session = {"target": target, "version": version, "size": size, "sha256": sha256,
                         "signature": signature, "key_id": key_id, "buf": bytearray()}
        self._log(now, f"begin:{target}:{version}")
        return target

    def write(self, chunk: bytes) -> None:
        s = self._session
        if s is None:
            raise OtaError("no-session")
        if not isinstance(chunk, (bytes, bytearray)):
            self._fail(None, "format")
            raise OtaError("format")
        if len(s["buf"]) + len(chunk) > s["size"]:
            self._fail(None, "size")
        s["buf"] += chunk

    def _fail(self, now, reason: str):
        s, self._session = self._session, None
        if s is not None:
            self.slots[s["target"]] = Slot(s["target"], SlotState.INVALID)
        self._log(now, f"reject:{reason}")
        raise OtaError(reason)

    def finish(self, now: float) -> str:
        s = self._session
        if s is None:
            raise OtaError("no-session")
        data = bytes(s["buf"])
        if len(data) != s["size"]:
            self._fail(now, "size")
        digest = hashlib.sha256(data).hexdigest()
        if digest != s["sha256"]:
            self._fail(now, "hash")
        v = image_version(data)
        if v != s["version"]:
            self._fail(now, "version-mismatch")
        if v <= self.running_version or v < self.rollback_counter:
            self._fail(now, "downgrade")
        if self.board_profile is not None and image_board(data) != self.board_profile:
            self._fail(now, "wrong-board")
        if not self.verify(data, s["signature"], s["key_id"]):
            self._fail(now, "signature")
        self._session = None
        self.slots[s["target"]] = Slot(s["target"], SlotState.TRIAL, v, digest)
        self.next_boot = s["target"]
        self._log(now, f"staged:{s['target']}:{v}")
        return s["target"]

    def abort(self, now: float) -> None:
        if self._session is not None:
            try:
                self._fail(now, "aborted")
            except OtaError:
                pass

    # -- boot / confirm ----------------------------------------------------
    def boot(self, now: float) -> str:
        """Bootloader decision. Any download in flight is lost (RAM). A TRIAL
        slot that already booted once without confirmation is rolled back."""
        if self._session is not None:
            self.slots[self._session["target"]] = Slot(self._session["target"], SlotState.INVALID)
            self._session = None
            self._log(now, "interrupted")
        cur = self.slots[self.active]
        if cur.state is SlotState.TRIAL and self.trial_started is not None:
            cur.state = SlotState.INVALID
            self._log(now, f"rollback:{cur.name}:{cur.version}")
            self.trial_started = None
            self.next_boot = self._other(cur.name)
        target = self.slots[self.next_boot]
        if target.state is SlotState.TRIAL and target.version >= self.rollback_counter:
            fallback = self.active
            self.active = target.name
            self.trial_started = now
            self.next_boot = fallback  # a crash before confirm boots the old slot
            self._log(now, f"boot-trial:{target.name}:{target.version}")
        elif target.state is SlotState.CONFIRMED and target.version >= self.rollback_counter:
            self.active = target.name
            self._log(now, f"boot:{target.name}:{target.version}")
        else:
            ok = [s for s in self.slots.values()
                  if s.state is SlotState.CONFIRMED and s.version >= self.rollback_counter]
            if not ok:
                raise OtaError("no-bootable-slot")
            self.active = self.next_boot = ok[0].name
            self._log(now, f"boot-fallback:{ok[0].name}:{ok[0].version}")
        return self.active

    def confirm(self, health_ok: bool, now: float) -> bool:
        """Mark the trial slot good after a successful health check within the trial period."""
        if not (self.in_trial and health_ok and not self.trial_expired(now)):
            return False
        slot = self.slots[self.active]
        slot.state = SlotState.CONFIRMED
        self.rollback_counter = max(self.rollback_counter, slot.version)
        self.next_boot = self.active
        self.trial_started = None
        self._log(now, f"confirmed:{slot.name}:{slot.version}")
        return True
