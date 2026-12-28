# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Find an ALSA card by its stable id instead of its index (#9).

The card index (`pcmC1D0c`) depends on probe order and changes when USB devices
are plugged in a different order or the host reboots. The kernel also gives
every card an id (`/sys/class/sound/card1/id`, the name in brackets in
/proc/asound/cards, e.g. `Device`), which stays with the device. This module only
reads that sysfs file; it opens no sound device.
"""
from __future__ import annotations

import pathlib
import re

SYSFS = pathlib.Path("/sys/class/sound")
_CARD = re.compile(r"card(\d+)")
_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")


class CardError(LookupError):
    pass


class CardMissing(CardError):
    """No card with this id right now; it may appear later (unplugged, not enumerated yet)."""


def cards(root=SYSFS) -> dict[str, int]:
    """{card id: index} for every card under root."""
    found: dict[str, int] = {}
    root = pathlib.Path(root)
    if not root.is_dir():
        return found
    for d in sorted(root.iterdir()):
        m = _CARD.fullmatch(d.name)
        if not m:
            continue
        try:
            cid = (d / "id").read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if cid in found:            # ids are unique per kernel; refuse to guess otherwise
            found[cid] = -1
        else:
            found[cid] = int(m.group(1))
    return found


def capture_path(card_id: str, device: int = 0, root=SYSFS) -> str:
    """/dev/snd/pcmC<index>D<device>c for the card with this id, or CardError."""
    if not isinstance(card_id, str) or not _ID.fullmatch(card_id):
        raise CardError(f"not a card id: {card_id!r}")
    if not isinstance(device, int) or isinstance(device, bool) or not 0 <= device < 32:
        raise CardError("device must be 0..31")
    found = cards(root)
    idx = found.get(card_id)
    if idx is None:
        known = ", ".join(sorted(found)) or "none"
        raise CardMissing(f"no sound card with id {card_id!r} (found: {known})")
    if idx < 0:
        raise CardError(f"more than one card with id {card_id!r}; use --device")
    return f"/dev/snd/pcmC{idx}D{device}c"
