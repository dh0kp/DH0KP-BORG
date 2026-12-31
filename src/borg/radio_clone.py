# SPDX-License-Identifier: GPL-3.0-or-later
"""Clone-mode handshake with a Baofeng UV-5R family radio over the K1 data lines (#6, #23).

The radio's data input shares BLAU with PTT, so every byte sent to it pulls BLAU low for its start
bit. The node does this only in clone mode (firmware 0.6.11, `cl_on`; first tried as bench build 0.6.9): PTT is locked, the pin is
UART TX (open drain up to firmware 0.7.4, push-pull from 0.7.5, ADR-0019 amendment 4), and it falls back to the released PTT after 10 s without a command or on
link loss. This module reads: the handshake, the radio's ident block, the firmware version
block and (#207) the whole memory as CHIRP's raw image. The only write is `upload_unchanged`
(#6, operator decision 2026-12-31): it writes an image back only after a fresh read in the same
clone session has shown the radio holds exactly that image, and only CHIRP's default main ranges,
so the radio's memory cannot change through it.

Protocol: as the CHIRP driver chirp/drivers/uv5r.py implements it (GPL-2.0-or-later; checked
against upstream commit fcfe966d4b2f2bcea3174370fb58afa0f3b89449 of 2026-12-23; values and steps
only, no code taken over):
- `_do_ident`: the host sends a 7-byte magic one byte at a time, 10 ms apart; the radio answers
  0x06. The host sends 0x02; the radio answers an ident of 8 or 12 bytes ending with 0xDD (a 12-byte
  ident is reduced to 8 as CHIRP does). The host sends 0x06, the radio answers 0x06.
- `_ident_radio`: the magics of the UV-5R class in its order (`UV5R_MODEL_291`, then
  `UV5R_MODEL_ORIG`), 2 s apart after a failure; here followed by the magics of the driver's other
  classes (UV-82, UV-6, F11, A58, UV-5G; see MAGICS).
- `_read_block`: "S" addr_hi addr_lo size (0x40; 0x10 for the tail 0x1FC0-0x1FFF on radios that
  drop byte 0x1FCF, see `_do_download`). From the second block on the radio first answers 0x06
  (for the ack of the previous block). Then "X" addr_hi addr_lo 0x40 and 64 bytes; the host acks
  with 0x06 and waits 50 ms.
- `_get_radio_firmware_version`: read 0x1E80 first and discard it (newer radios answer the aux area
  wrongly otherwise), then 0x1EC0 and 0x1FC0; the version is bytes 48..61 of 0x1EC0, and byte 15 of
  0x1FC0 being 0xFF marks a radio that drops byte 0x1FCF in 0x40 reads.
- `_do_download`: ident, version, main 0x0000-0x17FF, aux 0x1EC0-0x1FFF (tail in 0x10 blocks on a
  dropped-byte radio); the image is the 8-byte ident followed by the data.
"""
from __future__ import annotations

import re
import time

ACK = b"\x06"
# Magic strings of the family: first the two of CHIRP's BaofengUV5R class (BFB291 and later, then
# the original UV-5R), then the other radio classes of chirp/drivers/uv5r.py, checked against
# upstream commit 6b872c1407e5e17887dc1699b5216dae803fefff of 2026-12-29 (#6, bench 2026-12-30:
# a "UV-5R++" answered neither of the first two; the BLAU line picture of firmware 0.7.4 showed a
# clean 0x50 frame, so the next suspects are the plug and the magic). Values only.
MAGICS = (
    ("uv5r-291", bytes.fromhex("50bbff20120725")),     # UV5R_MODEL_291
    ("uv5r-orig", bytes.fromhex("50bbff0125984d")),    # UV5R_MODEL_ORIG
    ("uv82", bytes.fromhex("50bbff20130105")),         # UV5R_MODEL_UV82
    ("uv6", bytes.fromhex("50bbff20120823")),          # UV5R_MODEL_UV6
    ("uv6-orig", bytes.fromhex("50bbff1203984d")),     # UV5R_MODEL_UV6_ORIG
    ("f11", bytes.fromhex("50bbff13a111dd")),          # UV5R_MODEL_F11
    ("a58", bytes.fromhex("50bbff20140413")),          # UV5R_MODEL_A58
    ("uv5g", bytes.fromhex("50bbff20120625")),         # UV5R_MODEL_UV5G
)
# The other CHIRP family, chirp/drivers/baofeng_common.py with baofeng_wp970i.py (GT-3WP, UV-82WP,
# WP970I, BF-A58, UV-9G, UV-S9X3; upstream commit 6b872c1407e5e17887dc1699b5216dae803fefff), sends
# the magic in one write, without the 10 ms between bytes of uv5r.py (#6, bench 2026-12-30: the
# radio answered no magic sent byte by byte). Values only.
MAGICS_BURST = (
    ("wp970i", bytes.fromhex("50bbff20140413")),       # MSTRING_WP970I (GT-3WP, UV-82WP, BF-A58)
    ("uv9g", bytes.fromhex("50bbff20120525")),         # MSTRING_UV9G
)
# Order of the attempts: (label, magic, gap_ms). First the UV-5R magic as uv5r.py sends it, then the
# same magic and the baofeng_common magics in one burst, then the rest of the uv5r.py family.
ATTEMPTS = (
    (MAGICS[0][0], MAGICS[0][1], 10),
    (MAGICS[0][0] + " burst", MAGICS[0][1], 0),
    *((n + " burst", m, 0) for n, m in MAGICS_BURST),
    *((n, m, 10) for n, m in MAGICS[1:]),
)
DUMMY_ADDR = 0x1E80          # read and discarded first (CHIRP _get_radio_firmware_version)
VERSION_ADDR = 0x1EC0        # firmware version string block
RETRY_S = 2.0                # pause before the next magic (CHIRP _ident_radio)
# Time between clone mode on and the first magic (#6, bench 2026-12-30): outside clone mode BLAU
# rests at the radio's 1.25 V (PTT/mic state); a USB cable holds the data line high for seconds
# before CHIRP sends anything. Clone mode drives it high (0.7.5); 2 s give the radio that time.
SETTLE_S = 2.0
BLOCK_PAUSE_S = 0.05         # after each block ack (CHIRP _read_block)
BLOCK_RETRIES = 2            # a block lost between node and host is asked for again (#246)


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


def read_block(link, addr: int, first: bool, timeout: float = 1.0, size: int = 0x40,
               why: list | None = None) -> bytes | None:
    """One block of size bytes (0x40 or 0x10), or None. Read only: 'S' is the radio's read request.
    On None, `why` (if given) gets what did arrive (#246): the ACK, the head and how many data
    bytes, so a short block is told apart from a missing one."""
    def fail(m):
        if why is not None:
            why.append(m)
        return None

    link.clone_write(bytes([0x53, addr >> 8, addr & 0xFF, size]))
    if not first:
        ack = link.clone_read(1, timeout)
        if ack != ACK:
            return fail(f"ACK vor dem Block: {ack.hex() or 'keins'}{_rest(link, ack)}")
    want = bytes([0x58, addr >> 8, addr & 0xFF, size])
    head = link.clone_read(4, timeout)
    if head != want:
        return fail(f"Kopf {head.hex() or '-'} statt {want.hex()}{_rest(link, head[:1] or ACK)}")
    data = link.clone_read(size, timeout)
    if len(data) != size:
        return fail(f"Kopf ok, Daten {len(data)} von {size} Bytes")
    link.clone_write(ACK)
    time.sleep(BLOCK_PAUSE_S)
    return data


REST_S = 0.3                     # after a wrong answer: how long to collect what else arrives


def _rest(link, ack: bytes) -> str:
    """After an answer that is not ACK: the bytes that follow it, so a wrong first byte is not
    all the log shows (#6). Empty after ACK or no answer; the bytes are not interpreted."""
    if not ack or ack == ACK:
        return ""
    more = link.clone_read(64, REST_S)
    return f" (danach {len(more)} Bytes: {more.hex()})" if more else " (danach nichts)"


def _enter(link, step):
    """clone_on; a node link answers whether the node confirmed clone mode (None: not known)."""
    if link.clone_on() is False:
        step("S3: Klonmodus nicht bestätigt (keine Zeile state=on), Bytes können verworfen werden")


def _leave(link, step):
    """clone_off and the node's byte counters against what the host handed over (#6)."""
    try:
        counts = link.clone_off()
    except OSError:
        return                           # the node leaves clone mode by itself after 10 s
    sent = getattr(link, "clone_sent", None)
    if sent is None:
        return                           # a link without node counters (USB, test doubles)
    if counts is None:
        step(f"S3: keine Zeile state=off gesehen, {sent} Bytes gesendet, Zähler des S3 unbekannt")
        return
    tx, rx = counts
    note = "" if tx == sent else f" – {sent - tx} Bytes fehlen im S3 (Befehl verloren oder vor dem Klonmodus)"
    step(f"S3: {tx} von {sent} Bytes an den UART übergeben, {rx} Bytes vom Funkgerät{note}")


def attempts_for(only: str | None) -> tuple:
    """ATTEMPTS, or with `only` (a MAGICS name) just that magic, sent byte by byte with 10 ms gaps
    as CHIRP's _do_ident does (#252: does the radio also answer another model's magic?)."""
    if only is None:
        return ATTEMPTS
    for name, magic in MAGICS:
        if name == only:
            return ((name, magic, 10),)
    raise ValueError(f"unknown magic {only!r} (known: {', '.join(n for n, _ in MAGICS)})")


def ident(link, want_version: bool = True, log=lambda m: None, settle: float = SETTLE_S,
          retry_s: float = RETRY_S, only: str | None = None) -> dict:
    """Clone handshake. dict(ok, model, ident, version, steps); the node leaves clone mode after.
    `only`: try just this magic (a MAGICS name) instead of all ATTEMPTS."""
    attempts = attempts_for(only)            # before clone mode: a bad name sends nothing
    steps = []

    def step(m):
        steps.append(m)
        log(m)

    _enter(link, step)
    time.sleep(settle)
    try:
        for name, magic, gap in attempts:
            link.clone_write(magic, gap_ms=gap)
            ack = link.clone_read(1, 1.0)
            step(f"{name}: magic {magic.hex()} -> {ack.hex() or 'keine Antwort'}{_rest(link, ack)}")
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
        _leave(link, step)


# --- full image, read only (#207) ---------------------------------------------------------
MAIN = (0x0000, 0x1800)          # CHIRP _do_download: main block
AUX = (0x1EC0, 0x2000)           # aux block (settings, version)
IMAGE_SIZE = 8 + (MAIN[1] - MAIN[0]) + (AUX[1] - AUX[0])   # 0x1948, the size CHIRP saves for a UV-5R


class CloneError(Exception):
    pass


def _handshake(link, step, retry_s):
    for name, magic, gap in ATTEMPTS:
        link.clone_write(magic, gap_ms=gap)
        ack = link.clone_read(1, 1.0)
        step(f"{name}: magic -> {ack.hex() or 'keine Antwort'}{_rest(link, ack)}")
        if ack != ACK:
            time.sleep(retry_s)
            continue
        link.clone_write(b"\x02")
        raw = _read_ident(link, 1.0)
        if not _ident_ok(raw):
            raise CloneError(f"unerwartete Kennung {raw.hex() or '-'}")
        link.clone_write(ACK)
        if link.clone_read(1, 1.0) != ACK:
            raise CloneError("Funkgerät verweigert den Klon-Modus")
        return name, _ident8(raw)
    raise CloneError("keine Antwort auf die Magic-Folgen (Kabel, Funkgerät aus, falsches Modell?)")


def _read_all(link, step, progress, retry_s):
    """Ident and the whole memory in one clone session (the caller enters and leaves clone mode).
    Returns (model, ident8, version, dropped, image, block_count)."""
    total = (MAIN[1] - MAIN[0]) + (AUX[1] - AUX[0])
    model, idb = _handshake(link, step, retry_s)
    first = True
    times, retried = [], []

    def blk(addr, size=0x40):
        nonlocal first
        why, t0 = [], time.monotonic()
        b = read_block(link, addr, first, size=size, why=why)
        for _ in range(BLOCK_RETRIES):
            if b is not None or first:
                break
            # the radio's bytes can be lost between node and host (UDP, #246): let the line go
            # quiet, acknowledge the block as the radio expects, and ask for the same address
            # again. Read only, the same request as before.
            gaps = getattr(link, "clone_gaps", None)
            step(f"Block {addr:04x}: {'; '.join(why)}"
                 f"{f', {gaps} Datagramme bisher verloren' if gaps else ''} – erneut angefordert")
            retried.append(addr)
            link.clone_read(512, REST_S)
            link.clone_write(ACK)
            time.sleep(BLOCK_PAUSE_S)
            b = read_block(link, addr, False, size=size, why=why)
        dt = time.monotonic() - t0
        first = False
        if b is None:
            slow = f", langsamster Block bisher {max(times):.2f} s" if times else ""
            gaps = getattr(link, "clone_gaps", None)
            lost = f", {gaps} Datagramme verloren" if gaps else ""
            raise CloneError(f"Block {addr:04x} nicht gelesen ({'; '.join(why) or 'unbekannt'}; "
                             f"nach {dt:.2f} s, {len(times)} Blöcke davor{slow}{lost})")
        times.append(dt)
        return b

    blk(0x1E80)                                    # discarded
    vblk = blk(0x1EC0)
    dropped = blk(0x1FC0)[15:16] == b"\xff"
    version = vblk[48:62].rstrip(b"\x00\xff").decode("ascii", "replace")
    step(f"Version {version!r}, dropped byte: {dropped}")
    data = bytearray(idb)
    for a in range(MAIN[0], MAIN[1], 0x40):
        data += blk(a)
        progress(len(data) - 8, total)
    aux_end = 0x1FC0 if dropped else AUX[1]
    for a in range(AUX[0], aux_end, 0x40):
        data += blk(a)
    if dropped:
        for a in range(0x1FC0, AUX[1], 0x10):
            data += blk(a, 0x10)
    progress(total, total)
    step(f"{len(times)} Blöcke in {sum(times):.1f} s, langsamster {max(times):.2f} s, "
         f"{len(retried)} erneut angefordert")
    if len(data) != IMAGE_SIZE:
        raise CloneError(f"Abbild hat {len(data)} statt {IMAGE_SIZE} Bytes")
    return model, idb, version, dropped, bytes(data), len(times)



def download(link, log=lambda m: None, settle: float = SETTLE_S, retry_s: float = RETRY_S,
             progress=lambda done, total: None) -> dict:
    """The radio's whole memory as CHIRP's raw image (8-byte ident + main + aux), read only.

    Steps as CHIRP's _do_download for the UV-5R: ident; version (0x1E80 discarded, 0x1EC0, 0x1FC0
    for the dropped-byte check); main 0x0000-0x17FF in 0x40 blocks; aux 0x1EC0-0x1FBF in 0x40 and,
    on radios that drop byte 0x1FCF, 0x1FC0-0x1FFF in 0x10 blocks. Raises CloneError; the node
    leaves clone mode in any case.
    """
    import hashlib
    steps = []

    def step(m):
        steps.append(m)
        log(m)

    _enter(link, step)
    time.sleep(settle)
    try:
        model, idb, version, dropped, data, _ = _read_all(link, step, progress, retry_s)
        return {"model": model, "ident": idb.hex(), "version": version, "dropped_byte": dropped,
                "image": data, "sha256": hashlib.sha256(data).hexdigest(), "steps": steps}
    finally:
        _leave(link, step)


# CHIRP _do_upload, default main ranges as image offsets (8-byte ident first). The gaps
# 0x0CF8-0x0D08 and 0x0DF8-0x0E08 (radio 0x0CF0-0x0CFF, 0x0DF0-0x0DFF) are never written. The aux
# block (settings, band limits, version) is not written at all by upload_unchanged.
UPLOAD_MAIN = ((0x0008, 0x0CF8), (0x0D08, 0x0DF8), (0x0E08, 0x1808))
WRITE_SIZE = 0x10
WRITE_PAUSE_S = 0.05             # CHIRP _send_block: 50 ms before reading the ack


def upload_unchanged(link, image: bytes, log=lambda m: None, settle: float = SETTLE_S,
                     retry_s: float = RETRY_S, progress=lambda done, total: None) -> dict:
    """Write `image` back to the radio, only if the radio already holds exactly this image (#6).

    One clone session: handshake (the radio's ident must equal the image's), a full read as in
    download(), a byte-for-byte compare with `image` (any difference: CloneError, nothing written),
    then CHIRP's write frames 'X' addr_hi addr_lo 0x10 + 16 bytes for UPLOAD_MAIN, each answered
    by 0x06. The aux block is not written. Because every byte written equals the byte the radio
    holds, an abort at any block leaves the memory as it was. Verify with a fresh download().
    """
    import hashlib
    if len(image) != IMAGE_SIZE:
        raise CloneError(f"Abbild hat {len(image)} statt {IMAGE_SIZE} Bytes")
    steps = []

    def step(m):
        steps.append(m)
        log(m)

    blocks = [(off - 8, image[off:off + WRITE_SIZE]) for a, b in UPLOAD_MAIN
              for off in range(a, b, WRITE_SIZE)]
    _enter(link, step)
    time.sleep(settle)
    written = 0
    try:
        model, idb, version, dropped, data, _ = _read_all(link, step, lambda d, t: None, retry_s)
        if idb != image[:8]:
            raise CloneError(f"Kennung des Geräts {idb.hex()} passt nicht zum Abbild {image[:8].hex()}")
        if data != image:
            diff = sum(1 for x, y in zip(data, image) if x != y)
            raise CloneError(f"Gerät weicht in {diff} Bytes vom Abbild ab – nur unveränderter Upload "
                             f"freigegeben, nichts geschrieben")
        step(f"Gerät und Abbild bytegleich (sha256 {hashlib.sha256(image).hexdigest()[:8]}), "
             f"schreibe {len(blocks)} Blöcke à 16 Bytes (Hauptspeicher, ohne Kalibrierlücken und Aux)")
        rest = link.clone_read(4, REST_S)            # the ack for the last read block, if it came
        if rest.strip(ACK):
            raise CloneError(f"unerwartete Bytes vor dem Schreiben: {rest.hex()}, nichts geschrieben")
        pending = len(rest) == 0                     # the radio may send that ack with the next frame
        for addr, chunk in blocks:
            link.clone_write(bytes([0x58, addr >> 8, addr & 0xFF, WRITE_SIZE]) + chunk)
            time.sleep(WRITE_PAUSE_S)
            ack = link.clone_read(1, 1.0)
            if ack == ACK and pending:
                ack2 = link.clone_read(1, 0.2)
                if ack2 not in (b"", ACK):
                    raise CloneError(f"Block {addr:04x}: Antwort {(ack + ack2).hex()}")
                pending = False
            if ack != ACK:
                raise CloneError(f"Block {addr:04x} nicht bestätigt ({ack.hex() or 'keine Antwort'}{_rest(link, ack)}); "
                                 f"{written} Blöcke davor geschrieben, alle bytegleich zum Gerät")
            written += 1
            progress(written, len(blocks))
        step(f"{written} Blöcke geschrieben und bestätigt")
        return {"model": model, "ident": idb.hex(), "version": version, "written_blocks": written,
                "sha256": hashlib.sha256(image).hexdigest(), "steps": steps}
    finally:
        _leave(link, step)


# The file name save_image writes: <UTC time>-<sha8>.img. Readers of the image directory (the RX
# Monitor, borg.core.k1_images) match names with this pattern only (fullmatch).
IMAGE_NAME = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}\.img")


def save_image(res: dict, directory) -> "pathlib.Path":
    """Store a downloaded image as <UTC time>-<sha8>.img (mode 0600, directory 0700) with a JSON note."""
    import json
    import os
    import pathlib
    d = pathlib.Path(directory)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)                          # also if it existed with looser rights
    now = int(time.time())
    for later in range(10):
        # an image of the same content saved in the same second (e.g. the verify read right
        # after an upload, #6) takes the next free second; names keep the stored format
        stem = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now + later)) + "-" + res["sha256"][:8]
        p = d / (stem + ".img")
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(f"no free name for {res['sha256'][:8]} near {now}")
    with os.fdopen(fd, "wb") as f:
        f.write(res["image"])
    meta = {k: v for k, v in res.items() if k != "image"}
    fd = os.open(d / (stem + ".json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(meta, f, indent=1)
    return p
