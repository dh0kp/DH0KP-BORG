#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline benchmark of the BORG CW decoder (#20) on synthetic audio.

    python3 tools/cw_bench.py [--quick] [--json] [--snr=-6,-3,0,3,10,30] [--wpm 12,20,30]
                              [--text "DE Q1ABC"] [--trials 1] [--seed 1] [--rate 8000]
                              [--pitch 700] [--known-pitch] [--fa-seconds 10]

Sweep: for every SNR x WPM point a Morse tone (borg.academy.morse, PARIS timing,
raised-cosine edges) plus white Gaussian noise is decoded by borg.ear.cw.CwDecoder,
fed in 20 ms frames as from the RX chain. Per point:
  - cer: character error rate of the decoded text (borg.academy.morse.char_error_rate);
  - call_ok: share of trials in which every callsign of the reference text was found
    as an unambiguous candidate by borg.ear.callsign.candidates; extra_calls: other
    callsign candidates in the decoded text (misreadings that look like a callsign);
  - latency_s: stream time from the end of the last mark to the frame that returned
    the last character (decoder time, not wall clock; it is mostly the 2 s pause_s of
    the decoder's grouping; shorter when the end of the text was lost). None if the
    text came only from flush() or nothing was decoded;
  - rtf: real-time factor, time spent in feed()/flush() (perf_counter) / audio
    duration; below 1 is faster than real time (tools/rx_bench.py reports the
    inverse). Depends on this machine; not part of the determinism.

SNR is tone power over the noise power in a 2500 Hz reference bandwidth (white noise
over the whole band 0..rate/2). All SNR points of one speed and trial use the same
noise realisation, scaled (common random numbers). The tone has amplitude 0.1 of full
scale, so noise seldom clips (samples are clamped to full scale).

False alarms: signals without Morse, decoded once with the pitch estimated and once
with the decoder set to the Morse pitch (and to 1750 Hz for the tone call):
white noise, a 1750 Hz tone call (3 s on, 2 s off, in weak noise), and a speech-like
signal (a glottal pulse train with jittered F0 through three formant resonators,
syllable-modulated, with pauses). Reported per minute: characters, known characters,
callsign candidates and carrier events.

Everything is synthetic and seeded: the same seed gives the same numbers (except rtf).
No device is opened, nothing is played, stored or transmitted. Stage A (ADR-0016):
no substitute for real recordings or a comparison with Fldigi.
"""
from __future__ import annotations

import argparse
import functools
import json
import math
import pathlib
import platform
import random
import sys
import time
from array import array

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.academy import morse  # noqa: E402
from borg.ear import callsign  # noqa: E402
from borg.ear.cw import DECODER_VERSION, CwDecoder, text_of  # noqa: E402

BENCH_VERSION = "1"
REF_BW_HZ = 2500.0
TONE_AMP = 0.1                      # of full scale: noise at -6 dB still seldom clips
LEAD_MS, TAIL_MS = 300, 2300        # tail > pause_s (2 s), so groups close inside the stream
CHUNK_MS = 20
DEFAULT = {"snr": [-6, -3, 0, 3, 10, 30], "wpm": [12, 20, 30], "text": "DE Q1ABC",
           "trials": 1, "fa_seconds": 10.0}
QUICK = {"snr": [-9, 30], "wpm": [25], "text": "Q1TEST", "trials": 1, "fa_seconds": 3.0}


def _to_pcm(vals) -> bytes:
    """Floats (full scale = 1) -> PCM16 LE bytes, clamped to full scale."""
    a = array("h", [32767 if v >= 1.0 else -32768 if v <= -1.0 else int(v * 32767) for v in vals])
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def _from_pcm(pcm: bytes) -> list[float]:
    a = array("h")
    a.frombytes(pcm)
    if sys.byteorder != "little":
        a.byteswap()
    return [v / 32767 for v in a]


def noise_sigma(snr_db: float, rate: int, amp: float = TONE_AMP) -> float:
    """Noise standard deviation (full scale = 1) for a tone of amplitude amp at snr_db in
    REF_BW_HZ, with white noise spread over 0..rate/2."""
    p_tone = amp * amp / 2
    p_ref = p_tone / 10 ** (snr_db / 10)
    return math.sqrt(p_ref * (rate / 2) / REF_BW_HZ)


@functools.lru_cache(maxsize=8)
def _tone(text, wpm, rate, pitch):
    """(clean samples, end of the last mark in s) for text at wpm."""
    plan = morse.keying_plan(text, morse.Timing(wpm))
    pcm = morse.tone_pcm16([(False, LEAD_MS)] + plan + [(False, TAIL_MS)], rate, pitch, TONE_AMP)
    return tuple(_from_pcm(pcm)), (LEAD_MS + sum(ms for _, ms in plan)) / 1000


@functools.lru_cache(maxsize=8)
def _unit_noise(key: str, n: int):
    rng = random.Random(key)
    g = rng.gauss
    return tuple(g(0.0, 1.0) for _ in range(n))


def morse_signal(text, wpm, snr_db, rate, pitch, noise_key):
    """(samples as floats, end of the last mark in s). The noise realisation depends on
    noise_key only and is scaled for snr_db: all SNR points of one speed and trial share
    it (common random numbers), so a lower SNR is the same noise, only louder."""
    sig, end_s = _tone(text, wpm, rate, pitch)
    s = noise_sigma(snr_db, rate)
    return [v + s * g for v, g in zip(sig, _unit_noise(noise_key, len(sig)))], end_s


def white_noise(seconds, rate, rng, sigma=0.1):
    return [rng.gauss(0, sigma) for _ in range(int(seconds * rate))]


def tone_call(seconds, rate, rng, freq=1750.0, amp=0.25, on_s=3.0, off_s=2.0, sigma=0.01):
    """A 1750 Hz tone call / carrier: on_s on, off_s off, repeated, in weak noise."""
    w = 2 * math.pi * freq / rate
    period = on_s + off_s
    return [(amp * math.sin(w * i) if (i / rate) % period < on_s else 0.0) + rng.gauss(0, sigma)
            for i in range(int(seconds * rate))]


def speech_like(seconds, rate, rng, sigma=0.003):
    """Voice-like audio: glottal pulses (F0 100..220 Hz with jitter) through three formant
    resonators, syllables of 120..300 ms with random formants, pauses between phrases.
    Not speech, but tonal harmonics with syllabic modulation, as voice gives the decoder."""
    n = int(seconds * rate)
    out = [0.0] * n
    i = 0
    while i < n:
        if rng.random() < 0.15:                                   # pause between phrases
            i += int(rng.uniform(0.2, 0.6) * rate)
            continue
        m = min(n - i, int(rng.uniform(0.12, 0.30) * rate))
        f0 = rng.uniform(100, 220)
        formants = [(rng.uniform(300, 900), 80), (rng.uniform(900, 2300), 100),
                    (rng.uniform(2300, 3000), 120)]
        coefs = []
        for f, bw in formants:
            f = min(f, rate / 2 - 200)
            r = math.exp(-math.pi * bw / rate)
            coefs.append((2 * r * math.cos(2 * math.pi * f / rate), -r * r, 1 - r))
        states = [[0.0, 0.0] for _ in coefs]
        phase = 0.0
        for k in range(m):
            phase += f0 * (1 + 0.01 * rng.uniform(-1, 1)) / rate
            x = 1.0 if phase >= 1.0 else 0.0
            if phase >= 1.0:
                phase -= 1.0
            y = 0.0
            for (a1, a2, g), st in zip(coefs, states):
                v = g * x + a1 * st[0] + a2 * st[1]
                st[1], st[0] = st[0], v
                y += v
            env = math.sin(math.pi * k / m)                       # syllable envelope
            out[i + k] = 0.08 * env * y
        i += m
    peak = max((abs(v) for v in out), default=0.0) or 1.0
    return [0.4 * v / peak + rng.gauss(0, sigma) for v in out]


def decode(samples, rate, pitch_hz=None, timer=time.perf_counter):
    """Feed samples in CHUNK_MS frames. Returns (events with 'arrival' stream time, cpu s)."""
    pcm = _to_pcm(samples)
    d = CwDecoder(rate, pitch_hz)
    step = rate * CHUNK_MS // 1000 * 2
    events, cpu = [], 0.0
    for i in range(0, len(pcm), step):
        frame = pcm[i:i + step]
        t0 = timer()
        ev = d.feed(i / 2 / rate, frame)
        cpu += timer() - t0
        arrival = (i + len(frame)) / 2 / rate
        events += [dict(e, arrival=round(arrival, 3)) for e in ev]
    t0 = timer()
    ev = d.flush()
    cpu += timer() - t0
    events += [dict(e, arrival=None) for e in ev]
    return events, cpu


def _calls(text: str) -> list[callsign.Candidate]:
    return callsign.candidates(text)


def sweep_point(text, wpm, snr_db, trials, seed, rate, pitch, known_pitch, timer):
    expected = {c.call for c in _calls(text) if c.call}
    cers, oks, extras, lats, rtfs, texts = [], [], [], [], [], []
    for k in range(trials):
        key = f"cw_bench:{seed}:{text}:{wpm}:{rate}:{pitch}:{k}"
        sig, end_s = morse_signal(text, wpm, snr_db, rate, pitch, key)
        ev, cpu = decode(sig, rate, pitch if known_pitch else None, timer)
        got = text_of(ev)
        texts.append(got)
        cers.append(morse.char_error_rate(text, got))
        cands = _calls(got)
        found = {c.call for c in cands if c.call and not c.ambiguous}
        oks.append(bool(expected) and expected <= found)
        extras.append(sum(1 for c in cands if c.call not in expected))
        chars = [e for e in ev if e["kind"] == "char"]
        if chars and chars[-1]["arrival"] is not None:
            lats.append(round(chars[-1]["arrival"] - end_s, 3))
        rtfs.append(cpu / (len(sig) / rate))
    return {"snr_db": snr_db, "wpm": wpm,
            "cer": round(sum(cers) / trials, 4),
            "call_ok": round(sum(oks) / trials, 3) if expected else None,
            "extra_calls": sum(extras),
            "latency_s": round(sum(lats) / len(lats), 3) if lats else None,
            "latency_trials": len(lats),
            "rtf": round(sum(rtfs) / trials, 4),
            "decoded": texts}


FALSE_ALARM = (
    ("white_noise", white_noise, ("auto", "morse_pitch")),
    ("tone_call_1750", tone_call, ("auto", "morse_pitch", 1750.0)),
    ("speech_like", speech_like, ("auto", "morse_pitch")),
)


def false_alarms(seconds, seed, rate, pitch, timer):
    out = []
    for name, gen, configs in FALSE_ALARM:
        rng = random.Random(f"cw_bench:fa:{seed}:{name}:{rate}")
        sig = gen(seconds, rate, rng)
        minutes = len(sig) / rate / 60
        for cfg in configs:
            p = None if cfg == "auto" else (pitch if cfg == "morse_pitch" else cfg)
            ev, cpu = decode(sig, rate, p, timer)
            chars = [e for e in ev if e["kind"] == "char"]
            got = text_of(ev)
            per_min = lambda n: round(n / minutes, 2)  # noqa: E731
            out.append({"signal": name, "decoder_pitch": "auto" if p is None else p,
                        "seconds": round(len(sig) / rate, 3),
                        "chars_per_min": per_min(len(chars)),
                        "known_chars_per_min": per_min(sum(1 for c in chars if c["known"])),
                        "call_candidates_per_min": per_min(len(_calls(got))),
                        "carriers_per_min": per_min(sum(1 for e in ev if e["kind"] == "carrier")),
                        "rtf": round(cpu / (len(sig) / rate), 4),
                        "decoded": got[:80]})
    return out


def bench(snrs, wpms, text, trials=1, seed=1, rate=8000, pitch=700.0, known_pitch=False,
          fa_seconds=20.0, timer=time.perf_counter):
    morse.encode(text)                                  # refuse text without Morse code early
    points = [sweep_point(text, w, s, trials, seed, rate, pitch, known_pitch, timer)
              for w in wpms for s in snrs]
    return {
        "bench_version": BENCH_VERSION, "decoder_version": DECODER_VERSION,
        "machine": {"python": platform.python_version(),
                    "implementation": platform.python_implementation(),
                    "machine": platform.machine()},
        "config": {"text": text.upper(), "snr_db": list(snrs), "wpm": list(wpms), "trials": trials,
                   "seed": seed, "rate": rate, "pitch_hz": pitch, "known_pitch": known_pitch,
                   "tone_amplitude": TONE_AMP, "snr_reference_bw_hz": REF_BW_HZ,
                   "chunk_ms": CHUNK_MS, "fa_seconds": fa_seconds},
        "expected_calls": [c.call for c in _calls(text) if c.call],
        "sweep": points,
        "false_alarms": false_alarms(fa_seconds, seed, rate, pitch, timer) if fa_seconds > 0 else [],
        "note": "synthetic audio only (stage A); not real recordings, no comparison with Fldigi; "
                "rtf depends on this machine; latency is decoder stream time",
    }


def _nums(s, kind):
    try:
        return [kind(v) for v in s.split(",") if v.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a comma-separated list of numbers: {s!r}") from None


def _fmt(v, nd=2):
    return "-" if v is None else (f"{v:.{nd}f}" if isinstance(v, float) else str(v))


def report(r) -> str:
    c = r["config"]
    lines = [f"CW decoder bench v{r['bench_version']} (decoder v{r['decoder_version']}), synthetic: "
             f"text {c['text']!r}, {c['rate']} Hz, pitch {c['pitch_hz']} Hz "
             f"({'known' if c['known_pitch'] else 'estimated'}), {c['trials']} trial(s), seed {c['seed']}",
             f"SNR in {int(c['snr_reference_bw_hz'])} Hz; expected calls: "
             f"{', '.join(r['expected_calls']) or '-'}",
             "",
             f"{'WPM':>4} {'SNR dB':>6} {'CER':>6} {'call ok':>7} {'extra':>5} {'lat s':>6} {'RTF':>6}  decoded"]
    for p in r["sweep"]:
        lines.append(f"{p['wpm']:>4} {p['snr_db']:>6} {p['cer']:>6.3f} {_fmt(p['call_ok']):>7} "
                     f"{p['extra_calls']:>5} {_fmt(p['latency_s']):>6} {p['rtf']:>6.3f}  "
                     f"{p['decoded'][0][:40]!r}")
    if r["false_alarms"]:
        lines += ["", f"False alarms ({c['fa_seconds']} s each), per minute:",
                  f"{'signal':<16} {'pitch':>7} {'chars':>7} {'known':>7} {'calls':>6} {'carrier':>7} "
                  f"{'RTF':>6}  decoded"]
        for f in r["false_alarms"]:
            lines.append(f"{f['signal']:<16} {str(f['decoder_pitch']):>7} {f['chars_per_min']:>7.1f} "
                         f"{f['known_chars_per_min']:>7.1f} {f['call_candidates_per_min']:>6.1f} "
                         f"{f['carriers_per_min']:>7.1f} {f['rtf']:>6.3f}  {f['decoded'][:30]!r}")
    lines += ["", f"note: {r['note']}"]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--quick", action="store_true", help="tiny sweep for tests")
    ap.add_argument("--snr", type=lambda s: _nums(s, float), help="SNR points in dB, comma list; write --snr=-6,0 for negative values")
    ap.add_argument("--wpm", type=lambda s: _nums(s, float), help="speeds in WPM (comma list)")
    ap.add_argument("--text", help="reference text (use Q-prefix test calls, never real ones)")
    ap.add_argument("--trials", type=int, help="noise realisations per point")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--rate", type=int, default=8000, choices=morse.SAMPLE_RATES)
    ap.add_argument("--pitch", type=float, default=700.0)
    ap.add_argument("--known-pitch", action="store_true", help="give the decoder the pitch")
    ap.add_argument("--fa-seconds", type=float, help="seconds per false-alarm signal (0: none)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON only")
    a = ap.parse_args(argv)
    base = QUICK if a.quick else DEFAULT
    snrs = a.snr if a.snr is not None else base["snr"]
    wpms = a.wpm if a.wpm is not None else base["wpm"]
    trials = a.trials if a.trials is not None else base["trials"]
    fa = a.fa_seconds if a.fa_seconds is not None else base["fa_seconds"]
    text = a.text if a.text is not None else base["text"]
    snrs = [int(v) if float(v).is_integer() else v for v in snrs]
    wpms = [int(v) if float(v).is_integer() else v for v in wpms]
    if not snrs or not wpms or any(not -20 <= s <= 60 for s in snrs) or any(not 5 <= w <= 60 for w in wpms):
        ap.error("--snr must be in -20..60 dB and --wpm in 5..60, non-empty")
    if not 1 <= trials <= 50 or not (math.isfinite(fa) and 0 <= fa <= 600):
        ap.error("--trials must be 1..50 and --fa-seconds 0..600")
    if not 300 <= a.pitch <= 1200:
        ap.error("--pitch must be 300..1200 Hz (the decoder's search range)")
    try:
        r = bench(snrs, wpms, text, trials, a.seed, a.rate, a.pitch, a.known_pitch, fa)
    except morse.MorseError as e:
        ap.error(str(e))
    print(json.dumps(r, indent=1) if a.json else report(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
