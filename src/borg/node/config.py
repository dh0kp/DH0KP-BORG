# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Authenticated node configuration (#22). Pure logic, no I/O.

Network messages are raw bytes plus a MAC. The MAC check is injected
(`verify_mac(message_bytes, mac) -> bool`); the tests use an HMAC test double.
Each message carries a strictly increasing counter (replay protection) and the
target node id. Changes are all-or-nothing.

Safety-relevant fields can only move in the safe direction from the network
(time-outs shorter, dead time longer). The unsafe direction needs LOCAL.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Callable

from borg.guard import LOCAL

SHORTER = "shorter-is-safe"
LONGER = "longer-is-safe"
FREE = "free"


@dataclass(frozen=True)
class Field:
    direction: str
    lo: float
    hi: float


FIELDS = {
    "tx.arm_timeout_s": Field(SHORTER, 1.0, 3600.0),
    "tx.tx_timeout_s": Field(SHORTER, 1.0, 600.0),
    "tx.link_timeout_s": Field(SHORTER, 0.5, 30.0),
    "motor.enable_timeout_s": Field(SHORTER, 1.0, 3600.0),
    "motor.motion_timeout_s": Field(SHORTER, 1.0, 600.0),
    "motor.link_timeout_s": Field(SHORTER, 0.5, 30.0),
    "motor.reverse_dead_time_s": Field(LONGER, 0.0, 30.0),
    "node.heartbeat_interval_s": Field(FREE, 0.5, 60.0),
}


class ConfigError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ConfigStore:
    def __init__(self, node_id: str, values: dict, verify_mac: Callable[[bytes, bytes], bool]):
        if not callable(verify_mac):
            raise ValueError("verify_mac must be callable")
        unknown = set(values) - set(FIELDS)
        if unknown:
            raise ValueError(f"unknown config keys {sorted(unknown)}")
        self.node_id = node_id
        self.values = dict(values)
        self.verify_mac = verify_mac
        self.counter = 0  # last authenticated counter; NVS in firmware
        self.events: list = []

    def _check(self, changes, network: bool) -> dict:
        if not isinstance(changes, dict) or not changes:
            raise ConfigError("empty")
        out = {}
        for k, v in changes.items():
            f = FIELDS.get(k)
            if f is None:
                raise ConfigError(f"unknown-key:{k}")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ConfigError(f"type:{k}")
            if not f.lo <= v <= f.hi:
                raise ConfigError(f"range:{k}")
            cur = self.values.get(k)
            if network and cur is not None:
                if f.direction == SHORTER and v > cur:
                    raise ConfigError(f"unsafe-direction:{k}")
                if f.direction == LONGER and v < cur:
                    raise ConfigError(f"unsafe-direction:{k}")
            out[k] = float(v)
        return out

    def apply_network(self, message: bytes, mac: bytes) -> dict:
        """Authenticate, then check counter, target, keys and direction. Returns the applied changes."""
        if not isinstance(message, (bytes, bytearray)) or not self.verify_mac(bytes(message), mac):
            raise ConfigError("mac")
        try:
            doc = json.loads(bytes(message).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ConfigError("format") from None
        if not isinstance(doc, dict) or set(doc) != {"node_id", "counter", "set"}:
            raise ConfigError("format")
        c = doc["counter"]
        if isinstance(c, bool) or not isinstance(c, int):
            raise ConfigError("format")
        if doc["node_id"] != self.node_id:
            raise ConfigError("wrong-node")
        if c <= self.counter:
            raise ConfigError("replay")
        # The counter is consumed once authenticated, even if the content is
        # rejected, so a rejected message cannot be replayed later when it
        # would happen to pass.
        self.counter = c
        changes = self._check(doc["set"], network=True)
        self.values.update(changes)
        self.events.append(("network", c, sorted(changes)))
        return changes

    def apply_local(self, changes: dict, source: str) -> dict:
        """Physical/local change (e.g. USB console with a local button press): any direction within bounds."""
        if source != LOCAL:
            raise ConfigError("local-only")
        changes = self._check(changes, network=False)
        self.values.update(changes)
        self.events.append(("local", None, sorted(changes)))
        return changes
