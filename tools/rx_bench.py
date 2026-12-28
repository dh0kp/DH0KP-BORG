#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure the RX chain (#9) on this machine: CPU per frame and latency.

    python3 tools/rx_bench.py [--seconds 10] [--in-rate 48000] [--out-rate 16000]
                              [--channels 1] [--period 1024] [--json]

Feeds a synthetic signal (1 kHz tone bursts between silence) through
`borg.audio.rxchain.RxChain` as fast as it can and reports:
  - processing time per frame (p50, p99, max) and as a share of the frame length;
  - the real-time factor (audio seconds per CPU second spent in push(); the
    final flush() is not timed; must be well above 1);
  - the algorithmic latency of the chain: the frame length (capture period)
    plus the decimator's filter delay. Squelch open/close times add on top.

No device is opened, nothing is played or transmitted. The numbers hold only
for the machine and Python it ran on; run it on the station computer to get them
there. It measures the chain alone, not capture, the browser or the network.
"""
import argparse
import array
import json
import math
import pathlib
import platform
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio.rxchain import RxChain  # noqa: E402


def signal(n_frames, period, rate, channels):
    """Frames of 1 kHz at -12 dBFS, 1 s on / 1 s off, interleaved."""
    amp = 32767 * 10 ** (-12 / 20)
    for k in range(n_frames):
        a = array.array("h")
        for i in range(period):
            j = k * period + i
            v = round(amp * math.sin(2 * math.pi * 1000 * j / rate)) if (j // rate) % 2 == 0 else 0
            a.extend([v] * channels)
        yield a.tobytes()


def pct(sorted_vals, p):
    if not sorted_vals:
        return None
    i = min(len(sorted_vals) - 1, max(0, math.ceil(p / 100 * len(sorted_vals)) - 1))
    return sorted_vals[i]


def bench(seconds, in_rate, out_rate, channels, period, timer=time.perf_counter):
    chain = RxChain(in_rate=in_rate, out_rate=out_rate, channels=channels)
    n = max(1, round(seconds * in_rate / period))
    frames = list(signal(n, period, in_rate, channels))       # generated before timing
    times = []
    for k, f in enumerate(frames):
        t0 = timer()
        chain.push(k * period / in_rate, f)
        times.append(timer() - t0)
    chain.flush()
    times.sort()
    frame_s = period / in_rate
    total = sum(times)
    ms = lambda v: None if v is None else round(v * 1000, 3)  # noqa: E731
    return {
        "machine": {"python": platform.python_version(), "implementation": platform.python_implementation(),
                    "machine": platform.machine()},
        "config": {"in_rate": in_rate, "out_rate": out_rate, "channels": channels, "period": period,
                   "factor": in_rate // out_rate, "taps": chain.decimator.taps, "seconds": round(n * frame_s, 3)},
        "frames": n,
        "per_frame_ms": {"p50": ms(pct(times, 50)), "p99": ms(pct(times, 99)), "max": ms(times[-1])},
        "frame_ms": ms(frame_s),
        "load_p99": round(pct(times, 99) / frame_s, 3),
        "realtime_factor": round(n * frame_s / total, 2) if total > 0 else None,
        "latency_ms": {"frame": ms(frame_s),
                       "filter": round(chain.decimator.delay_samples / in_rate * 1000, 3),
                       "total": round((frame_s + chain.decimator.delay_samples / in_rate) * 1000, 3)},
        "segments": chain.health()["segments"],
        "note": "chain only, synthetic input; not capture, browser or network; valid for this machine",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--in-rate", type=int, default=48000)
    ap.add_argument("--out-rate", type=int, default=16000)
    ap.add_argument("--channels", type=int, default=1)
    ap.add_argument("--period", type=int, default=1024)
    ap.add_argument("--json", action="store_true", help="print the result as JSON only")
    a = ap.parse_args(argv)
    # The frames are generated before timing and kept in memory: 2 bytes per sample,
    # i.e. about 0.19 MB per second at 48 kHz stereo (23 MB for 120 s) and up to
    # 0.77 MB per second at 192 kHz stereo (92 MB for 120 s, the largest case).
    if not (math.isfinite(a.seconds) and 0 < a.seconds <= 120):
        ap.error("--seconds must be in (0, 120]")
    if not 1 <= a.channels <= 2:
        ap.error("--channels must be 1 or 2")
    if not 16 <= a.period <= 16384:
        ap.error("--period must be 16..16384")
    try:
        r = bench(a.seconds, a.in_rate, a.out_rate, a.channels, a.period)
    except ValueError as e:
        ap.error(str(e))
    if a.json:
        print(json.dumps(r, indent=1))
        return 0
    c, p = r["config"], r["per_frame_ms"]
    print(f"RX chain {c['in_rate']}→{c['out_rate']} Hz, {c['channels']} ch, period {c['period']} "
          f"({r['frame_ms']} ms), {c['taps']} taps, {r['frames']} frames on "
          f"{r['machine']['implementation']} {r['machine']['python']} {r['machine']['machine']}")
    print(f"per frame: p50 {p['p50']} ms, p99 {p['p99']} ms, max {p['max']} ms; "
          f"load p99 {r['load_p99']:.0%} of the frame; real-time factor {r['realtime_factor']}")
    print(f"latency: frame {r['latency_ms']['frame']} ms + filter {r['latency_ms']['filter']} ms "
          f"= {r['latency_ms']['total']} ms (plus squelch attack/hang)")
    print(f"note: {r['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
