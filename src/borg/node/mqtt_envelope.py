# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Signed payload envelope for node data over MQTT (ADR-0022 point 5, migration step 2, #276).

Standard library only. Stage A: no broker, no MQTT client, no firmware. This
module only builds and checks payloads; it keys nothing and moves nothing.

A node publishes on `borg/v1/node/<node_id>/...` the payload

    {"node_id": "borg-01", "counter": 4294967297, "topic": "borg/v1/node/borg-01/health",
     "retain": false, "body": {...}, "mac": "<64 lowercase hex>"}

with mac = HMAC-SHA256(node key, DOMAIN + canonical(all fields but mac)) and the
same canonical JSON as borg.core.auth. The own domain string keeps an MQTT
payload from being accepted on the HTTP or BORG/1 paths and the reverse.
`topic` and `retain` are inside the MAC, so the broker can neither move a
payload to another topic nor turn a live message into a retained one.

Counter without a clock: counter = boot_count * 2**32 + seq, boot_count is
raised in NVS at every boot before the first publish (1 .. 2**31-1), seq starts
at 1 per boot (1 .. 2**32-1). So the counter rises strictly across reboots and
stays within borg.core.auth.MAX_COUNTER.

Retained payloads are claims, not liveness (gate E1). A payload signed with
retain=true is delivered again to every new subscriber, and MQTT 3.1.1 hands it
to subscribers that were already connected with the retain flag cleared. So the
envelope's own flag decides: retain=true is accepted as a claim without
consuming the counter and never makes a node fresh. retain=false is live: its
counter must be greater than the last accepted one and is consumed (persisted
first, fail closed). A delivery marked retained whose envelope says
retain=false was altered on the way and is refused.

Keys are never logged, returned or shown by repr(). A rejection carries an
internal `reason` for tests and logs only.
"""
from __future__ import annotations

import hashlib
import hmac
import threading
from dataclasses import dataclass

from borg.core.auth import MAX_COUNTER, MIN_KEY_BYTES, CounterStore, _parse_json, canonical
from borg.node_profile import NODE_ID, topic_problems

DOMAIN = b"borg.node.mqtt-envelope/1\n"
SEQ_BITS = 32
MAX_SEQ = 2 ** SEQ_BITS - 1
MAX_BOOT = 2 ** 31 - 1
MAX_PAYLOAD = 16 * 1024          # bytes of one MQTT payload
FIELDS = ("node_id", "counter", "topic", "retain", "body")
_ENVELOPE_KEYS = frozenset(FIELDS + ("mac",))
_DUMMY_KEY = b"\x00" * 32
assert (MAX_BOOT << SEQ_BITS) | MAX_SEQ == MAX_COUNTER


class EnvelopeError(Exception):
    """A payload was refused. `reason` is for tests and logs, never for the sender."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def make_counter(boot_count: int, seq: int) -> int:
    if not (_is_int(boot_count) and 1 <= boot_count <= MAX_BOOT):
        raise ValueError(f"boot_count must be 1..{MAX_BOOT}")
    if not (_is_int(seq) and 1 <= seq <= MAX_SEQ):
        raise ValueError(f"seq must be 1..{MAX_SEQ}")
    return (boot_count << SEQ_BITS) | seq


def split_counter(counter: int) -> tuple[int, int]:
    """(boot_count, seq) of a counter; ValueError outside the layout."""
    if not (_is_int(counter) and 0 < counter <= MAX_COUNTER):
        raise ValueError("counter out of range")
    boot, seq = counter >> SEQ_BITS, counter & MAX_SEQ
    if boot < 1 or seq < 1:
        raise ValueError("counter has no boot_count or no seq")
    return boot, seq


def _check_key(key) -> bytes:
    if not isinstance(key, (bytes, bytearray)) or len(key) < MIN_KEY_BYTES:
        raise ValueError(f"key must be at least {MIN_KEY_BYTES} bytes")
    return bytes(key)


def compute_mac(key: bytes, fields: dict) -> str:
    data = DOMAIN + canonical({k: fields[k] for k in FIELDS})
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def _field_problems(node_id, topic, retain, body) -> list[str]:
    out = []
    if not (isinstance(node_id, str) and NODE_ID.match(node_id)):
        out.append("node_id")
    elif not isinstance(topic, str) or topic_problems(topic, node_id):
        out.append("topic")
    if not isinstance(retain, bool):
        out.append("retain")
    if not isinstance(body, dict):
        out.append("body")
    return out


def envelope(node_id: str, key: bytes, boot_count: int, seq: int, topic: str, retain: bool,
             body: dict) -> dict:
    """Build a signed envelope (node side; the firmware does the same in C)."""
    key = _check_key(key)
    problems = _field_problems(node_id, topic, retain, body)
    if problems:
        raise ValueError("invalid " + ", ".join(problems))
    fields = {"node_id": node_id, "counter": make_counter(boot_count, seq), "topic": topic,
              "retain": retain, "body": body}
    fields["mac"] = compute_mac(key, fields)
    return fields


def encode(env: dict) -> bytes:
    """The MQTT payload: canonical JSON of the whole envelope, at most MAX_PAYLOAD bytes."""
    raw = canonical(env)
    if len(raw) > MAX_PAYLOAD:
        raise ValueError(f"payload larger than {MAX_PAYLOAD} bytes")
    return raw


@dataclass(frozen=True)
class Message:
    node_id: str
    counter: int
    boot_count: int
    seq: int
    topic: str
    body: dict
    claim: bool      # retained claim: shown as "last claimed", never liveness

    @property
    def fresh(self) -> bool:
        return not self.claim


class Verifier:
    """Checks payloads received from the broker. Thread-safe: check-and-consume
    of the counter is atomic. `keys` maps node_id to the node key (the same key
    as for BORG/1 telemetry, never the MQTT transport secret)."""

    def __init__(self, keys: dict, counters: CounterStore | None = None, *,
                 max_payload: int = MAX_PAYLOAD):
        checked = {}
        for node_id, key in dict(keys).items():
            if not (isinstance(node_id, str) and NODE_ID.match(node_id)):
                raise ValueError("invalid node_id in keys")
            checked[node_id] = _check_key(key)
        self._keys = checked
        self.counters = counters if counters is not None else CounterStore()
        self.max_payload = max_payload
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"Verifier(nodes={sorted(self._keys)}, persistent_counters={self.counters.persistent})"

    def verify(self, raw: bytes, topic: str, retained: bool) -> Message:
        """`topic` and `retained` are what the broker delivered, not what the payload says."""
        if not isinstance(raw, (bytes, bytearray)) or len(raw) > self.max_payload:
            raise EnvelopeError("size")
        try:
            env = _parse_json(bytes(raw))
        except (UnicodeDecodeError, ValueError):
            raise EnvelopeError("format") from None
        if not (isinstance(env, dict) and set(env) == _ENVELOPE_KEYS
                and _is_int(env["counter"]) and isinstance(env["mac"], str)
                and len(env["mac"]) == 64
                and not _field_problems(env["node_id"], env["topic"], env["retain"], env["body"])):
            raise EnvelopeError("format")
        try:
            boot, seq = split_counter(env["counter"])
        except ValueError:
            raise EnvelopeError("format") from None
        node_id = env["node_id"]
        key = self._keys.get(node_id)
        try:
            expected = compute_mac(key if key is not None else _DUMMY_KEY, env)
        except (ValueError, TypeError):   # e.g. 1e400 parses as inf, canonical() refuses it
            raise EnvelopeError("format") from None
        mac_ok = hmac.compare_digest(expected.encode("ascii"), env["mac"].encode("utf-8", "replace"))
        if key is None:
            raise EnvelopeError("unknown-node")
        if not mac_ok:
            raise EnvelopeError("mac")
        if topic != env["topic"]:
            raise EnvelopeError("topic")
        if not isinstance(retained, bool) or (retained and not env["retain"]):
            raise EnvelopeError("retain")
        msg = Message(node_id, env["counter"], boot, seq, env["topic"], env["body"], env["retain"])
        if msg.claim:
            return msg                    # a claim never consumes or checks the counter
        with self._lock:
            if env["counter"] <= self.counters.get(node_id):
                raise EnvelopeError("replay")
            try:
                self.counters.put(node_id, env["counter"])
            except OSError:
                raise EnvelopeError("counter-store") from None   # fail closed
        return msg
