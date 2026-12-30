# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Which path TX takes: USB console frames or Wi-Fi (ADR-0019 amendment 3, host selection, #23).

check_console() decides once at monitor start whether the node's console works at 921 600 baud,
and whether it really is the node the monitor talks to over Wi-Fi. PathLink then keys every
transmission over USB while that console is alive, else over Wi-Fi. It never changes the path
inside a transmission, and it sends every release on both paths."""

import re
import threading
import time

HB_RE = re.compile(r"BORG HB n=(\d+) ")
CHECK_S = 3.0        # the node prints a heartbeat every 2 s: one window sees at least one
RETRY_S = 5.0        # a second look after a boot that the opening caused, without reopening
HB_SLACK = 2         # console and Wi-Fi heartbeat numbers may differ by a line in flight


def _window(serial, finder, check_s, clock, sleep, boots, fresh):
    """(ok, reason) for one look at the console lines within check_s.

    The first look keeps the lines since opening (a BORG BOOT right after it counts);
    the second one starts empty, after the 5 s pause."""
    if fresh:
        serial.lines.clear()
    end = clock() + check_s
    while clock() < end:
        lines = list(serial.lines)
        if any(t.startswith("BORG BOOT") for t in lines) or finder.boots != boots:
            return False, "boot"
        for t in lines:
            m = HB_RE.match(t)
            if m and finder.hb_n is not None and abs(int(m[1]) - finder.hb_n) <= HB_SLACK:
                return True, f"heartbeat n={m[1]} matches the node over Wi-Fi"
        if not getattr(serial, "alive", True):
            return False, "console gone"
        sleep(0.1)
    if any(HB_RE.match(t) for t in serial.lines):
        return False, "heartbeat on the console does not match the node over Wi-Fi (another board?)"
    return False, f"no heartbeat on the console within {check_s:g} s (wrong rate or device?)"


def check_console(serial, finder, check_s=CHECK_S, retry_s=RETRY_S, clock=time.monotonic, sleep=time.sleep):
    """(ok, reason). Only at 921 600 baud; a check that saw a boot is repeated once after retry_s."""
    if getattr(serial, "baud", None) != 921600:
        return False, "console not at 921600 baud: frames need firmware 0.7.0 or later"
    ok, why = _window(serial, finder, check_s, clock, sleep, finder.boots, fresh=False)
    if ok or why != "boot":
        return ok, why
    sleep(retry_s)                     # the opening reset the node: look again on the same console
    ok, why = _window(serial, finder, check_s, clock, sleep, finder.boots, fresh=True)
    return ok, why if ok else f"after a boot at opening: {why}"


class PathLink:
    """The Transmitter's link: USB frames while the console is alive, else the Wi-Fi link.

    The path is fixed when a transmission begins (the sink opens, or the K that keys) and kept
    until its release. A release goes to both paths, so whichever keyed is released."""

    def __init__(self, wifi, usb=None):
        self.wifi, self.usb = wifi, usb
        self._active = None
        self._lock = threading.Lock()      # the send thread and abort() both use _active

    def _pick(self):
        return self.usb if self.usb is not None and self.usb.alive else self.wifi

    @property
    def path(self) -> str:
        cur = self._active or self._pick()
        return "usb" if cur is self.usb else "wifi"

    @property
    def alive(self):
        return (self._active or self._pick()).alive

    @property
    def ptt_confirmed(self):
        return getattr(self._active or self._pick(), "ptt_confirmed", None)

    def _fix(self):
        with self._lock:
            if self._active is None:
                self._active = self._pick()
            return self._active

    def _session(self):
        self._fix()._session()

    def send(self, line: str):
        if line == "PTT K":
            self._fix().send(line)
            return
        if line != "PTT U":
            raise ValueError(f"PathLink sends only PTT K and PTT U, not {line!r}")
        with self._lock:
            first = self._active or self._pick()
            self._active = None
        other = self.wifi if first is self.usb else self.usb
        try:
            first.send(line)
        finally:
            if other is not None:
                try:
                    other.send(line)      # release on every path (ADR-0019 amendment 3)
                except OSError:
                    pass                  # a path that is down cannot be keyed either

    def send_audio(self, pcm_mono: bytes):
        (self._active or self._pick()).send_audio(pcm_mono)
