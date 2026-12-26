# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Control channel for the audio link, separate from the audio stream (#9).

Messages are small JSON datagrams, version 1:
  {"v": 1, "type": "hb"}               heartbeat
  {"v": 1, "type": "ptt", "on": true}  PTT request / release

Rules:
  * PTT requests go only to the given TxGuard, with a network source. The
    guard keys only inside a valid local authorization (docs/GUARD.md); this
    module cannot authorize, revoke or clear a lockout.
  * Only control heartbeats refresh the guard link. Audio packets never do,
    and nothing in the audio path calls the guard (no VOX).
  * Fail-safe: a control link that goes silent for `timeout_s`, a close(), or
    a malformed message never keys; a silent link releases PTT.
  * This module keeps no PTT state of its own; `ptt` reads the guard.
"""
from __future__ import annotations

import json
from typing import Optional

from ..guard import LOCAL, TxGuard
from .sim import LoopbackUdp

VERSION = 1
MAX_MESSAGE = 256


class ControlError(ValueError):
    pass


def encode(msg_type: str, on: Optional[bool] = None) -> bytes:
    msg = {"v": VERSION, "type": msg_type}
    if on is not None:
        msg["on"] = on
    return json.dumps(msg, separators=(",", ":")).encode()


def decode(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_MESSAGE:
        raise ControlError("message too long or not bytes")
    try:
        msg = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ControlError("not JSON") from None
    if not isinstance(msg, dict) or msg.get("v") != VERSION or type(msg.get("v")) is not int:
        raise ControlError("unsupported version")
    if msg.get("type") == "hb" and set(msg) == {"v", "type"}:
        return msg
    if (msg.get("type") == "ptt" and set(msg) == {"v", "type", "on"}
            and isinstance(msg["on"], bool)):
        return msg
    raise ControlError("unknown or malformed message")


class ControlSession:
    """Maps control messages onto a TxGuard. Call tick() periodically."""

    def __init__(self, guard: TxGuard, source: str = "network", timeout_s: float = 1.0):
        if source == LOCAL:
            raise ValueError("the control channel is a network source, never 'local'")
        if not 0 < timeout_s <= guard.config.link_timeout_s:
            raise ValueError("timeout_s must be > 0 and <= the guard link timeout")
        self.guard, self.source, self.timeout_s = guard, source, timeout_s
        self.last_rx: Optional[float] = None
        self.rejected = 0
        self.timeouts = 0

    @property
    def ptt(self) -> bool:
        return self.guard.ptt

    @property
    def link_alive(self) -> bool:
        return self.last_rx is not None

    def handle(self, data: bytes, now: float) -> bool:
        """Process one datagram; return True if it was valid."""
        try:
            msg = decode(data)
        except ControlError:
            self.rejected += 1
            self.tick(now)
            return False
        self.last_rx = now
        self.guard.heartbeat(now)
        if msg["type"] == "ptt":
            if msg["on"]:
                self.guard.request_ptt(self.source, now)
            else:
                self.guard.release_ptt(now)
        return True

    def tick(self, now: float) -> None:
        if self.last_rx is not None and not 0 <= now - self.last_rx <= self.timeout_s:
            self.last_rx = None
            self.timeouts += 1
            self.guard.release_ptt(now)
        elif self.last_rx is None:
            self.guard.release_ptt(now)
        self.guard.tick(now)

    def close(self, now: float) -> None:
        self.last_rx = None
        self.guard.release_ptt(now)


class ControlEndpoint:
    """ControlSession on its own UDP socket on 127.0.0.1 (not the audio socket)."""

    def __init__(self, session: ControlSession, host: str = "127.0.0.1", port: int = 0):
        self.session = session
        self.udp = LoopbackUdp(host, port)
        self.address = self.udp.address

    def poll(self, now: float, timeout: float = 0.0) -> int:
        """Handle every pending datagram (waiting up to `timeout` s for the
        first one), then tick. Return the number of valid messages."""
        n, wait = 0, timeout
        while (item := self.udp.recv(wait)) is not None:
            n += self.session.handle(item[0], now)
            wait = 0.0
        self.session.tick(now)
        return n

    def close(self, now: float) -> None:
        self.session.close(now)
        self.udp.close()
