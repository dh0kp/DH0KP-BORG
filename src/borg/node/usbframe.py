# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""TX audio frames over the node's USB console (ADR-0019 amendment 3, #23). Stage A, no hardware.

pack() builds host → node frames. FrameParser is the reference of the node's reader (LINE, TEXT,
FRAME, HUNT); the firmware follows it and tests/test_usbframe.py pins its behaviour. SeqGate is
the node's rule for sequence numbers. downsample_48k_to_16k() turns the page's 48 kHz voice into
the 16 kHz the frames carry.
"""
import array
import struct
import threading
import zlib

SYNC = b"\xa5\x5a"
VERSION = 1
TYPES = (b"T", b"K", b"U")
RATE = 16000
MAX_SAMPLES = 320                 # 20 ms at 16 kHz
IDLE_S = 0.020                    # silence that ends HUNT, and cuts a partial frame or line
LINE_MAX = 300                    # a longer text line is dropped whole (as the firmware does)
BAUD = 921600


def pack(typ: bytes, seq: int, pcm: bytes = b"") -> bytes:
    """One frame. typ T needs 1..320 samples of S16LE mono; K and U carry none."""
    if typ not in TYPES:
        raise ValueError("type T, K or U")
    if not 0 <= seq <= 0xFFFF:
        raise ValueError("seq is u16")
    n = len(pcm) // 2
    if len(pcm) % 2 or (typ == b"T" and not 1 <= n <= MAX_SAMPLES) or (typ != b"T" and n):
        raise ValueError("T: 1..320 samples; K and U: none")
    body = struct.pack("<B1sHH", VERSION, typ, seq, n) + pcm
    return SYNC + body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


class FrameParser:
    """The node's console reader. feed(data, now) -> list of events:
    ("text", str) for a text line, ("frame", typ, seq, pcm) for a good frame.
    Counters: crc_err, bad_frame, cut_frame, cut_line. In HUNT no text line is accepted."""

    def __init__(self):
        self.state, self.buf, self.last_byte, self.too_long = "LINE", bytearray(), None, False
        self.crc_err = self.bad_frame = self.cut_frame = self.cut_line = 0

    def _idle(self, now):
        if self.last_byte is not None and now - self.last_byte >= IDLE_S:
            if self.state == "FRAME":
                self.cut_frame += 1
            elif self.state == "TEXT":
                self.cut_line += 1
            if self.state in ("FRAME", "HUNT", "TEXT"):
                self.state, self.buf = "LINE", bytearray()

    def feed(self, data: bytes, now: float) -> list:
        """Bytes read at `now`. An empty read is the poll that finds the line quiet: only then is
        the 20 ms checked, as the firmware polls (a late poll that finds bytes is no gap)."""
        if not data:
            self._idle(now)
        out = []
        for b in data:
            self._byte(b, out)
        if data:
            self.last_byte = now
        return out

    def _hunt(self, out, start):
        """Drop to HUNT and search buf from `start` for the next sync."""
        rest = bytes(self.buf[start:])
        self.state, self.buf = "HUNT", bytearray()
        for b in rest:
            self._byte(b, out)

    def _byte(self, b, out):
        st = self.state
        if st == "LINE":
            if b == 0xA5:
                self.state, self.buf = "FRAME", bytearray([b])
            elif b != 0x0A:
                bad = b != 0x0D and not 0x20 <= b <= 0x7E
                self.state, self.buf, self.too_long = "TEXT", bytearray(b"" if b == 0x0D or bad else [b]), bad
            return
        if st == "TEXT":
            if b == 0x0A:
                if not self.too_long:
                    out.append(("text", self.buf.decode("ascii")))
                self.state, self.buf = "LINE", bytearray()
            elif b == 0x0D:
                pass
            elif not 0x20 <= b <= 0x7E:
                self.too_long = True                 # not printable ASCII (a NUL would cut C strcmp)
            elif len(self.buf) < LINE_MAX:
                self.buf.append(b)
            else:
                self.too_long = True
            return
        if st == "HUNT":
            if not self.buf:
                if b == 0xA5:
                    self.buf.append(b)
            elif b == 0x5A:
                self.state, self.buf = "FRAME", bytearray(SYNC)
            else:
                self.buf = bytearray([b]) if b == 0xA5 else bytearray()
            return
        # FRAME
        self.buf.append(b)
        k = len(self.buf)
        if k == 2 and b != 0x5A:
            self.bad_frame += 1
            return self._hunt(out, 1)
        if k == 8:
            ver, typ, _seq, n = struct.unpack_from("<B1sHH", self.buf, 2)
            if ver != VERSION or typ not in TYPES or (typ == b"T" and not 1 <= n <= MAX_SAMPLES) \
                    or (typ != b"T" and n):
                self.bad_frame += 1
                return self._hunt(out, 1)
        if k >= 8:
            n = struct.unpack_from("<H", self.buf, 6)[0]
            if k == 8 + 2 * n + 4:
                body = bytes(self.buf[2:8 + 2 * n])
                if struct.unpack_from("<I", self.buf, 8 + 2 * n)[0] != zlib.crc32(body) & 0xFFFFFFFF:
                    self.crc_err += 1
                    return self._hunt(out, 1)
                out.append(("frame", body[1:2], struct.unpack_from("<H", body, 2)[0], body[6:]))
                self.state, self.buf = "LINE", bytearray()


class SeqGate:
    """The node's seq rule: after a reset point the first frame is taken; then 1..32767 ahead."""

    def __init__(self):
        self.last, self.dups, self.late = None, 0, 0

    def reset(self):
        self.last = None

    def accept(self, seq: int) -> bool:
        if self.last is None:
            self.last = seq
            return True
        d = (seq - self.last) & 0xFFFF
        if d == 0:
            self.dups += 1
            return False
        if d >= 0x8000:
            self.late += 1
            return False
        self.last = seq
        return True


def downsample_48k_to_16k(pcm: bytes) -> bytes:
    """S16LE mono 48 kHz -> 16 kHz: mean of each 3 samples (a short box filter against aliasing)."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 6 * 6])
    out = array.array("h", ((a[i] + a[i + 1] + a[i + 2]) // 3 for i in range(0, len(a), 3)))
    return out.tobytes()


class UsbLink:
    """Transmitter link over the USB console in frame mode (firmware 0.7.0, 921600 baud).

    send("PTT K"/"PTT U") writes K and U frames, never text, so no command hides in audio;
    send_audio(48 kHz mono, as NodeSink hands it) writes T frames at 16 kHz. seq starts at 0
    with the first frame of each press (the K that keys) and counts every frame."""

    def __init__(self, serial):
        if getattr(serial, "baud", BAUD) != BAUD:
            raise ValueError("frames need the console at 921600 baud (firmware 0.7.0)")
        self.serial = serial
        self._lock = threading.Lock()
        self._seq = 0
        self._keyed = False
        self._rest = b""              # 48 kHz samples not yet a multiple of 3
        self._low = b""               # 16 kHz samples not yet a full 20 ms frame

    @property
    def alive(self):
        return getattr(self.serial, "alive", True)

    @property
    def ptt_confirmed(self):
        return getattr(self.serial, "ptt_confirmed", None)

    def _session(self):
        """NodeSink asks the Wi-Fi link for its session; the wire has none."""
        if not self.alive:
            raise OSError("USB console gone")

    def _frame(self, typ, pcm=b""):
        f = pack(typ, self._seq, pcm)
        self._seq = (self._seq + 1) & 0xFFFF
        self.serial.write_raw(f)

    def send(self, line: str):
        with self._lock:
            if line == "PTT K":
                if not self._keyed:
                    self._seq, self._rest, self._low = 0, b"", b""   # a new press starts at 0
                self._keyed = True
                self._frame(b"K")
            elif line == "PTT U":
                if self._keyed and self._low:
                    self._frame(b"T", self._low)            # the last few ms before the release
                self._low = b""
                self._frame(b"U")
                self._keyed = False
            else:
                raise ValueError(f"no frame for {line!r}")

    def send_audio(self, pcm_mono: bytes):
        with self._lock:
            if not self._keyed:
                return                                     # the node would drop it anyway
            data = self._rest + pcm_mono
            cut = len(data) // 6 * 6
            self._rest = data[cut:]
            self._low += downsample_48k_to_16k(data[:cut])
            while len(self._low) >= MAX_SAMPLES * 2:      # 20 ms frames: 50 a second
                chunk, self._low = self._low[:MAX_SAMPLES * 2], self._low[MAX_SAMPLES * 2:]
                self._frame(b"T", chunk)


def sink_factory(link: UsbLink):
    from borg.node.link import NodeSink                    # same pacing as over Wi-Fi
    return lambda: NodeSink(link)
