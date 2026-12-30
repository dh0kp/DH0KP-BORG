# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Scalar sweep analysis (#191, "Skalare Antennenmessung"), stage A.

Input: one point per frequency, each a result of `metrics.measure()` (or any dict with
"status", "vswr" and "vswr_range"). The sweep reports what a scalar bridge can say: the SWR
curve, the resonance minimum and the bandwidth below thresholds such as SWR 1.5 and 2.0.
No phase, no complex impedance (#191: no VNA claims without such measurement).

Rules:
- frequencies strictly increasing; at least three points; otherwise invalid.
- a point that is invalid has no value: the curve has a gap there. A gap next to the minimum
  or inside a band makes that result uncertain (the true curve is not known there).
- an uncertain point contributes the upper end of its SWR band (conservative) and marks
  every result that rests on it as uncertain.
- minimum: the lowest point, refined by a parabola through it and its neighbours (in
  frequency, on SWR). At the first or last point the resonance may lie outside the sweep:
  uncertain, and the frequency is that edge.
- bandwidth at a threshold: the contiguous region around the minimum with SWR <= threshold,
  edges by linear interpolation between the points around each crossing. Reaching the end
  of the sweep gives a lower bound only (uncertain).
- step: a band narrower than three steps rests on too few points: uncertain.

Simulated sweeps and these tests are no acceptance value.
"""
from __future__ import annotations

import csv
import io
import math

THRESHOLDS = (1.5, 2.0)


def _swr(p):
    """(value, uncertain) of one point; (None, True) for a gap."""
    st = p.get("status") if isinstance(p, dict) else None
    if st == "valid" and isinstance(p.get("vswr"), (int, float)) and math.isfinite(p["vswr"]):
        return float(p["vswr"]), False
    if st == "uncertain":
        rng = p.get("vswr_range")
        if isinstance(rng, (list, tuple)) and len(rng) == 2 and all(
                isinstance(v, (int, float)) and math.isfinite(v) for v in rng):
            return float(rng[1]), True
    return None, True


def _cross(f0, s0, f1, s1, thr):
    """Frequency where the line from (f0, s0) to (f1, s1) meets thr."""
    if s1 == s0:
        return f0
    return f0 + (thr - s0) * (f1 - f0) / (s1 - s0)


def analyse(points, thresholds=THRESHOLDS) -> dict:
    """points: iterable of (freq_hz, result). Returns status, reasons, minimum, bands, curve."""
    try:
        pts = [(float(f), r) for f, r in points]
    except (TypeError, ValueError):
        return {"status": "invalid", "reasons": ["points must be (freq_hz, result) pairs"],
                "minimum": None, "bands": {}, "curve": []}
    reasons = []
    if len(pts) < 3:
        reasons.append("fewer than three points")
    if any(not math.isfinite(f) or f <= 0 for f, _ in pts):
        reasons.append("frequency not a positive finite number")
    elif any(b[0] <= a[0] for a, b in zip(pts, pts[1:])):
        reasons.append("frequencies not strictly increasing")
    if reasons:
        return {"status": "invalid", "reasons": reasons, "minimum": None, "bands": {}, "curve": []}

    curve = []
    for f, r in pts:
        s, unc = _swr(r)
        curve.append({"freq_hz": f, "vswr": s, "uncertain": unc})
    known = [i for i, c in enumerate(curve) if c["vswr"] is not None]
    if not known:
        return {"status": "invalid", "reasons": ["no point with a value"], "minimum": None,
                "bands": {}, "curve": curve}

    status = "valid"
    gaps = len(curve) - len(known)
    if gaps:
        reasons.append(f"{gaps} points without a value")
    steps = [b["freq_hz"] - a["freq_hz"] for a, b in zip(curve, curve[1:])]
    step = max(steps)

    # minimum
    im = min(known, key=lambda i: curve[i]["vswr"])
    m_unc = curve[im]["uncertain"]
    m_reasons = []
    f_min, s_min = curve[im]["freq_hz"], curve[im]["vswr"]
    if im in (0, len(curve) - 1):
        m_unc = True
        m_reasons.append("minimum at the sweep edge: resonance may lie outside the sweep")
    else:
        a, b = curve[im - 1], curve[im + 1]
        if a["vswr"] is None or b["vswr"] is None:
            m_unc = True
            m_reasons.append("gap next to the minimum")
        else:
            m_unc = m_unc or a["uncertain"] or b["uncertain"]
            # parabola through the three points, x relative to the middle one (no cancellation)
            u0, u2 = a["freq_hz"] - f_min, b["freq_hz"] - f_min
            y0, y1, y2 = a["vswr"], s_min, b["vswr"]
            A = ((y0 - y1) / u0 - (y2 - y1) / u2) / (u0 - u2)
            B = (y0 - y1) / u0 - A * u0
            if A > 0:
                uv = -B / (2 * A)
                if u0 <= uv <= u2:
                    f_min, s_min = f_min + uv, max(1.0, y1 - B * B / (4 * A))
    if curve[im]["uncertain"]:
        m_reasons.append("minimum rests on an uncertain point (upper end of its band used)")
    minimum = {"freq_hz": round(f_min, 1), "vswr": round(s_min, 3),
               "status": "uncertain" if m_unc else "valid", "reasons": m_reasons}
    if m_unc:
        status = "uncertain"

    bands = {}
    for thr in thresholds:
        bands[thr] = _band(curve, im, thr, step)
        if bands[thr]["status"] != "valid":
            status = "uncertain"
    return {"status": status, "reasons": reasons, "step_hz": step, "minimum": minimum,
            "bands": bands, "curve": curve}


def _band(curve, im, thr, step):
    s_min = curve[im]["vswr"]
    if s_min > thr:
        return {"status": "valid", "reasons": [f"SWR never at or below {thr:g}"], "lo_hz": None,
                "hi_hz": None, "width_hz": 0.0}
    reasons, unc = [], curve[im]["uncertain"]

    def walk(direction):
        nonlocal unc
        i = im
        while True:
            j = i + direction
            if j < 0 or j >= len(curve):
                reasons.append(f"band reaches the {'lower' if direction < 0 else 'upper'} sweep edge: "
                               "bound only")
                unc = True
                return curve[i]["freq_hz"]
            c = curve[j]
            if c["vswr"] is None:
                reasons.append("gap inside the band edge region")
                unc = True
                return curve[i]["freq_hz"]
            unc = unc or c["uncertain"]
            if c["vswr"] > thr:
                return _cross(curve[i]["freq_hz"], curve[i]["vswr"], c["freq_hz"], c["vswr"], thr)
            i = j

    lo, hi = walk(-1), walk(+1)
    width = hi - lo
    if width < 3 * step:
        unc = True
        reasons.append("band narrower than three sweep steps")
    return {"status": "uncertain" if unc else "valid", "reasons": reasons,
            "lo_hz": round(lo, 1), "hi_hz": round(hi, 1), "width_hz": round(width, 1)}


def to_csv(result) -> str:
    """The curve as CSV: freq_hz, vswr (empty for a gap), uncertain (0/1)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["freq_hz", "vswr", "uncertain"])
    for c in result.get("curve", []):
        w.writerow([f"{c['freq_hz']:.0f}", "" if c["vswr"] is None else f"{c['vswr']:.3f}",
                    1 if c["uncertain"] else 0])
    return buf.getvalue()
