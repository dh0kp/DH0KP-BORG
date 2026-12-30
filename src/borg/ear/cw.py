# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CW (Morse) receive baseline (#20): audio tone -> marks and spaces -> characters.

A small, dependency-free decoder for audio as it comes out of the RX chain
(#9: PCM16 LE mono, 8 or 16 kHz). It is a baseline to test against, not a
replacement for Fldigi, which stays the reference candidate.

    dec = CwDecoder(16000)              # pitch estimated, or CwDecoder(16000, pitch_hz=700)
    for t, frame in frames:
        for ev in dec.feed(t, frame):   # events as they become certain
            ...
    events = dec.flush()

Steps:
1. Tone level every 5 ms over a 10 ms window with a Goertzel filter at the
   pitch; a key change counts once it held for two blocks in a row. Without a
   given pitch, each 0.5 s is searched over 300..1200 Hz (50 Hz steps) until
   one bin stands out clearly (TONAL x the median of the range); noise and
   silence give no pitch, and nothing is decoded until a tone was found; the
   0.5 s before the one that gave the pitch is decoded as well. Once
   set, the pitch stays: a second signal on another pitch is not followed.
2. Key state from the level with an adaptive threshold (between the tracked
   noise floor and peak) and hysteresis; marks and spaces as durations.
3. Unit (dot length) from two clusters of marks (dots, dashes) if their ratio
   is >= 2: first from the current group, else from earlier groups, else the
   default for 20 WPM. Unit = (dash - dot) / 2, which cancels the lengthening
   of marks by the level window. Mark < 2 units: dot, else dash. Space < 2
   units: inside a character; longer spaces are between characters or words.
4. Characters via the code table of borg.academy.morse; a code that is not in
   it gives "*" with known=False. Nothing is guessed or completed.

A mark longer than `carrier_s` (default 1 s) on the decoder's pitch is no
Morse element: it is reported as a `carrier` event and never turned into
characters. A bare tone is not an identification. Only the decoder's own
pitch is watched: a 1750 Hz tone call is seen as a carrier only by a decoder
set to 1750 Hz (`pitch_hz` in the event is that set pitch, not a measurement).

Events (dicts): {"kind": "char", "t", "text", "code", "known", "wpm", "snr_db"},
{"kind": "word_gap", "t"}, {"kind": "pause", "t", "forced", "word_gap"},
{"kind": "carrier", "t", "duration_s", "pitch_hz"}.
`t` is the time of the start of the character in the caller's clock.
Characters are emitted in groups: after a pause of `pause_s` (default 2 s), a
carrier, the next word gap after MAX_GROUP marks and spaces (the next gap
between characters after twice that), or flush(); only then are the unit and
the gap clusters known well enough. Gaps between characters and between
words are told apart by two clusters, so Farnsworth spacing works; with one
cluster the standard 5 units apply (a single Farnsworth word then comes out
letter by letter). A `{"kind": "pause", "t", "forced", "word_gap"}` event ends each group:
forced is True when it was closed for MAX_GROUP and not after a real pause,
word_gap is False when that happened at a gap between characters (inside a
word; text_of() then adds no space).

A mark only counts if the pitch also stands out against bins 200 and 400 Hz
to either side (NARROW_ON, 6 dB), so broadband noise such as a squelch tail
or static is not keyed; marks under MIN_MARK_S (12 ms) are dropped as glitches.
`snr_db` is peak over noise floor in the filter band at the last block with
the key down before the group closed, given for every character of the group;
not a calibrated receiver SNR.

Known limits: a decoder that starts in the middle of a tone takes that level
as its first noise floor and needs some time with the key up before it
decodes (characters may be missing or cut at the start). A carrier is
reported when it ends; a carrier that never ends is never reported. `t` must
grow with the samples: a jump back or lost frames give wrong durations.

Speech is not told apart from Morse here: voice energy on the pitch can give
characters. Do not feed it voice channels without a check of its own;
borg.ear.segclass classes a whole segment, and tools/rx_monitor.py drops the
text of every segment that is not tonal_keyed.

RX only. No device, no storage, no transmission.
"""
from __future__ import annotations

import math
import sys
from array import array

from borg.academy.morse import MorseError, decode as _decode_code

DECODER_VERSION = "1"              # bump when the output of a given input changes
RATES = (8000, 16000)
BLOCK_S = 0.005
DEFAULT_UNIT_S = 1.2 / 20          # 20 WPM until dots and dashes were both seen
PITCH_RANGE = (300, 1200, 50)
NARROW_ON = 4.0                    # tone vs. mean of the side bins to key down
NARROW_HOLD = 2.0                  # ... and to stay down
SIDE_HZ = (-400, -200, 200, 400)
MIN_MARK_S = 0.012                 # shorter marks are glitches, not elements
MASK_GAP_S = 0.04                  # a mark this soon after masking sound may be cut
MASK_JUMP = 10.0                   # masking sound: 10 dB above the steady key-up level
UNSURE_S = 0.5                     # a group this soon after masking sound may miss elements
MIN_TONE = 1e-5          # a tone for the pitch is at least -50 dB re a full-scale sine
TONAL = 20.0                       # pitch estimate: strongest bin vs. median of the range
MAX_GROUP = 600                    # marks and spaces after which a group is closed at the next gap


def _samples(frame) -> array:
    if not isinstance(frame, (bytes, bytearray, memoryview)):
        raise ValueError("frame must be PCM16 LE bytes")
    b = bytes(frame)
    if len(b) % 2:
        raise ValueError("PCM16 frame with an odd number of bytes")
    a = array("h")
    a.frombytes(b)
    if sys.byteorder == "big":
        a.byteswap()
    return a


def goertzel_power(x, rate, freq) -> float:
    """Normalised power of `freq` in the samples x (1.0 for a full-scale sine)."""
    n = len(x)
    if not n:
        return 0.0
    w = 2 * math.pi * freq / rate
    c = 2 * math.cos(w)
    s1 = s2 = 0.0
    for v in x:
        s0 = v + c * s1 - s2
        s2, s1 = s1, s0
    p = s1 * s1 + s2 * s2 - c * s1 * s2
    return p / (n * n / 4) / (32768.0 ** 2)


def _two_clusters(vals):
    """Best split of sorted vals into two groups: (mean low, mean high) or None for < 2 values."""
    m = sorted(vals)
    if len(m) < 2:
        return None
    best = None
    for i in range(1, len(m)):
        a, b = m[:i], m[i:]
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        cost = sum((v - ma) ** 2 for v in a) + sum((v - mb) ** 2 for v in b)
        if best is None or cost < best[0]:
            best = (cost, ma, mb)
    return best[1], best[2]


class CwDecoder:
    def __init__(self, rate: int, pitch_hz: float | None = None, *, carrier_s: float = 1.0,
                 pause_s: float = 2.0, min_snr_db: float = 14.0):
        if rate not in RATES:
            raise ValueError(f"rate must be one of {RATES}")
        if pitch_hz is not None and (isinstance(pitch_hz, bool) or not isinstance(pitch_hz, (int, float))
                                     or not math.isfinite(pitch_hz) or not 100 <= pitch_hz <= rate / 2 - 100):
            raise ValueError("pitch_hz out of range")
        for name, v, lo in (("carrier_s", carrier_s, 0.1), ("pause_s", pause_s, 0.5),
                            ("min_snr_db", min_snr_db, 0)):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < lo:
                raise ValueError(f"{name} out of range")
        self.rate, self.pitch_hz = rate, pitch_hz
        self.carrier_s, self.pause_s, self.min_snr = carrier_s, pause_s, 10 ** (min_snr_db / 10)
        self.block = int(rate * BLOCK_S)
        self._buf = array("h")
        self._t = None                   # time of the first sample in _buf
        self._prev = array("h")          # previous block: the level uses a 2-block window
        self._pitch_probe = []           # blocks kept until the pitch is known
        self._floor = None
        self._peak = 0.0
        self._on = False                 # debounced key state
        self._cand = None                # (state, time) of a change not yet confirmed
        self._run_start = None
        self._marks = []                 # recent mark durations (for the unit)
        self._recent_up = []             # [(t, mean square)] of the last key-up windows
        self._group_pre = 0.0            # loudest key-up window in UNSURE_S before the group
        self._up_ms = []                 # mean squares of key-up windows since the last close
        self._pre_ms = 0.0               # loudest key-up window just before the current mark
        self._pre = {}                   # mark start -> (that loudness, tone peak after it)
        self._pending = []               # [(t_start, on, duration)] since the last long pause
        self._last_snr = None
        self._prev_space_start = None
        self._probe_before = []          # the last 0.5 s that gave no pitch

    # -- level and key state --------------------------------------------------
    def _estimate_pitch(self, blocks):
        """Strongest pitch of the range, or None unless it clearly stands out (a tone):
        at least TONAL times the median of the range, in at least 5 windows of 10 ms that
        the tone dominates, and in their mean. Noise, silence and a squelch crash give None."""
        lo, hi, step = PITCH_RANGE
        # Mean power over 10 ms windows (not one coherent 0.5 s window): each bin is then
        # about 100 Hz wide, so a pitch between two steps of the raster is still found.
        windows = [blocks[i] + blocks[i + 1] for i in range(0, len(blocks) - 1, 2)]
        if not windows:
            return None
        freqs = list(range(lo, min(hi, self.rate // 2 - 100) + 1, step))
        # Only windows that a tone dominates count: the strongest bin stands TONAL times
        # above the median and holds at least a quarter of the window's energy (a sine of
        # power p has a mean square of p / 2). So a squelch crash (loud, mostly below the
        # range) and a faint whine of the sound card (under MIN_TONE) do not set the pitch.
        tonal = []
        for w in windows:
            r = [goertzel_power(w, self.rate, f) for f in freqs]
            ms = sum(v * v for v in w) / (len(w) * 1073741824.0)
            if max(r) >= MIN_TONE and max(r) >= TONAL * sorted(r)[len(r) // 2] and max(r) / 2 >= ms / 4:
                tonal.append(r)
        if len(tonal) < 5:                                   # under 50 ms of tone
            return None
        powers = [(sum(r[i] for r in tonal) / len(tonal), f) for i, f in enumerate(freqs)]
        best_p, best = max(powers)
        median = sorted(p for p, _ in powers)[len(powers) // 2]
        if best_p <= 0 or best_p < TONAL * median:
            return None
        return best

    def _process_block(self, t, x, out):
        w = self._prev + x                                   # 10 ms window, 5 ms hop
        p = goertzel_power(w, self.rate, self.pitch_hz)
        # Narrow-band check: a tone stands out against bins 200 and 400 Hz to either side;
        # broadband noise (a squelch tail, static) does not.
        side = [goertzel_power(w, self.rate, self.pitch_hz + d) for d in SIDE_HZ
                if 100 <= self.pitch_hz + d <= self.rate / 2 - 100]
        side_mean = sum(side) / len(side) if side else 0.0
        self._prev = x
        if self._floor is None:
            self._floor = p
        # Noise floor: the mean level of blocks with the key up and below the middle,
        # so neither the edges of a mark nor a long mark lift it. Peak: decays slowly
        # (about 5 s to half).
        mid = math.sqrt(max(self._floor, 1e-10) * max(self._peak, p))
        if not self._on and p < mid:
            self._floor += 0.05 * (p - self._floor)
        self._peak = max(p, self._peak * 0.9993)
        floor = max(self._floor, 1e-10)
        mid = math.sqrt(floor * self._peak)                # geometric middle
        strong = self._peak > floor * self.min_snr
        narrow = p > (NARROW_ON if not self._on else NARROW_HOLD) * side_mean
        raw = strong and narrow and p > (mid if not self._on else math.sqrt(floor * mid))
        if raw:
            self._last_snr = 10 * math.log10(self._peak / floor)
        elif len(w):
            # Key up: keep the loudness of the window. Whether it masked the start of the
            # next mark is decided once that mark's own tone level is known.
            ms = sum(v * v for v in w) / (len(w) * 1073741824.0)
            self._recent_up = (self._recent_up + [(t, ms)])[-int(UNSURE_S / BLOCK_S) - 2:]
            if len(self._up_ms) < 4000:
                self._up_ms.append(ms)
        if self._run_start is None:
            self._run_start, self._on = t, raw
            return
        # debounce: a change counts once it held for two blocks; it starts at its first block
        if raw == self._on:
            self._cand = None
        elif self._cand is None:
            self._cand = t
        elif t - self._cand >= BLOCK_S * 0.5:          # second block in a row
            start = self._end_run(self._cand, out)
            self._on, self._run_start, self._cand = raw, start, None
            if raw:
                self._mark_begins(start)
        if not self._on and self._pending and t - self._run_start >= self.pause_s:
            self._close(out)

    def _mark_begins(self, start):
        # The steady key-up level belongs to this group: a group starts with its first
        # mark, so the silence between two transmissions does not count.
        if not self._pending:
            self._up_ms = []
            self._group_pre = max([ms for tu, ms in self._recent_up if start - tu <= UNSURE_S]
                                  or [0.0])
        self._pre_ms = max([ms for tu, ms in self._recent_up if start - tu <= MASK_GAP_S] or [0.0])

    def _end_run(self, t_end, out):
        """End the current run at t_end; returns the start time of the next run."""
        dur = t_end - self._run_start
        if self._on and dur < MIN_MARK_S:
            # a glitch, no element: drop it and let the space before it go on
            if self._pending and not self._pending[-1][1]:
                start = self._pending.pop()[0]
                return start
            return self._prev_space_start if self._prev_space_start is not None else t_end
        if not self._on:
            self._prev_space_start = self._run_start
        if self._on:
            if dur >= self.carrier_s:
                self._close(out)
                out.append({"kind": "carrier", "t": round(self._run_start, 3),
                            "duration_s": round(dur, 3), "pitch_hz": self.pitch_hz})
                return t_end
            # Whether its start was masked is decided in _close, against the group's
            # steady key-up level; the tone's peak is known now.
            if len(self._pre) < 2 * MAX_GROUP:
                self._pre[self._run_start] = (self._pre_ms, self._peak)
            self._marks = (self._marks + [dur])[-64:]          # live, for the unit
            self._pending.append((self._run_start, True, dur))
        elif self._pending:
            self._pending.append((self._run_start, False, dur))
            # No 2 s pause for a long time: close at a gap that ends a character, never
            # inside one. At MAX_GROUP a word gap (>= 5 units), at 2 x MAX_GROUP any gap
            # between characters (>= 2 units).
            n, u = len(self._pending), self.unit_s
            if n >= MAX_GROUP and dur >= 5 * u:
                self._close(out, forced=True)
            elif n >= 2 * MAX_GROUP and dur >= 2 * u:
                self._close(out, forced=True, word_gap=False)

    # -- timing --------------------------------------------------------------
        return t_end

    def _timing(self, marks=None):
        """(unit, bias) from the marks of the current group if they hold dots and dashes,
        else from the recent marks of earlier groups, else the 20 WPM default.
        The current group comes first, so a change of speed between two
        transmissions (repeater ID, then an operator) is followed.

        The level window lengthens marks and shortens spaces by about the same
        amount (bias). The difference dash - dot is 2 units whatever the bias,
        so unit = (dash - dot) / 2 and bias = dot - unit."""
        for m in (marks, self._marks):
            c = _two_clusters(m or [])
            if c and c[1] >= 2 * c[0]:
                u = (c[1] - c[0]) / 2
                return u, c[0] - u
        return DEFAULT_UNIT_S, 0.0

    @property
    def unit_s(self) -> float:
        return self._timing()[0]

    def _close(self, out, forced=False, word_gap=True):
        """Classify everything since the last long pause and emit it. forced: closed for
        MAX_GROUP, not after a pause; word_gap False: closed inside a word."""
        items = self._pending
        while items and not items[-1][1]:            # trailing space is the pause itself
            items = items[:-1]
        self._pending = []
        if not items:
            self._pre, self._up_ms = {}, []
            return
        # Masked start (a squelch crash): just before the mark, a key-up window was at
        # least as loud as this tone (a sine of power p has a mean square of p / 2) and
        # MASK_JUMP above the group's steady key-up level (the median, which a short crash
        # does not move). Steady noise, even as loud as the tone, is no jump; a whine
        # before the first tone is quieter than the tone. If every mark would count as
        # masked, none does: the timing is never lost.
        steady = sorted(self._up_ms)[len(self._up_ms) // 2] if self._up_ms else 0.0
        masked = {t for t, (pre, peak) in self._pre.items()
                  if pre >= peak / 2 and pre >= MASK_JUMP * steady}
        marks = [(t, d) for t, on, d in items if on]
        if len(marks) > 1 and all(t in masked for t, _ in marks):
            masked = set()
        # Uncertain start: the group began within UNSURE_S after such a sound. Whole
        # elements of its first character may have been under it (a squelch crash can
        # swallow the dash of a leading D, leaving I), which no timing can bring back.
        unsure = self._group_pre >= self._peak / 2 and self._group_pre >= MASK_JUMP * steady
        self._pre, self._up_ms, self._group_pre = {}, [], 0.0
        u, bias = self._timing([d for t, d in marks if t not in masked])  # a cut mark: no timing
        wpm = round(1.2 / u, 1)
        items = [(t, on, d - bias if on else d + bias) for t, on, d in items]
        gaps = [d for _, on, d in items if not on and d >= 2 * u]
        # char vs word gap: two clusters if they differ enough (also with Farnsworth spacing),
        # else the standard 5 units
        c = _two_clusters(gaps)
        word_th = math.sqrt(c[0] * c[1]) if c and c[1] >= 1.6 * c[0] else 5 * u
        words, chars, code, start = [], [], "", None
        cut = set()                    # starts of characters that hold a cut mark
        for t, on, dur in items:
            if on:
                start = t if start is None else start
                if t in masked:
                    # Only its end was seen. A dot lasts about 1 unit: clearly longer means
                    # a dash that started under the noise.
                    cut.add(start)
                    code += "." if dur < 1.3 * u else "-"
                else:
                    code += "." if dur < 2 * u else "-"
                continue
            if dur < 2 * u:
                continue
            chars.append((start, code))
            code, start = "", None
            if dur >= word_th:
                words.append((chars, t))
                chars = []
        if code:
            chars.append((start, code))
        words.append((chars, None))
        snr = None if self._last_snr is None else round(self._last_snr, 1)
        for chars, gap_t in words:
            for t, cd in chars:
                try:
                    text, known = _decode_code(cd), True
                except MorseError:
                    text, known = "*", False
                ev = {"kind": "char", "t": round(t, 3), "text": text, "code": cd,
                      "known": known, "wpm": wpm, "snr_db": snr}
                if t in cut:
                    ev["masked_start"] = True
                if unsure:
                    ev["uncertain_start"], unsure = True, False
                out.append(ev)
            if gap_t is not None:
                out.append({"kind": "word_gap", "t": round(gap_t, 3)})
        out.append({"kind": "pause", "t": round(items[-1][0] + items[-1][2], 3),
                    "forced": forced, "word_gap": word_gap})

    # -- input ---------------------------------------------------------------
    def _blocks(self, out):
        pos = 0
        while len(self._buf) - pos >= self.block:
            blk = self._buf[pos:pos + self.block]
            pos += self.block
            bt = self._t
            self._t += self.block / self.rate
            if self.pitch_hz is None:
                self._pitch_probe.append((bt, blk))
                if len(self._pitch_probe) * BLOCK_S >= 0.5:      # 0.5 s to look at
                    self._pitch_from_probe(out)
                continue
            self._process_block(bt, blk, out)
        del self._buf[:pos]

    def _pitch_from_probe(self, out):
        self.pitch_hz = self._estimate_pitch([b for _, b in self._pitch_probe])
        if self.pitch_hz is None:        # no clear tone yet: keep it, look at the next 0.5 s
            self._probe_before = self._pitch_probe
            self._pitch_probe = []
            return
        # The 0.5 s before may already hold the start of the transmission (too little of
        # it to stand out): decode it too, so the first character is not lost.
        backlog, self._probe_before = self._probe_before + self._pitch_probe, []
        for pt, pb in backlog:
            self._process_block(pt, pb, out)
        self._pitch_probe = []

    def feed(self, t: float, frame) -> list[dict]:
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
            raise ValueError("t must be a finite number")
        x = _samples(frame)
        if self._t is None or len(self._buf) == 0:
            self._t = t
        self._buf.extend(x)
        out = []
        self._blocks(out)
        return out

    def flush(self) -> list[dict]:
        out = []
        if self.pitch_hz is None and self._pitch_probe:
            self._pitch_from_probe(out)
        if self._run_start is not None and self._t is not None:
            if self._cand is not None:
                start = self._end_run(self._cand, out)
                self._on, self._run_start, self._cand = not self._on, start, None
                if self._on:
                    self._mark_begins(start)
            self._end_run(self._t, out)
            self._run_start = None
        self._close(out)
        return out


def text_of(events) -> str:
    """The decoded text of events: characters, words separated by one space."""
    words, cur = [], ""
    for ev in events:
        if ev["kind"] == "char":
            cur += ev["text"]
        elif cur and (ev["kind"] in ("word_gap", "carrier")
                      or (ev["kind"] == "pause" and ev.get("word_gap", True))):
            words.append(cur)
            cur = ""
    if cur:
        words.append(cur)
    return " ".join(words)
