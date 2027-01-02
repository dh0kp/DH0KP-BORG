# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated selective write of a UV-5R clone image (#252): a plan, never a write.

Pure computation on two raw images as `radio_clone` saves them (8-byte ident, main,
aux). No device, no serial port, no file is written. The new image is made offline,
for example by editing a copy in CHIRP; this module only says what a selective
write of the difference would be, and refuses what must not be written.

`plan(old, new, allow=None)` returns:

- `blocks`: the 16-byte blocks (`radio_clone.WRITE_SIZE`) that differ, by radio
  address, each with the new bytes to send (`write`) and the old bytes (`restore`);
- `backup`: sha256 of the old image, which must be the radio's current image
  (read back right before any write) and kept as the restore source;
- `readback`: the blocks to read after writing and the bytes expected there;
- `restore`: the same blocks with the old bytes, the way back;
- `release_required: true`: writing needs a separate release step (#252, #5/#17);
  this module has no executor.

Refused (ValueError), so a plan never touches them:

- any change outside CHIRP's upload windows (`radio_clone.UPLOAD_MAIN`): the aux
  block (settings, band limits, firmware version) and the gaps at radio
  0x0CF0-0x0CFF and 0x0DF0-0x0DFF, where calibration-like data may sit;
- any change outside `allow`, a narrower list of radio address ranges [start, end)
  the caller permits (for example only the channel memory);
- a different ident or firmware field: the two images must come from one radio;
- identical images: nothing to write.
"""
from __future__ import annotations

import hashlib

from . import radio_clone
from .radio_image import _address, check_image

FORMAT = "borg.radio-write-plan"
VERSION = "1"
BLOCK = radio_clone.WRITE_SIZE
# CHIRP's upload windows as radio addresses [start, end): image offset - 8.
WINDOWS = tuple((a - 8, b - 8) for a, b in radio_clone.UPLOAD_MAIN)
MAIN_END = 8 + (radio_clone.MAIN[1] - radio_clone.MAIN[0])      # first aux offset in the image


def _inside(addr: int, ranges) -> bool:
    return any(s <= addr and addr + BLOCK <= e for s, e in ranges)


def _checked_allow(allow):
    if allow is None:
        return WINDOWS
    out = []
    for r in allow:
        if (not isinstance(r, (tuple, list)) or len(r) != 2
                or not all(isinstance(x, int) and not isinstance(x, bool) for x in r)
                or not 0 <= r[0] < r[1] or r[0] % BLOCK or r[1] % BLOCK):
            raise ValueError("allow: ranges [start, end) of radio addresses on 16-byte bounds")
        out.append((r[0], r[1]))
    return tuple(out)


def plan(old: bytes, new: bytes, allow=None) -> dict:
    """The selective write plan from `old` (the radio's image now) to `new`."""
    a, b = check_image(old), check_image(new)
    if a["ident"] != b["ident"] or a["firmware"] != b["firmware"]:
        raise ValueError("the images differ in ident or firmware field: not one radio")
    allow = _checked_allow(allow)
    blocks = {}
    for off in range(8, len(old)):
        if old[off] == new[off]:
            continue
        addr = _address(off)
        if off >= MAIN_END:
            raise ValueError(f"change in the aux block at radio 0x{addr:04X} (settings, band "
                             "limits, version): never written")
        start = addr - addr % BLOCK
        if not _inside(start, WINDOWS):
            raise ValueError(f"change at radio 0x{addr:04X} is outside CHIRP's upload windows")
        if not _inside(start, allow):
            raise ValueError(f"change at radio 0x{addr:04X} is outside the allowed ranges")
        blocks[start] = None
    if not blocks:
        raise ValueError("the images are identical: nothing to write")
    out = []
    for start in sorted(blocks):
        o = start + 8
        out.append({"address": f"0x{start:04X}", "length": BLOCK,
                    "write": new[o:o + BLOCK].hex(), "restore": old[o:o + BLOCK].hex()})
    return {
        "format": FORMAT, "version": VERSION, "simulation": True, "release_required": True,
        "radio": {"ident": a["ident"], "firmware": a["firmware"]},
        "backup": {"sha256": a["sha256"],
                   "note": "must equal a fresh read of the radio right before writing; "
                           "keep it as the restore source"},
        "target": {"sha256": b["sha256"]},
        "windows": [[f"0x{s:04X}", f"0x{e:04X}"] for s, e in WINDOWS],
        "allowed": [[f"0x{s:04X}", f"0x{e:04X}"] for s, e in allow],
        "blocks": out,
        "readback": [{"address": x["address"], "expect": x["write"]} for x in out],
        "restore": [{"address": x["address"], "write": x["restore"]} for x in out],
        "note": "a plan only: nothing is written; no executor exists in BORG for it",
    }


def apply_simulated(old: bytes, p: dict) -> bytes:
    """The image a radio would hold after the plan's writes, for tests and review."""
    img = bytearray(old)
    if hashlib.sha256(old).hexdigest() != p["backup"]["sha256"]:
        raise ValueError("old image does not match the plan's backup")
    for blk in p["blocks"]:
        o = int(blk["address"], 16) + 8
        img[o:o + BLOCK] = bytes.fromhex(blk["write"])
    return bytes(img)
