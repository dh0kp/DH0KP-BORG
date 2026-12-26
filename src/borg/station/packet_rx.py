# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Decoded AX.25 frames -> logbook SWL entries (#31, #46). Receive only.

A frame that passed the FCS check (borg.packet.demod) means the source station
was heard; it never counts as a QSO (#31: reception is never a QSO). What is
stored is deliberately small:

* the source callsign without SSID (the SSID goes into an APP field),
* destination, digipeater path and info length as APP fields,
* *not* the info field itself, so no third-party APRS positions or messages.

On a DIRECT channel, a frame that a digipeater has repeated is logged with path
`repeater`; `repeater_id` is the last repeating digipeater if that is a station
callsign, and None for an unreplaced alias (WIDEn-N, TRACEn-N, RELAY, ...). On a
repeater or internet-linked channel the channel's path is kept, so network
information is not lost; the digipeater path stays in an APP field either way.

The same frame (source, destination, info) heard again within `window_s`, e.g.
as a digipeated copy, is logged once. That comparison uses a hash of the info
field held in memory only. The stored entry id is derived from what is stored
anyway (source, frequency, sender, destination, time), never from the info
field, so an entry cannot be used to confirm a guessed info content. Ids are
deterministic, so re-running the same capture adds nothing; two different
frames from the same sender to the same destination within the same second
(the logbook stores whole seconds) share an id; the second one counts as
`already_logged`. Sources that are not callsign-shaped
(tactical calls, "WX", ...) are counted and not logged.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from borg.logbook import Entry, Kind, Logbook, LogbookError
from borg.logbook.model import Path, normalize_call
from borg.packet import Digi, Frame, TimedFrame

from .path import PathCategory, to_logbook
from .rx import ActiveChannel

DECODER_ID = "borg.packet.demod/1"
_ID_NS = uuid.UUID("5b0f0a3e-3c1d-4c55-9a52-30b0a9f1c002")  # packet SWL ids
# Generic path aliases that a digipeater did not replace by its own callsign.
_ALIAS = re.compile(r"(WIDE|TRACE)[1-7]?|RELAY|ECHO|GATE|TEMP[1-7]?|NOGATE|RFONLY")


def _station_call(d: Digi) -> str | None:
    if _ALIAS.fullmatch(d.call):
        return None
    try:
        return normalize_call(d.call)
    except ValueError:
        return None


def _path_label(path: tuple[Digi, ...]) -> str:
    """TNC2 convention: `*` only after the last digipeater that has repeated."""
    last = max((i for i, d in enumerate(path) if d.repeated), default=-1)
    return ",".join(d.label() + ("*" if i == last else "") for i, d in enumerate(path))


@dataclass
class PacketCaptureStats:
    logged: int = 0
    duplicates: int = 0
    non_callsign: int = 0
    already_logged: int = 0


class PacketCapture:
    def __init__(self, logbook: Logbook, channel: ActiveChannel, *, window_s: float = 30.0,
                 by: str = "packet-capture"):
        if not window_s > 0:
            raise ValueError("window_s must be positive")
        self.log, self.ch, self.by = logbook, channel, by
        self.window = timedelta(seconds=window_s)
        self.source = "packet-decode-sim" if channel.radio.simulated else "packet-decode"
        self.stats = PacketCaptureStats()
        self._recent: dict[tuple, datetime] = {}

    @staticmethod
    def _content_key(f: Frame) -> tuple:
        return (f.src, f.src_ssid, f.dest, f.dest_ssid, hashlib.sha256(bytes(f.info)).hexdigest())

    def entry_for(self, f: Frame, at_utc: datetime) -> Entry | None:
        try:
            call = normalize_call(f.src)
        except ValueError:
            return None
        repeated = [d for d in f.path if d.repeated]
        if repeated and self.ch.path is PathCategory.DIRECT:
            path, rep_id = Path.REPEATER, _station_call(repeated[-1])
        else:
            path, rep_id = to_logbook(self.ch.path), self.ch.repeater_id
        extra = {"APP_BORG_AX25_DEST": f.dest + (f"-{f.dest_ssid}" if f.dest_ssid else ""),
                 "APP_BORG_AX25_PATH": _path_label(f.path),
                 "APP_BORG_AX25_INFO_LEN": str(len(f.info)),
                 "APP_BORG_PACKET_DECODER": DECODER_ID,
                 "APP_BORG_RADIO_PROFILE": self.ch.radio.id}
        if f.src_ssid:
            extra["APP_BORG_AX25_SSID"] = str(f.src_ssid)
        e = Entry(kind=Kind.SWL, start_utc=at_utc, call_raw=call, rx_mhz=self.ch.rx_hz / 1e6,
                  mode="PKT", path=path, repeater_id=rep_id, source=self.source,
                  confidence=1.0, notes="AX.25 UI frame heard (FCS ok); info field not stored",
                  extra=extra).validated()
        # Only stored values go into the id; never the info field or a hash of it.
        key = "|".join((self.source, str(self.ch.rx_hz), f.src, str(f.src_ssid), f.dest,
                        str(f.dest_ssid), e.start_utc.isoformat()))
        return replace(e, id=str(uuid.uuid5(_ID_NS, key)))

    def capture_timed(self, timed: Iterable[TimedFrame], start_utc: datetime) -> list[str]:
        """Log frames from `borg.packet.decode_samples_timed`; `start_utc` is the
        time of the first sample. Each frame is logged at the time its closing
        flag ended. Returns the ids of new entries."""
        if start_utc.tzinfo is None:
            raise ValueError("start_utc must be timezone-aware")
        ids = []
        for t in timed:
            eid = self.capture(t.frame, start_utc + timedelta(seconds=t.end_s))
            if eid is not None:
                ids.append(eid)
        return ids

    def capture(self, f: Frame, at_utc: datetime) -> str | None:
        """Log one decoded frame heard at `at_utc` (timezone-aware UTC)."""
        if at_utc.tzinfo is None:
            raise ValueError("at_utc must be timezone-aware")
        k = self._content_key(f)
        last = self._recent.get(k)
        if last is not None and timedelta(0) <= at_utc - last < self.window:
            self.stats.duplicates += 1
            return None
        e = self.entry_for(f, at_utc)
        if e is None:
            self.stats.non_callsign += 1
            return None
        self._recent[k] = at_utc
        for key, t in list(self._recent.items()):      # keep the window table small
            if at_utc - t >= self.window:
                del self._recent[key]
        try:
            self.log.get(e.id)
        except LogbookError:
            self.stats.logged += 1
            return self.log.add(e, by=self.by, reason="AX.25 frame decoded")
        self.stats.already_logged += 1
        return None
