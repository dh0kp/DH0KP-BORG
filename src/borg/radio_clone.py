# SPDX-License-Identifier: GPL-3.0-or-later
"""Clone-mode handshake with a Baofeng UV-5R family radio over the K1 data lines (#6, #23).

The radio's data input shares BLAU with PTT, so every byte sent to it pulls BLAU low for its start
bit. The node does this only in clone mode (firmware 0.6.11, `cl_on`; first tried as bench build 0.6.9): PTT is locked, the pin is
UART TX as open drain, and it falls back to the released PTT after 10 s without a command or on
link loss. This module only *reads*: the handshake, the radio's ident block and, if wanted, the
firmware version block. It never writes the radio's memory.

Protocol (public, as documented by the CHIRP project for the UV-5R family): the host sends a
7-byte magic one byte at a time; the radio answers 0x06. The host sends 0x02, the radio answers
an 8-byte ident (0xAA … 0xDD). The host acks with 0x06, the radio answers 0x06. A read is
"S" addr_hi addr_lo 0x40; the answer is "X" addr_hi addr_lo 0x40 and 64 bytes, acked with 0x06.
"""
from __future__ import annotations

import time

ACK = b"\x06"
# Magic strings of the family, newest first (BFB291 and later, then the original UV-5R).
MAGICS = (
    ("uv5r-291", bytes.fromhex("50bbff20120725")),
    ("uv5r-orig", bytes.fromhex("50bbff01259854")),
)
VERSION_ADDR = 0x1EC0        # firmware version string block


def _ident_ok(ident: bytes) -> bool:
    return len(ident) == 8 and ident[0] == 0xAA and ident[-1] == 0xDD


def read_block(link, addr: int, timeout: float = 1.0) -> bytes | None:
    """One 64-byte block, or None. Read only: 'S' is the radio's read request."""
    link.clone_write(bytes([0x53, addr >> 8, addr & 0xFF, 0x40]))
    head = link.clone_read(4, timeout)
    if head != bytes([0x58, addr >> 8, addr & 0xFF, 0x40]):
        return None
    data = link.clone_read(64, timeout)
    if len(data) != 64:
        return None
    link.clone_write(ACK)
    link.clone_read(1, 0.3)
    return data


def ident(link, want_version: bool = True, log=lambda m: None, settle: float = 0.3) -> dict:
    """Clone handshake. dict(ok, model, ident, version, steps); the node leaves clone mode after."""
    steps = []

    def step(m):
        steps.append(m)
        log(m)

    link.clone_on()
    time.sleep(settle)
    try:
        for name, magic in MAGICS:
            link.clone_write(magic, gap_ms=10)
            ack = link.clone_read(1, 1.0)
            step(f"{name}: magic {magic.hex()} -> {ack.hex() or 'keine Antwort'}")
            if ack != ACK:
                time.sleep(0.5)
                continue
            link.clone_write(b"\x02")
            idb = link.clone_read(8, 1.0)
            step(f"ident -> {idb.hex() or 'keine Antwort'}")
            if not _ident_ok(idb):
                return {"ok": False, "model": name, "ident": idb.hex(), "version": None, "steps": steps}
            link.clone_write(ACK)
            ack2 = link.clone_read(1, 1.0)
            step(f"ack -> {ack2.hex() or 'keine Antwort'}")
            version = None
            if want_version and ack2 == ACK:
                blk = read_block(link, VERSION_ADDR)
                if blk is not None:
                    version = blk[48:62].rstrip(b"\x00\xff").decode("ascii", "replace")
                step(f"Block {VERSION_ADDR:04x} -> {blk.hex() if blk else 'keine Antwort'}")
            return {"ok": ack2 == ACK, "model": name, "ident": idb.hex(), "version": version, "steps": steps}
        return {"ok": False, "model": None, "ident": None, "version": None, "steps": steps}
    finally:
        try:
            link.clone_off()
        except OSError:
            pass                         # the node leaves clone mode by itself after 10 s
