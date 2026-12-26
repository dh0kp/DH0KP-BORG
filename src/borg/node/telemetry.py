# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Signed UDP telemetry of the Wi-Fi agent, stage 1 (#22; firmware/borg-node/main/wifi.c).

One datagram is one line:
    BORG/1 node=<id> boot=<8 hex> seq=<n> <payload> mac=<64 hex>
mac is HMAC-SHA256 with the provisioned key over everything before " mac=".
`verify()` never raises; `Receiver` also drops replays (same boot, seq not
newer). Telemetry is information only: nothing here controls a node.
"""
from __future__ import annotations

import hashlib
import hmac
import re

PORT = 47801
MAX_DATAGRAM = 512
_LINE = re.compile(r"BORG/1 node=(borg-[0-9a-f]{6}) boot=([0-9a-f]{8}) seq=(\d{1,10}) (.{1,300}) mac=([0-9a-f]{64})")


def sign(key: bytes, body: str) -> str:
    return body + " mac=" + hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def verify(key: bytes, datagram: bytes):
    """dict(node, boot, seq, payload) for a correctly signed line, else None."""
    if not isinstance(datagram, (bytes, bytearray)) or len(datagram) > MAX_DATAGRAM or len(key) < 16:
        return None
    try:
        text = bytes(datagram).decode("ascii")
    except UnicodeDecodeError:
        return None
    m = _LINE.fullmatch(text)
    if not m:
        return None
    body = text[: text.rindex(" mac=")]
    good = hmac.new(key, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, m.group(5)):
        return None
    return {"node": m.group(1), "boot": m.group(2), "seq": int(m.group(3)), "payload": m.group(4)}


class Receiver:
    """Verifies and drops replays per (node, boot)."""

    def __init__(self, key: bytes):
        self.key = key
        self.last = {}
        self.rejected = 0

    def accept(self, datagram: bytes):
        msg = verify(self.key, datagram)
        if msg is None:
            self.rejected += 1
            return None
        k = (msg["node"], msg["boot"])
        if msg["seq"] <= self.last.get(k, 0):
            self.rejected += 1
            return None
        self.last[k] = msg["seq"]
        return msg


def prov_line(ssid: str, psk: str, key: bytes) -> str:
    """The console line the firmware expects; checks the limits the firmware checks."""
    s, p = ssid.encode(), psk.encode()
    if not 1 <= len(s) <= 32 or "\0" in ssid:
        raise ValueError("SSID must have 1 to 32 bytes")
    if p and not 8 <= len(p) <= 63 or "\0" in psk:
        raise ValueError("WPA2 passphrase must have 8 to 63 characters (or be empty for an open network)")
    if not 16 <= len(key) <= 64:
        raise ValueError("key must have 16 to 64 bytes")
    return f"PROV {s.hex()} {p.hex()} {key.hex()}"
