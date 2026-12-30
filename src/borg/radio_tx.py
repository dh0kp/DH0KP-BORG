# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Operator-keyed transmitter for the RX/TX monitor (#30, K1 adapter V1.1).

Operator decision 2026-12-26 (#30): "every press = GO". Only an operator's
press on the page keys: voice, or the 1750 Hz tone, for as long as its button is
held (the page sends the tone as audio, operator 2026-12-29, #23); the fixed tone
burst of /tx/tone stays for the API. Nothing here keys on its own.

Safety, in layers:
- **Firmware** (firmware/borg-node): GPIO27 open-drain, released at boot and
  reset; releases after 1 s without "PTT K" and after 185 s in any case (0.6.8);
  from 0.6.12 a watchdog release stays locked until "PTT U", so a late "PTT K"
  after a network gap never keys again (#23). A keepalive later than
  KEEPALIVE_GAP_S is counted (status k_gaps) and logged as a host stall.
- **Here:** "PTT K" only while a transmission runs, every KEEPALIVE_S. Voice
  ends when the browser sends no audio for VOICE_SILENCE_S (tab closed, link
  lost, button released without a stop) and after VOICE_MAX_S; after the
  maximum the transmitter stays locked until the operator releases the button.
  Any error ends the transmission and sends "PTT U".
- **No signal:** NO_SIGNAL_S without a sample of SIGNAL_MIN ends voice too (operator
  2026-12-29, #23); the node does the same after 25 s (firmware 0.6.10).
- **Radio:** its own TOT, set by the operator on the radio: at most 180 s since
  2026-12-29 (ADR-0013 amendment, #23).
Not covered: a host failure that removes the ESP32's power (ADR-0013).
"""
from __future__ import annotations

import array
import collections
import math
import os
import sys
import termios
import threading
import time

RATE = 48000
CHUNK = 960                     # 20 ms
KEEPALIVE_S = 0.2
KEEPALIVE_GAP_S = 0.5            # a K this late means the host loop stalled (node watchdog 1 s)
KEYUP_S = 0.25                  # silence after keying, so the radio is on air before audio
TONE_HZ, TONE_S = 1750, 5.0
VOICE_SILENCE_S = 0.6
# Operator 2026-12-29 (#23): no signal for 20 s ends the transmission. Signal: a peak of at least
# SIGNAL_MIN (about -66 dBFS; below the quietest 1750 Hz level of the page, not measured against a
# real microphone). The node ends after 25 s without signal as a second stage (firmware 0.6.10).
NO_SIGNAL_S = 20.0
SIGNAL_MIN = 16
VOICE_MAX_S = 180.0             # operator 2026-12-29 (#23): at least 1 min; node ends at 185 s
LEVEL_MIN_DB, LEVEL_MAX_DB = -60.0, -6.0
MAX_QUEUE_S = 1.0
# Voice arrives as separate HTTP POSTs, which the browser and the threaded server may deliver out of
# order (#23, "Kauderwelsch" in the QSO): each chunk carries its number, and the host plays them in
# order. A chunk that is more than REORDER_MAX behind the newest is given up as lost.
REORDER_MAX = 4
SKIP_MEMO = 50       # remember at most this many numbers given up as lost (0.5 s); bounds memory and time
# Jitter buffer: playing starts (and starts again after running dry) only with this much queued, so
# network jitter does not cut the speech into pieces with silence between them.
PRIME_S = 0.12
# Operator 2026-12-30 (#23, review of #218): after the talk button is released, what is already
# buffered plays out for at most TAIL_S, so the last syllable is not cut; then PTT U. abort(), the
# maximum, the silence and no-signal ends and every error still release at once.
TAIL_S = 0.2


def has_signal(pcm: bytes) -> bool:
    """True if a mono S16 chunk has a sample of at least SIGNAL_MIN."""
    a = array.array("h", pcm[:len(pcm) // 2 * 2])
    return bool(a) and (max(a) >= SIGNAL_MIN or min(a) <= -SIGNAL_MIN)


def db_to_amp(db) -> float:
    db = min(LEVEL_MAX_DB, max(LEVEL_MIN_DB, float(db)))
    return 10 ** (db / 20)


class SerialLink:
    """The ESP32 console UART, raw 8N1 (115200, or 921600 from firmware 0.7.0), without pyserial."""

    BAUDS = {115200: termios.B115200, 921600: termios.B921600}

    def __init__(self, path: str, baud: int = 115200):
        if baud not in self.BAUDS:
            raise ValueError(f"baud {baud}: only {sorted(self.BAUDS)}")
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            import fcntl
            a = termios.tcgetattr(fd)
            a[0] = 0                                       # iflag
            a[1] = 0                                       # oflag
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            a[3] = 0                                       # lflag
            a[4] = a[5] = self.BAUDS[baud]
            a[6][termios.VMIN], a[6][termios.VTIME] = 0, 1
            termios.tcsetattr(fd, termios.TCSANOW, a)
            # DTR and RTS low: on the ESP32 boards they drive EN and IO0 (auto reset).
            fcntl.ioctl(fd, termios.TIOCMBIC, (termios.TIOCM_DTR | termios.TIOCM_RTS).to_bytes(4, "little"))
            os.set_blocking(fd, True)
        except OSError:
            os.close(fd)
            raise
        self.fd = fd
        self.path = path
        self.baud = baud
        self.lines = collections.deque(maxlen=50)
        self.alive = True
        self.ptt_confirmed = False
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    @classmethod
    def auto(cls, path: str, wait_s: float = 3.5, sleep=time.sleep, clock=time.monotonic, log=None):
        """ADR-0019 amendment 3: try 921 600 baud; without a line starting with "BORG " within
        wait_s, reopen at 115 200 for firmware before 0.7.0. The node prints a heartbeat every 2 s,
        so 3.5 s holds at least one with margin (review #230); a reset by the opening prints its
        boot lines too. If 115 200 stays silent as well, that is said, not hidden."""
        log = log or (lambda m: print(m, file=sys.stderr, flush=True))

        def heard(link):
            end = clock() + wait_s
            while clock() < end:
                if link.lines:
                    return True
                sleep(0.05)
            return bool(link.lines)
        link = cls(path, baud=921600)
        if heard(link):
            return link
        if not link.close():
            raise OSError(f"{path}: console reader did not stop; not reopened")
        link = cls(path, baud=115200)
        if not heard(link):
            log(f"SerialLink: {path}: no BORG line at 921600 or 115200 within {wait_s:g} s each; "
                "staying at 115200 (node off, wrong device or no firmware?)")
        return link

    def send(self, line: str):
        self.write_raw((line + "\n").encode())

    def close(self, timeout: float = 1.0):
        """Give the console back (a failed path check, review #229).

        Only the reader closes the fd, after its read returned (VTIME: within 0.1 s), so it never
        reads a later fd that got the same number. Writes refuse from now on."""
        with self._lock:
            self.alive = False
            self._closing.set()
        self._reader.join(timeout)
        return not self._reader.is_alive()

    def write_raw(self, data: bytes):
        """Bytes as they are (USB frames, ADR-0019 amendment 3); written whole, under the lock."""
        with self._lock:
            if self._closing.is_set():
                raise OSError("console closed")
            try:
                view = memoryview(data)
                while view:
                    n = os.write(self.fd, view)
                    view = view[n:]
            except OSError:
                self.alive = False
                raise

    def _read(self):
        buf = b""
        while True:
            if self._closing.is_set():
                with self._lock:          # no write is running on the fd any more
                    os.close(self.fd)
                return
            try:
                d = os.read(self.fd, 256)
            except OSError:
                self.alive = False            # device gone (USB unplugged): no new transmission starts
                return
            if not d:
                if not os.path.exists(self.path):
                    self.alive = False        # EOF after a hangup: the device node is gone
                    return
                time.sleep(0.05)              # VTIME timeout: do not spin
                continue
            buf += d
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                text = raw.decode("ascii", "replace").strip()
                if text.startswith("BORG PTT on"):
                    self.ptt_confirmed = True
                elif text.startswith("BORG PTT off") or text.startswith("BORG BOOT"):
                    self.ptt_confirmed = False
                if text.startswith("BORG"):
                    self.lines.append(text[:200])
            buf = buf[-1024:]


def tone(freq, seconds, amp, start=0):
    """Stereo S16 chunks of a sine, CHUNK frames each."""
    n_total = int(seconds * RATE)
    for off in range(0, n_total, CHUNK):
        a = array.array("h")
        for i in range(off, min(off + CHUNK, n_total)):
            v = int(32767 * amp * math.sin(2 * math.pi * freq * (i + start) / RATE))
            a.extend((v, v))
        yield a.tobytes()


def silence(seconds):
    return bytes(int(seconds * RATE) * 4)


def mono_to_stereo(pcm: bytes) -> bytes:
    m = array.array("h")
    m.frombytes(pcm[: len(pcm) // 2 * 2])
    s = array.array("h", bytes(len(m) * 4))
    s[0::2] = m
    s[1::2] = m
    return s.tobytes()


class Transmitter:
    """One transmission at a time: 'tone' or 'voice'. sink_factory() opens the playback device."""

    def __init__(self, link, sink_factory, clock=time.monotonic, log=None):
        self.link, self.sink_factory, self.clock = link, sink_factory, clock
        self._lock = threading.Lock()
        self.log = log or (lambda m: print(m, file=sys.stderr, flush=True))
        self.k_gaps, self.max_k_gap = 0, 0.0    # late keepalives (host stalls) of the last transmission
        self.reordered = self.late = self.lost = self.duplicates = self.underruns = self.unplayed = 0   # voice path, per transmission (#23)
        self._next_seq, self._pending = None, {}
        self._skipped = set()         # numbers given up as lost: only these can still arrive late
        self._drain_until = None              # set by stop(): play out the buffer until then
        self.mode = None              # None, "tone", "voice"
        self.locked = False           # display only; the real lock is _ended_press (a new press is needed)
        self.last_reason = None
        self.started = None
        self._audio = collections.deque()
        self._last_audio = 0.0
        self._last_signal = 0.0
        self._stop = threading.Event()
        self._ended_press = 0         # audio of a press that already ended never re-keys
        self._press = 0
        self.link.send("PTT U")

    @property
    def status(self):
        return {"mode": self.mode, "locked": self.locked, "last_end": self.last_reason,
                "seconds": None if self.started is None else round(self.clock() - self.started, 1),
                "ptt_confirmed": getattr(self.link, "ptt_confirmed", None),
                "link_alive": getattr(self.link, "alive", None),
                "path": getattr(self.link, "path", None),   # "usb" or "wifi" with --tx-usb (#23)
                "voice_max_s": VOICE_MAX_S, "tone_s": TONE_S, "no_signal_s": NO_SIGNAL_S,
                "k_gaps": self.k_gaps, "max_k_gap_s": round(self.max_k_gap, 2),
                "audio": {"reordered": self.reordered, "late": self.late, "lost": self.lost,
                          "duplicates": self.duplicates, "unplayed": self.unplayed,
                          "underruns": self.underruns}}

    def start_tone(self, level_db=-20.0) -> bool:
        with self._lock:
            if self.mode is not None or not getattr(self.link, "alive", True):
                return False
            self._begin("tone")
        threading.Thread(target=self._run, args=(db_to_amp(level_db),), daemon=True).start()
        return True

    def voice(self, pcm: bytes, press: int, seq: int | None = None) -> bool:
        """Audio from the held talk button (mono S16, RATE). Starts voice if idle.
        press numbers the button presses of the page; a late chunk of a released press is refused."""
        with self._lock:
            if self.mode == "tone" or press <= self._ended_press:
                return False
            if self.mode == "voice" and press != self._press:
                return False
            fresh = self.mode is None
            if fresh and not getattr(self.link, "alive", True):
                return False
            if fresh:
                self._begin("voice")
                self._press, self.locked = press, False
                self._next_seq, self._pending = (None if seq is None else 0), {}   # the page starts at 0
                self._skipped = set()
            self._last_audio = self.clock()
            if has_signal(pcm):
                self._last_signal = self._last_audio
            self._enqueue_locked(pcm, seq)
            while sum(map(len, self._audio)) > MAX_QUEUE_S * RATE * 4:   # bytes of stereo S16
                self._audio.popleft()
        if fresh:
            threading.Thread(target=self._run, args=(0.0,), daemon=True).start()
        return True

    def _enqueue_locked(self, pcm: bytes, seq):
        if seq is None or self._next_seq is None:          # an old page without numbers: arrival order
            self._audio.append(mono_to_stereo(pcm))
            return
        if seq in self._pending:
            self.duplicates += 1
            return
        if seq < self._next_seq:
            if seq in self._skipped:                        # given up as lost, then it came
                self._skipped.discard(seq)
                self.late += 1
            else:
                self.duplicates += 1                        # already played: a second copy
            return
        if seq != self._next_seq:
            self.reordered += 1
        self._pending[seq] = pcm
        if max(self._pending) - self._next_seq > REORDER_MAX:
            first = min(self._pending)
            self.lost += first - self._next_seq             # blocks given up, play on
            if first - self._next_seq <= SKIP_MEMO:          # a huge jump is never expanded into a set
                self._skipped.update(range(self._next_seq, first))
            self._skipped = {s for s in self._skipped if s >= first - SKIP_MEMO}
            self._next_seq = first
        while self._next_seq in self._pending:
            self._audio.append(mono_to_stereo(self._pending.pop(self._next_seq)))
            self._next_seq += 1

    def stop(self, press: int = 0, reason="operator"):
        """Button released: ends voice (not a running tone burst) and unlocks."""
        with self._lock:
            self._ended_press = max(self._ended_press, press)
            self.locked = False
            stale = 0 < press < self._press              # a late release of an earlier press
            if self.mode == "voice" and self._drain_until is None and not stale:
                for s in sorted(self._pending):              # what came behind a gap, in order
                    self._audio.append(mono_to_stereo(self._pending.pop(s)))
                self._drain_until = self.clock() + TAIL_S
                self.last_reason = reason

    def abort(self, reason="abort"):
        """Ends any transmission, also a tone burst."""
        with self._lock:
            if self.mode is not None:
                self._stop.set()
                self.last_reason = reason

    def _begin(self, mode):
        self.mode, self.started, self.last_reason = mode, self.clock(), None
        self.k_gaps, self.max_k_gap = 0, 0.0    # counted per transmission
        # audio counters too: the page then shows the current (or last) transmission (review #218)
        self.reordered = self.late = self.lost = self.duplicates = self.underruns = self.unplayed = 0
        self._stop.clear()
        self._drain_until = None
        self._audio.clear()
        self._last_audio = self._last_signal = self.clock()

    def _run(self, amp):
        sink = None
        reason = "end"
        try:
            sink = self.sink_factory()
            if self._stop.is_set() or self._drain_until is not None:   # released before keying: never key
                reason = None                # keep the operator's reason in the status
                return
            self.link.send("PTT K")
            last_k = self.clock()
            pre = iter([silence(CHUNK / RATE)] * int(KEYUP_S * RATE / CHUNK))
            primed = False
            src = tone(TONE_HZ, TONE_S, amp) if self.mode == "tone" else None
            while True:
                now = self.clock()
                if self._stop.is_set():
                    reason = None
                    break
                drain = self._drain_until
                if drain is not None:
                    with self._lock:
                        empty = not self._audio
                    if empty or now >= drain:            # buffer played out, or TAIL_S is up
                        reason = None
                        break
                if self.mode == "voice":
                    # Both ends need a new press: holding on, or audio arriving again after a
                    # network gap, never re-keys.
                    if now - self._last_audio > VOICE_SILENCE_S:
                        reason = "browser silent"
                    elif now - self.started > VOICE_MAX_S:
                        reason = "max"
                    elif now - self._last_signal > NO_SIGNAL_S:
                        reason = "no signal"
                    if reason in ("browser silent", "max", "no signal"):
                        with self._lock:
                            self.locked = True
                            self._ended_press = max(self._ended_press, self._press)
                        break
                if now - last_k >= KEEPALIVE_S:
                    gap = now - last_k
                    if gap > KEEPALIVE_GAP_S:
                        # the host itself was late: tells a host stall from Wi-Fi loss (#23)
                        self.k_gaps += 1
                        self.max_k_gap = max(self.max_k_gap, gap)
                        self.log(f"tx: keepalive {gap:.2f} s late (host stalled, not the network)")
                    self.link.send("PTT K")
                    last_k = now
                chunk = next(pre, None)
                if chunk is None:
                    if src is not None:
                        chunk = next(src, None)
                        if chunk is None:
                            reason = "tone done"
                            break
                    else:
                        with self._lock:
                            queued = sum(map(len, self._audio)) / 4 / RATE
                            if not primed and (queued >= PRIME_S or self._drain_until is not None):
                                primed = True
                            if primed and self._audio:
                                chunk = self._audio.popleft()
                            else:
                                if primed:
                                    self.underruns += 1     # ran dry: build the buffer again
                                primed = False
                                chunk = silence(CHUNK / RATE)
                sink.write(chunk)                 # paces the loop at real time
        except Exception as e:                    # noqa: BLE001 - any failure must unkey
            reason = f"error: {type(e).__name__}: {e}"
        finally:
            try:
                self.link.send("PTT U")
            except OSError as e:
                reason = f"{reason}; PTT U failed: {e}"
            if sink is not None:
                try:
                    sink.close()
                except OSError:
                    pass
            with self._lock:
                self.unplayed += len(self._pending)          # behind a gap at the end: never played
                self._pending = {}
                if reason is not None:
                    self.last_reason = reason
                self.mode, self.started = None, None
                self._audio.clear()
