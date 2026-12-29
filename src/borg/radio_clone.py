# SPDX-License-Identifier: GPL-3.0-or-later
"""Clone-mode handshake with a Baofeng UV-5R family radio over the K1 data lines (#6, #23).

The radio's data input shares BLAU with PTT, so every byte sent to it pulls BLAU low for its start
bit. The node does this only in clone mode (firmware 0.6.11, `cl_on`; first tried as bench build 0.6.9): PTT is locked, the pin is
UART TX as open drain, and it falls back to the released PTT after 10 s without a command or on
link loss. This module only *reads*: the handshake, the radio's ident block and, if wanted, the
firmware version block. It never writes the radio's memory.

Protocol: as the CHIRP driver chirp/drivers/uv5r.py implements it (GPL-2.0-or-later; checked
against upstream commit fcfe966d4b2f2bcea3174370fb58afa0f3b89449 of 2026-12-23; values and steps
only, no code taken over):
- `_do_ident`: the host sends a 7-byte magic one byte at a time, 10 ms apart; the radio answers
  0x06. The host sends 0x02; the radio answers an ident of 8 or 12 bytes ending with 0xDD (a 12-byte
  ident is reduced to 8 as CHIRP does). The host sends 0x06, the radio answers 0x06.
- `_ident_radio`: the magics of the UV-5R class in its order (`UV5R_MODEL_291`, then
  `UV5R_MODEL_ORIG`), 2 s apart after a failure.
- `_read_block`: "S" addr_hi addr_lo 0x40. From the second block on the radio first answers 0x06
  (for the ack of the previous block). Then "X" addr_hi addr_lo 0x40 and 64 bytes; the host acks
  with 0x06 and waits 50 ms.
- `_get_radio_firmware_version`: read 0x1E80 first and discard it (newer radios answer the aux area
  wrongly otherwise), then 0x1EC0; the version is bytes 48..61 of that block.
"""
from __future__ import annotations

import time

ACK = b"\x06"
# Magic strings of the family, newest first (BFB291 and later, then the original UV-5R).
MAGICS = (
    ("uv5r-291", bytes.fromhex("50bbff20120725")),     # UV5R_MODEL_291
    ("uv5r-orig", bytes.fromhex("50bbff0125984d")),    # UV5R_MODEL_ORIG
)
DUMMY_ADDR = 0x1E80          # read and discarded first (CHIRP _get_radio_firmware_version)
VERSION_ADDR = 0x1EC0        # firmware version string block
RETRY_S = 2.0                # pause before the next magic (CHIRP _ident_radio)


def _ident_ok(ident: bytes) -> bool:
    return len(ident) in (8, 12) and ident[-1] == 0xDD


def _ident8(ident: bytes) -> bytes:
    """A 12-byte ident reduced to 8, as CHIRP does (it drops the 0x01 bytes)."""
    return ident if len(ident) == 8 else bytes([ident[0], ident[3], ident[5]]) + ident[7:]


def _read_ident(link, timeout: float) -> bytes:
    out = bytearray()
    while len(out) < 12:
        b = link.clone_read(1, timeout)
        if not b:
            break
        out += b
        if b == b"\xdd":
            break
    return bytes(out)


def read_block(link, addr: int, first: bool, timeout: float = 1.0) -> bytes | None:
    """One 64-byte block, or None. Read only: 'S' is the radio's read request."""
    link.clone_write(bytes([0x53, addr >> 8, addr & 0xFF, 0x40]))
    if not first and link.clone_read(1, timeout) != ACK:
        return None
    head = link.clone_read(4, timeout)
    if head != bytes([0x58, addr >> 8, addr & 0xFF, 0x40]):
        return None
    data = link.clone_read(64, timeout)
    if len(data) != 64:
        return None
    link.clone_write(ACK)
    time.sleep(0.05)
    return data


def ident(link, want_version: bool = True, log=lambda m: None, settle: float = 0.3,
          retry_s: float = RETRY_S) -> dict:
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
                time.sleep(retry_s)
                continue
            link.clone_write(b"\x02")
            raw = _read_ident(link, 1.0)
            step(f"ident -> {raw.hex() or 'keine Antwort'}")
            if not _ident_ok(raw):
                return {"ok": False, "model": name, "ident": raw.hex(), "version": None, "steps": steps}
            idb = _ident8(raw)
            link.clone_write(ACK)
            ack2 = link.clone_read(1, 1.0)
            step(f"ack -> {ack2.hex() or 'keine Antwort'}")
            version = None
            if want_version and ack2 == ACK:
                blk = None
                if read_block(link, DUMMY_ADDR, first=True) is not None:
                    blk = read_block(link, VERSION_ADDR, first=False)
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
