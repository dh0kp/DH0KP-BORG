# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline report on a level log of tools/rx_monitor.py --log (#9).

The monitor writes one JSON line per second: t, peak_dbfs, rms_dbfs, clipped (samples at
the clip level in that second), overruns, error. This module reads such a file and says:

- the quiet level: median and spread of the quietest fifth of the seconds;
- passages: runs of seconds whose RMS is at least `margin_db` above that quiet level;
- clipping, capture errors and gaps in the time stamps;
- **candidates** for the energy squelch of borg.audio.segment (open_dbfs, close_dbfs), with
  the distance they keep to the quiet level and to the passages.

The candidates are a starting point for the operator, never set values: the log has one RMS
per second, while the squelch works on short frames, so a short passage is diluted here. A
spread too small to separate quiet from passages is reported as such, not papered over.
"""

import json
import math

QUIET_SHARE = 0.2          # the quietest fifth of the seconds is taken as the quiet level
MARGIN_DB = 10.0           # a second this far above the quiet level counts as a passage
GAP_S = 1.5                # time stamps this far apart: seconds are missing
MIN_SEPARATION_DB = 12.0   # below this, quiet and passages are not cleanly separable


def _pct(sorted_vals, p):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def read(lines):
    """(records, bad_lines): records with a numeric t and rms_dbfs, in file order."""
    recs, bad = [], 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if not isinstance(r, dict) or not isinstance(r.get("t"), (int, float)):
            bad += 1
            continue
        recs.append(r)
    return recs, bad


def _num(r, k):
    v = r.get(k)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def report(records, margin_db=MARGIN_DB, gap_s=GAP_S):
    rms = [(r["t"], _num(r, "rms_dbfs")) for r in records]
    levels = sorted(v for _, v in rms if v is not None)
    out = {"seconds": len(records), "seconds_with_level": len(levels),
           "errors": sorted({str(r["error"])[:120] for r in records if r.get("error")}),
           "clipped_seconds": sum(1 for r in records if (_num(r, "clipped") or 0) > 0),
           "max_peak_dbfs": max((v for v in (_num(r, "peak_dbfs") for r in records) if v is not None), default=None),
           "gaps": [], "quiet": None, "passages": [], "candidates": None, "notes": []}
    ts = [r["t"] for r in records]
    for a, b in zip(ts, ts[1:]):
        if b - a > gap_s:
            out["gaps"].append({"after_t": a, "missing_s": round(b - a - 1, 1)})
        elif b < a:
            out["gaps"].append({"after_t": a, "missing_s": None, "note": "time went backwards"})
    ov = [v for v in (_num(r, "overruns") for r in records) if v is not None]
    out["overruns"] = int(ov[-1] - ov[0]) if len(ov) > 1 else 0
    if len(levels) < 10:
        out["notes"].append("fewer than 10 seconds with a level: no quiet level, no candidates")
        return out
    quiet = levels[:max(1, int(len(levels) * QUIET_SHARE))]
    q_med = _pct(quiet, 0.5)
    out["quiet"] = {"median_dbfs": round(q_med, 1), "min_dbfs": quiet[0], "max_dbfs": quiet[-1],
                    "seconds": len(quiet)}
    run = None
    for t, v in rms:
        if v is not None and v >= q_med + margin_db:
            if run is None:
                run = {"start_t": t, "seconds": 0, "max_rms_dbfs": v, "_lv": []}
            run["seconds"] += 1
            run["max_rms_dbfs"] = max(run["max_rms_dbfs"], v)
            run["_lv"].append(v)
        elif run is not None:
            out["passages"].append(run)
            run = None
    if run is not None:
        out["passages"].append(run)
    active = sorted(v for p in out["passages"] for v in p.pop("_lv"))
    if not active:
        out["notes"].append(f"no second {margin_db:g} dB above the quiet level: no passage, no candidates")
        return out
    a_low = _pct(active, 0.1)
    sep = a_low - quiet[-1]
    cand_close = round(quiet[-1] + min(6.0, sep / 3), 1)
    cand_open = round(quiet[-1] + min(12.0, 2 * sep / 3), 1)
    out["candidates"] = {"close_dbfs": cand_close, "open_dbfs": cand_open,
                         "above_quiet_max_db": [round(cand_close - quiet[-1], 1), round(cand_open - quiet[-1], 1)],
                         "below_passages_p10_db": round(a_low - cand_open, 1),
                         "separation_db": round(sep, 1), "status": "candidate, not a set value"}
    if sep < MIN_SEPARATION_DB:
        out["notes"].append(f"quiet and passages only {sep:.1f} dB apart (< {MIN_SEPARATION_DB:g} dB): "
                            "an energy squelch will not separate them reliably")
    if cand_open > 0 or cand_close >= cand_open:
        out["candidates"] = None
        out["notes"].append("no usable candidates (levels too close or too high)")
    out["notes"].append("per-second RMS: short passages are diluted; check the candidates on the squelch itself")
    return out
