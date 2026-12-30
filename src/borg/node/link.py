# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Host side of the node control, audio and OTA channel, ADR-0019 (#23). Stage A.

- Control, host -> node, UDP 47802, one signed text line:
      BORG/1C node=<id> nboot=<8 hex> hboot=<8 hex> snonce=<8 hex> seq=<n> cmd=<cmd>[ <args>] mac=<64 hex>
  A session opens with cmd=sub and snonce=00000000; the node answers, signed,
      BORG/1S node=<id> nboot=<8 hex> hboot=<8 hex> snonce=<8 hex> mac=<64 hex>
  and every later line and T datagram carries that node-drawn snonce (replay protection).
- Audio, both directions, binary (`pack_audio` / `unpack_audio`), 10 ms per datagram,
  16-byte truncated HMAC-SHA256.
- OTA file: app image || fixed 118-byte trailer (`build_ota` / `parse_ota`).

`NodeFinder` learns the node's address and boot id from verified telemetry (ADR-0015).
`NodeLink` drops into `borg.radio_tx.Transmitter` as `link` ("PTT K"/"PTT U"),
`NodeSink` as what `sink_factory()` returns, `NodeAudioSource` into the RX monitor's Hub.
Parsers and verifiers never raise on malformed input; they return None.

Safety is the node's: it releases PTT 1000 ms after the last `ptt_k`, after PTT_MAX_MS
in any case (185 s from firmware 0.6.8, 16 s before; the Transmitter ends first, after
VOICE_MAX_S), on Wi-Fi loss and on a new boot, and it plays `T` audio only while keyed.
Nothing here keys on its own; `ptt_k` goes out only when the Transmitter sends "PTT K".
"""
from __future__ import annotations

import array
import collections
import hashlib
import hmac
import os
import queue
import re
import socket
import struct
import threading
import time

from borg.node import telemetry

CONTROL_PORT = 47802
TELEMETRY_PORT = telemetry.PORT
MAX_CONTROL = 400
RATE = 48000
SAMPLES = 480                       # 10 ms per audio datagram
SUB_EVERY_S = 1.0
ALIVE_S = 6.0                       # heartbeat every 2 s: three missed ones = not alive
AUDIO_TIMEOUT_S = 3.0
MAX_GAP_PACKETS = 100               # at most 1 s of silence is filled per gap
SINK_LEAD_S = 0.04
SESSION_TIMEOUT_S = 3.0             # no 1S ack (and no R) for this long while subscribed: re-open
OPEN_GRACE_S = 2.0                  # a 1S this soon after our opening sub replaces the nonce

_NODE = re.compile(r"borg-[0-9a-f]{6}")
_HEX8 = re.compile(r"[0-9a-f]{8}")
_CMD = re.compile(r"[a-z_]{1,7}")
_ARGS = re.compile(r"[a-z]{1,8}=[0-9a-z]{1,64}( [a-z]{1,8}=[0-9a-z]{1,64}){0,7}")
_CONTROL = re.compile(r"BORG/1C node=(borg-[0-9a-f]{6}) nboot=([0-9a-f]{8}) hboot=([0-9a-f]{8}) "
                      r"snonce=([0-9a-f]{8}) seq=([1-9]\d{0,9}) cmd=([a-z_]{1,7})"
                      r"((?: [a-z]{1,8}=[0-9a-z]{1,64}){0,8}) mac=([0-9a-f]{64})")
_CLONE = re.compile(r"BORG/1X node=(borg-[0-9a-f]{6}) nboot=([0-9a-f]{8}) hboot=([0-9a-f]{8}) "
                    r"snonce=([0-9a-f]{8}) seq=([1-9]\d{0,9}) hex=((?:[0-9a-f]{2}){1,64}) mac=([0-9a-f]{64})")
_SESSION = re.compile(r"BORG/1S node=(borg-[0-9a-f]{6}) nboot=([0-9a-f]{8}) hboot=([0-9a-f]{8}) "
                      r"snonce=([0-9a-f]{8}) mac=([0-9a-f]{64})")

AUDIO_HEAD = struct.Struct("<2sccIIIHH")         # magic, type, version, nboot, snonce, seq, rate, n
AUDIO_MAC = 16
AUDIO_VERSION = 1

OTA_MAGIC = b"BORGSIG1"
OTA_BOARD_LEN = 32
OTA_SIG_MAX = 72
OTA_TRAILER = len(OTA_MAGIC) + OTA_BOARD_LEN + 4 + 2 + OTA_SIG_MAX     # 118


# ---- control ---------------------------------------------------------------------------

def control_line(key: bytes, node: str, nboot: str, hboot: int, snonce: int, seq: int, cmd: str,
                 args: str = "") -> str:
    """The signed control line. Raises ValueError on fields the node would refuse."""
    if not _NODE.fullmatch(node) or not _HEX8.fullmatch(nboot):
        raise ValueError("bad node id or nboot")
    if not 1 <= hboot <= 0xFFFFFFFF or not 0 <= snonce <= 0xFFFFFFFF or not 1 <= seq <= 0xFFFFFFFF:
        raise ValueError("bad hboot, snonce or seq")
    if not _CMD.fullmatch(cmd) or (args and not _ARGS.fullmatch(args)):
        raise ValueError("bad command or arguments")
    body = (f"BORG/1C node={node} nboot={nboot} hboot={hboot:08x} snonce={snonce:08x} seq={seq} cmd={cmd}"
            + (f" {args}" if args else ""))
    line = telemetry.sign(key, body)
    if len(line) > MAX_CONTROL:
        raise ValueError("control line longer than 400 bytes")
    return line


def _ascii(datagram, limit):
    if not isinstance(datagram, (bytes, bytearray)) or len(datagram) > limit:
        return None
    try:
        return bytes(datagram).decode("ascii")
    except UnicodeDecodeError:
        return None


def _mac_ok(key, text, mac_hex) -> bool:
    body = text[: text.rindex(" mac=")]
    return hmac.compare_digest(hmac.new(key, body.encode(), hashlib.sha256).hexdigest(), mac_hex)


def parse_control(key: bytes, datagram):
    """dict(node, nboot, hboot, snonce, seq, cmd, args) of a correctly signed line, else None."""
    text = _ascii(datagram, MAX_CONTROL)
    m = _CONTROL.fullmatch(text) if text is not None else None
    if not m or not _mac_ok(key, text, m.group(8)) or int(m.group(5)) > 0xFFFFFFFF:
        return None
    args = dict(kv.split("=", 1) for kv in m.group(7).split())
    return {"node": m.group(1), "nboot": m.group(2), "hboot": int(m.group(3), 16), "snonce": int(m.group(4), 16),
            "seq": int(m.group(5)), "cmd": m.group(6), "args": args}


def session_reply(key: bytes, node: str, nboot: str, hboot: int, snonce: int) -> str:
    """The node's signed answer to an opening sub (for tests and simulation)."""
    return telemetry.sign(key, f"BORG/1S node={node} nboot={nboot} hboot={hboot:08x} snonce={snonce:08x}")


def parse_clone(key: bytes, datagram):
    """dict(node, nboot, hboot, snonce, seq, data) of a correctly signed BORG/1X line (#6), else None."""
    text = _ascii(datagram, MAX_CONTROL)
    m = _CLONE.fullmatch(text) if text is not None else None
    if not m or not _mac_ok(key, text, m.group(7)):
        return None
    return {"node": m.group(1), "nboot": m.group(2), "hboot": int(m.group(3), 16), "snonce": int(m.group(4), 16),
            "seq": int(m.group(5)), "data": bytes.fromhex(m.group(6))}


def parse_session(key: bytes, datagram):
    """dict(node, nboot, hboot, snonce) of a correctly signed BORG/1S line, else None."""
    text = _ascii(datagram, MAX_CONTROL)
    m = _SESSION.fullmatch(text) if text is not None else None
    if not m or not _mac_ok(key, text, m.group(5)):
        return None
    return {"node": m.group(1), "nboot": m.group(2), "hboot": int(m.group(3), 16), "snonce": int(m.group(4), 16)}


class ControlAcceptor:
    """Reference model of the node's rule (ADR-0019, firmware netctl.c), for tests and simulation.

    snonce=0 opens a session: only a bare cmd=sub, never while keyed or during OTA; the
    node draws a fresh non-zero nonce and answers `reply`. Every other line needs the
    session's hboot and snonce and a newer seq. One session; a new one replaces the old."""

    def __init__(self, key: bytes, node: str, nboot: str, rand=None):
        self.key, self.node, self.nboot = key, node, nboot
        self.rand = rand or (lambda: int.from_bytes(os.urandom(4), "big"))
        self.hboot, self.snonce, self.last_seq = 0, 0, 0
        self.keyed = self.ota = False
        self.reply = None

    def accept(self, datagram):
        self.reply = None
        m = parse_control(self.key, datagram)
        if m is None or m["node"] != self.node or m["nboot"] != self.nboot or m["hboot"] == 0:
            return None
        if m["snonce"] == 0:
            if m["cmd"] != "sub" or m["args"] or self.keyed or self.ota:
                return None
            nonce = 0
            while nonce == 0:
                nonce = self.rand() & 0xFFFFFFFF
            self.hboot, self.snonce, self.last_seq = m["hboot"], nonce, 0
            self.reply = session_reply(self.key, self.node, self.nboot, m["hboot"], nonce)
            return m
        if m["snonce"] != self.snonce or m["hboot"] != self.hboot or m["seq"] <= self.last_seq:
            return None
        self.last_seq = m["seq"]
        if m["cmd"] == "sub" and not m["args"]:
            # firmware 0.6.2: every sub in the session is acked with the same signed 1S
            self.reply = session_reply(self.key, self.node, self.nboot, self.hboot, self.snonce)
        elif m["cmd"] == "ptt_k" and not m["args"]:
            if not self.ota:
                self.keyed = True
        elif m["cmd"] == "ptt_u" and not m["args"]:
            self.keyed = False
        elif m["cmd"] == "ota" and not self.keyed and not self.ota:
            self.ota = True
        return m


# ---- audio -----------------------------------------------------------------------------

def pack_audio(key: bytes, typ: str, nboot: int, snonce: int, seq: int, pcm: bytes, rate: int = RATE) -> bytes:
    """One audio datagram; pcm is mono S16LE, 1..480 samples."""
    n = len(pcm) // 2
    if typ not in ("R", "T") or len(pcm) % 2 or not 1 <= n <= SAMPLES:
        raise ValueError("audio type R/T and 1..480 samples")
    head = AUDIO_HEAD.pack(b"BA", typ.encode(), bytes([AUDIO_VERSION]), nboot, snonce, seq, rate, n)
    body = head + bytes(pcm)
    return body + hmac.new(key, body, hashlib.sha256).digest()[:AUDIO_MAC]


def unpack_audio(key: bytes, data):
    """dict(type, nboot, snonce, seq, rate, pcm) of a well-formed, correctly signed datagram, else None."""
    try:
        if not isinstance(data, (bytes, bytearray)) or len(data) < AUDIO_HEAD.size + 2 + AUDIO_MAC:
            return None
        data = bytes(data)
        magic, typ, ver, nboot, snonce, seq, rate, n = AUDIO_HEAD.unpack_from(data)
        if magic != b"BA" or typ not in (b"R", b"T") or ver[0] != AUDIO_VERSION or not 1 <= n <= SAMPLES:
            return None
        end = AUDIO_HEAD.size + 2 * n
        if len(data) != end + AUDIO_MAC:
            return None
        good = hmac.new(key, data[:end], hashlib.sha256).digest()[:AUDIO_MAC]
        if not hmac.compare_digest(good, data[end:]):
            return None
        return {"type": typ.decode(), "nboot": nboot, "snonce": snonce, "seq": seq, "rate": rate,
                "pcm": data[AUDIO_HEAD.size:end]}
    except (struct.error, TypeError, ValueError):
        return None


def stereo_to_mono(pcm: bytes) -> bytes:
    s = array.array("h")
    s.frombytes(pcm[: len(pcm) // 4 * 4])
    m = array.array("h", ((a + b) >> 1 for a, b in zip(s[0::2], s[1::2])))
    return m.tobytes()


# ---- discovery -------------------------------------------------------------------------

class NodeFinder:
    """Address and current boot id of one node, from verified telemetry (UDP 47801).

    `feed()` takes one datagram and its source address; `start()` listens on a socket.
    A new boot id replaces the old one at once (the node released PTT on reboot)."""

    def __init__(self, key: bytes, node: str, clock=time.monotonic):
        if not _NODE.fullmatch(node):
            raise ValueError("node id must look like borg-xxxxxx")
        self.node, self.clock = node, clock
        self.rx = telemetry.Receiver(key)
        self.addr = None
        self.nboot = None
        self.boots = 0
        self.log = collections.deque(maxlen=50)    # (unix time, payload) of non-heartbeat lines; read with log_lines()
        self.last_seen = None
        self.ptt_on = None
        self.clone_ons = 0                         # "BORG CLONE state=on" lines seen (#6)
        self.clone_offs = 0
        self.clone_counts = None                   # (tx_bytes, rx_bytes) of the last "state=off" line
        self.hb_n = None                           # n of the last "BORG HB" line (console check, #23)
        self._cond = threading.Condition()
        self._sock = None

    def feed(self, datagram: bytes, addr) -> bool:
        msg = self.rx.accept(datagram)
        if msg is None or msg["node"] != self.node:
            return False
        with self._cond:
            if msg["boot"] != self.nboot:
                self.nboot, self.boots, self.ptt_on = msg["boot"], self.boots + 1, False
            self.addr = addr[0]
            self.last_seen = self.clock()
            p = msg["payload"]
            if not p.startswith("BORG HB "):
                self.log.append((time.time(), p[:200]))   # the page shows these (#6); under _cond
            elif (m := re.match(r"BORG HB n=(\d+) ", p)):
                self.hb_n = int(m[1])
            if p.startswith("BORG PTT on"):
                self.ptt_on = True
            elif p.startswith("BORG PTT off"):
                self.ptt_on = False
            elif p.startswith("BORG CLONE state=on"):
                self.clone_ons += 1
            elif p.startswith("BORG CLONE state=off"):
                self.clone_offs += 1
                m = re.search(r"tx_bytes=(\d+) rx_bytes=(\d+)", p)
                self.clone_counts = (int(m[1]), int(m[2])) if m else None
            self._cond.notify_all()
        return True

    def note(self, text: str):
        """A host line for the page's node log (clone steps)."""
        with self._cond:
            self.log.append((time.time(), text[:400]))

    def wait_count(self, attr: str, above: int, timeout: float) -> bool:
        """True once the counter attr (clone_ons, clone_offs) is above `above`, within timeout."""
        end = time.monotonic() + timeout
        with self._cond:
            while getattr(self, attr) <= above:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
            return True

    def log_lines(self) -> list:
        with self._cond:
            return list(self.log)

    def current(self):
        """(ip, nboot) of the node, or None if never seen."""
        with self._cond:
            return None if self.nboot is None else (self.addr, self.nboot)

    @property
    def alive(self) -> bool:
        with self._cond:
            return self.last_seen is not None and self.clock() - self.last_seen <= ALIVE_S

    def wait(self, timeout: float, newer_than: str | None = None):
        """Block until the node is known (and, with newer_than, on another boot); (ip, nboot) or None."""
        end = time.monotonic() + timeout
        with self._cond:
            while self.nboot is None or (newer_than is not None and self.nboot == newer_than):
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)
            return (self.addr, self.nboot)

    def start(self, bind=("", TELEMETRY_PORT)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(bind)
        s.settimeout(0.5)
        self._sock = s
        threading.Thread(target=self._listen, daemon=True).start()
        return self

    def _listen(self):
        s = self._sock
        while self._sock is s:
            try:
                data, addr = s.recvfrom(telemetry.MAX_DATAGRAM + 1)
            except socket.timeout:
                continue
            except OSError:
                return
            self.feed(data, addr)

    def close(self):
        s, self._sock = self._sock, None
        if s is not None:
            s.close()


# ---- the link --------------------------------------------------------------------------

CLONE_CONFIRM_S = 1.0      # wait for the node's clone state line (#6)


class NodeLink:
    """One UDP socket to the node: signed control lines out, 1S and R audio in, T audio out.

    Opens a session (sub with snonce 0) until the node's signed 1S arrives, then signs every
    line and T datagram with that snonce. While subscribed, a sub goes out every SUB_EVERY_S and
    the node (firmware 0.6.2 and later) acks each with the same signed 1S. The session is dropped
    and opened again on a new boot of the node, or when neither an ack nor R audio came for
    SESSION_TIMEOUT_S (the node dropped the session, e.g. after a short Wi-Fi loss; review of
    #203). With a sound card or without, a live session of a 0.6.2 node is never re-opened;
    a node with 0.6.1 or older does not ack, so without R audio it is re-opened every 3 s.
    `send("PTT K")`/`send("PTT U")` as the Transmitter expects. "PTT K" without a session
    raises OSError (the Transmitter aborts); "PTT U" without a session is a no-op, because the
    node accepts nothing from us then and its 1000 ms watchdog releases."""

    def __init__(self, key: bytes, finder: NodeFinder, want_audio: bool = True,
                 control_port: int = CONTROL_PORT, bind=("", 0), hboot: int | None = None,
                 clock=time.monotonic, auto: bool = True):
        """auto=False: no background session keeping; the caller calls tick() (tests)."""
        if len(key) != 32:
            raise ValueError("node key must have 32 bytes")
        self.key, self.finder, self.control_port, self.clock = key, finder, control_port, clock
        while hboot is None or hboot == 0:
            hboot = int.from_bytes(os.urandom(4), "big")
        self.hboot = hboot
        self.want_audio = want_audio
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(bind)
        self.sock.settimeout(0.5)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self.snonce = None                      # node-drawn nonce of the current session
        self._s_nboot = None                    # boot the session belongs to
        self._opened_at = None                  # when the last opening sub went out
        self._last_rx = 0.0                     # last valid 1S (opening or ack) or R
        self.acks = 0
        self._dropped = []                      # nonces of sessions this link dropped
        self._seq = 0
        self._t_seq = 0
        self._r_last = 0
        self.sessions = 0
        self.audio = queue.Queue(maxsize=300)   # ((nboot, snonce), seq, pcm), ~3 s
        self.clone_rx = queue.Queue(maxsize=2000)  # radio bytes in clone mode (#6)
        self.clone_sent = 0                        # bytes handed to cl_tx since the last clone_on
        self.clone_gaps = 0                        # BORG/1X datagrams missing by seq (UDP loss, #246)
        self._x_last = 0
        self.rejected = 0
        self.audio_drops = 0
        self.closed = False
        self._wake = threading.Event()
        threading.Thread(target=self._receive, daemon=True).start()
        if auto:
            threading.Thread(target=self._keep_session, daemon=True).start()

    @property
    def alive(self) -> bool:
        return not self.closed and self.finder.alive and self.snonce is not None

    @property
    def ptt_confirmed(self):
        return self.finder.ptt_on

    def _target(self):
        cur = self.finder.current()
        if cur is None:
            raise OSError(f"node {self.finder.node} not known yet (no telemetry)")
        return cur

    def _session(self):
        """(ip, nboot, snonce) of the current session; OSError without one."""
        ip, nboot = self._target()
        with self._lock:
            if self.snonce is not None and self._s_nboot != nboot:
                self._drop_locked()             # the node rebooted: its session is gone
            if self.snonce is None:
                raise OSError(f"no session with {self.finder.node} yet")
            return ip, nboot, self.snonce

    def _drop_locked(self):
        if self.snonce is not None:
            self._dropped.append(self.snonce)     # a late ack of it must never re-open it
            del self._dropped[:-8]
        self.snonce, self._s_nboot, self._seq, self._t_seq, self._r_last = None, None, 0, 0, 0
        self._x_last = 0                        # BORG/1X seq restarts with the node's boot (#6)
        self._wake.set()

    def drop_session(self):
        with self._lock:
            self._drop_locked()

    def wait_session(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        with self._cond:
            while self.snonce is None:
                left = end - time.monotonic()
                if left <= 0 or self.closed:
                    return False
                self._cond.wait(min(left, 0.5))
            return True

    def open_session(self):
        """Send one opening sub (snonce 0). OSError if the node is unknown."""
        ip, nboot = self._target()
        line = control_line(self.key, self.finder.node, nboot, self.hboot, 0, 1, "sub")
        with self._lock:
            self._opened_at = self.clock()
            self.sock.sendto(line.encode(), (ip, self.control_port))

    def command(self, cmd: str, args: str = "") -> int:
        """Sign and send one control line in the session; returns its seq. OSError without a session."""
        if self.closed:
            raise OSError("node link closed")
        ip, nboot, snonce = self._session()
        with self._lock:
            if self.snonce != snonce:
                raise OSError("session changed")
            self._seq += 1
            line = control_line(self.key, self.finder.node, nboot, self.hboot, snonce, self._seq, cmd, args)
            self.sock.sendto(line.encode(), (ip, self.control_port))
            return self._seq

    def send(self, line: str):
        if line == "PTT K":
            self.command("ptt_k")
        elif line == "PTT U":
            if self.closed:
                return
            try:
                self._session()
            except OSError:
                return
            self.command("ptt_u")
        else:
            raise ValueError(f"no network command for {line!r}")

    def send_audio(self, pcm_mono: bytes):
        """One T datagram (1..480 mono samples)."""
        ip, nboot, snonce = self._session()
        with self._lock:
            self._t_seq += 1
            pkt = pack_audio(self.key, "T", int(nboot, 16), snonce, self._t_seq, pcm_mono)
            self.sock.sendto(pkt, (ip, self.control_port))

    def accept_session(self, data: bytes, addr) -> bool:
        """A signed 1S for our hboot from the node's address: take its snonce (new session)."""
        m = parse_session(self.key, data)
        cur = self.finder.current()
        if (m is None or cur is None or addr[0] != cur[0] or m["node"] != self.finder.node
                or m["nboot"] != cur[1] or m["hboot"] != self.hboot or m["snonce"] == 0):
            self.rejected += 1
            return False
        with self._cond:
            now = self.clock()
            if self.snonce is not None and m["snonce"] == self.snonce:
                self._last_rx = now           # ack of a sub in this session: it is alive
                self.acks += 1
                return True
            awaiting = self.snonce is None
            fresh = self._opened_at is not None and now - self._opened_at <= OPEN_GRACE_S
            if not (awaiting or fresh) or m["snonce"] in self._dropped:
                self.rejected += 1
                return False
            self.snonce, self._s_nboot = m["snonce"], m["nboot"]
            self._seq, self._t_seq, self._r_last, self._x_last = 0, 0, 0, 0
            self._last_rx = now
            self.sessions += 1
            self._cond.notify_all()
        return True

    def accept_clone(self, data: bytes, addr) -> bool:
        """Radio bytes from clone mode: our session, the node's address, seq newer (#6)."""
        m = parse_clone(self.key, data)
        cur = self.finder.current()
        with self._lock:
            ok = (m is not None and cur is not None and addr[0] == cur[0] and m["node"] == self.finder.node
                  and m["nboot"] == cur[1] and m["hboot"] == self.hboot and self.snonce is not None
                  and m["snonce"] == self.snonce and m["seq"] > self._x_last)
            if not ok:
                self.rejected += 1
                return False
            if self._x_last:
                self.clone_gaps += m["seq"] - self._x_last - 1   # lost on the way: their bytes are gone
            self._x_last = m["seq"]
        for b in m["data"]:
            try:
                self.clone_rx.put_nowait(b)
            except queue.Full:
                break
        return True

    def clone_on(self, confirm_s: float = CLONE_CONFIRM_S, tries: int = 3) -> bool:
        """Clone mode at the node (#6): the PTT pin becomes UART TX, PTT locked. Writes nothing yet.

        The node drops cl_tx bytes while clone mode is not on, and control datagrams are not
        acknowledged. So cl_on is sent until the node's "BORG CLONE state=on" line is seen (a
        repeated cl_on is ignored by a node already in clone mode). False: not confirmed."""
        while not self.clone_rx.empty():
            self.clone_rx.get_nowait()
        self.clone_sent = 0
        for _ in range(tries):
            seen = self.finder.clone_ons
            self.command("cl_on")
            if self.finder.wait_count("clone_ons", seen, confirm_s):
                return True
        return False

    def clone_off(self, confirm_s: float = CLONE_CONFIRM_S):
        """Ends clone mode; (tx_bytes, rx_bytes) the node reports for this session, or None."""
        seen = self.finder.clone_offs
        self.command("cl_off")
        if self.finder.wait_count("clone_offs", seen, confirm_s):
            return self.finder.clone_counts
        return None

    def clone_write(self, data: bytes, gap_ms: int = 0):
        """Bytes to the radio's data input, in pieces of 32; gap_ms between single bytes."""
        if not 0 <= gap_ms <= 50:
            raise ValueError("gap_ms 0..50")
        for i in range(0, len(data), 32):
            self.command("cl_tx", f"gap={gap_ms} hex={data[i:i + 32].hex()}")
            self.clone_sent += len(data[i:i + 32])

    def clone_read(self, n: int, timeout: float) -> bytes:
        """Up to n radio bytes, waiting at most timeout in total."""
        out, end = bytearray(), time.monotonic() + timeout
        while len(out) < n:
            left = end - time.monotonic()
            if left <= 0:
                break
            try:
                out.append(self.clone_rx.get(timeout=left))
            except queue.Empty:
                break
        return bytes(out)

    def accept_audio(self, data: bytes, addr) -> bool:
        """Checks an R datagram: sender, MAC, boot, session nonce, rate, seq newer. Queues it."""
        m = unpack_audio(self.key, data)
        cur = self.finder.current()
        with self._lock:
            ok = (m is not None and cur is not None and m["type"] == "R" and addr[0] == cur[0]
                  and self.snonce is not None and self._s_nboot == cur[1]
                  and m["nboot"] == int(cur[1], 16) and m["snonce"] == self.snonce and m["rate"] == RATE
                  and m["seq"] > self._r_last)
            if not ok:
                self.rejected += 1
                return False
            self._r_last = m["seq"]
            self._last_rx = self.clock()
        try:
            self.audio.put_nowait(((m["nboot"], m["snonce"]), m["seq"], m["pcm"]))
        except queue.Full:
            self.audio_drops += 1
        return True

    def _receive(self):
        while not self.closed:
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            if data.startswith(b"BORG/1S "):
                self.accept_session(data, addr)
            elif data.startswith(b"BORG/1X "):
                self.accept_clone(data, addr)
            else:
                self.accept_audio(data, addr)

    def tick(self):
        """One step of session keeping (the background thread calls it every SUB_EVERY_S)."""
        cur = self.finder.current()
        if cur is None:
            return
        with self._lock:
            if self.snonce is not None and self._s_nboot != cur[1]:
                self._drop_locked()
            elif (self.snonce is not None and self.want_audio
                  and self.clock() - self._last_rx > SESSION_TIMEOUT_S):
                # Release first with the old session (harmless if the node already dropped it).
                try:
                    self._seq += 1
                    line = control_line(self.key, self.finder.node, cur[1], self.hboot, self.snonce,
                                        self._seq, "ptt_u")
                    self.sock.sendto(line.encode(), (cur[0], self.control_port))
                except OSError:
                    pass
                self._drop_locked()
            has = self.snonce is not None
        try:
            if not has:
                self.open_session()
            elif self.want_audio:
                self.command("sub")
        except OSError:
            pass

    def _keep_session(self):
        while not self.closed:
            self.tick()
            self._wake.wait(SUB_EVERY_S)
            self._wake.clear()

    def close(self):
        if self.closed:
            return
        try:
            self.send("PTT U")
        except OSError:
            pass
        self.closed = True
        self._wake.set()
        self.sock.close()


class NodeAudioSource:
    """Hub source: read() returns 48 kHz mono S16LE from R datagrams; gaps become silence.

    OSError after AUDIO_TIMEOUT_S without a datagram, so the monitor reports a lost node."""

    def __init__(self, link: NodeLink, timeout: float = AUDIO_TIMEOUT_S, owns_link: bool = True):
        self.link, self.timeout, self.owns_link = link, timeout, owns_link
        self._last = None                       # ((nboot, snonce), seq)
        self.gaps = 0

    def read(self) -> bytes:
        try:
            stream, seq, pcm = self.link.audio.get(timeout=self.timeout)
        except queue.Empty:
            raise OSError(f"no audio from {self.link.finder.node} for {self.timeout:g} s") from None
        fill = b""
        if self._last is not None and self._last[0] == stream and seq > self._last[1] + 1:
            missing = min(seq - self._last[1] - 1, MAX_GAP_PACKETS)
            self.gaps += 1
            fill = bytes(missing * SAMPLES * 2)
        self._last = (stream, seq)
        return fill + pcm

    @property
    def overruns(self):                     # the Hub's status field: datagrams lost to a full queue
        return self.link.audio_drops

    def close(self):
        # owns_link=False (rx_monitor --reconnect): the next source reuses the same live link
        if self.owns_link:
            self.link.close()


class NodeSink:
    """What Transmitter.sink_factory() returns: write(48 kHz stereo S16LE) -> T datagrams.

    Paces itself to real time: at most SINK_LEAD_S of audio ahead of the clock."""

    def __init__(self, link: NodeLink, clock=time.monotonic, sleep=time.sleep, lead: float = SINK_LEAD_S):
        link._session()                         # OSError now without a session
        self.link, self.clock, self.sleep, self.lead = link, clock, sleep, lead
        self._buf = b""
        self._t0 = None
        self._sent = 0                          # samples since _t0

    def write(self, pcm: bytes):
        self._buf += stereo_to_mono(pcm)
        while len(self._buf) >= SAMPLES * 2:
            chunk, self._buf = self._buf[: SAMPLES * 2], self._buf[SAMPLES * 2:]
            self._send(chunk)

    def _send(self, chunk: bytes):
        now = self.clock()
        if self._t0 is None or now - self._t0 > self._sent / RATE + 0.2:
            self._t0, self._sent = now, 0          # first packet, or fell behind: restart, no burst
        ahead = self._sent / RATE - (now - self._t0)
        if ahead > self.lead:
            self.sleep(ahead - self.lead)
        self.link.send_audio(chunk)
        self._sent += len(chunk) // 2

    def close(self):
        if self._buf:
            chunk, self._buf = self._buf, b""
            try:
                self._send(chunk)
            except OSError:
                pass


def sink_factory(link: NodeLink):
    return lambda: NodeSink(link)


# ---- OTA file --------------------------------------------------------------------------

def _board_field(board: str) -> bytes:
    b = board.encode("ascii")
    if not 1 <= len(b) <= OTA_BOARD_LEN or b"\0" in b:
        raise ValueError("board profile id must have 1..32 ASCII characters")
    return b.ljust(OTA_BOARD_LEN, b"\0")


def ota_signed_bytes(app: bytes, board: str) -> bytes:
    """What the ECDSA signature covers: app || board field || u32 LE length."""
    return bytes(app) + _board_field(board) + struct.pack("<I", len(app))


def build_ota(app: bytes, board: str, private_key) -> bytes:
    """app || 118-byte trailer; private_key is a cryptography EllipticCurvePrivateKey (P-256)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    if not isinstance(private_key, ec.EllipticCurvePrivateKey) or private_key.curve.name != "secp256r1":
        raise ValueError("signing key must be ECDSA P-256")
    if not app or len(app) > 0xFFFFFFFF:
        raise ValueError("empty or oversized app image")
    sig = private_key.sign(ota_signed_bytes(app, board), ec.ECDSA(hashes.SHA256()))
    if not 1 <= len(sig) <= OTA_SIG_MAX:
        raise ValueError("unexpected signature length")
    trailer = OTA_MAGIC + _board_field(board) + struct.pack("<IH", len(app), len(sig)) + sig.ljust(OTA_SIG_MAX, b"\0")
    assert len(trailer) == OTA_TRAILER
    return bytes(app) + trailer


def parse_ota(blob):
    """dict(app, board, signature) of a well-formed OTA file, else None (signature not checked)."""
    try:
        blob = bytes(blob)
        if len(blob) <= OTA_TRAILER:
            return None
        app, t = blob[:-OTA_TRAILER], blob[-OTA_TRAILER:]
        if t[:8] != OTA_MAGIC:
            return None
        board_raw = t[8:8 + OTA_BOARD_LEN]
        length, siglen = struct.unpack_from("<IH", t, 8 + OTA_BOARD_LEN)
        sig_area = t[8 + OTA_BOARD_LEN + 6:]
        if length != len(app) or not 1 <= siglen <= OTA_SIG_MAX or any(sig_area[siglen:]):
            return None
        board = board_raw.rstrip(b"\0")
        if not board or b"\0" in board:
            return None
        return {"app": app, "board": board.decode("ascii"), "signature": sig_area[:siglen]}
    except (struct.error, TypeError, ValueError, UnicodeDecodeError):
        return None


def verify_ota(blob, public_key, board: str) -> bool:
    """The node's check minus esp_ota_end: layout, board id, ECDSA P-256 signature."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    p = parse_ota(blob)
    if p is None or p["board"] != board:
        return False
    try:
        public_key.verify(p["signature"], ota_signed_bytes(p["app"], p["board"]), ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True
