# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""SWR and power from calibrated forward and reverse power (#191), stage A.

Inputs are powers in watts from calibrated detectors, never raw voltage ratios. Every
result carries a status:

- invalid:   no usable answer. Missing or non-finite values, forward power at or below
  the detection floor, a saturated detector, no calibration, an expired calibration,
  frequency or power outside the calibrated range, or reverse power above forward.
- uncertain: a range, not a point. The coupler's finite directivity lets part of the
  forward wave leak into the reverse port, so the true |Gamma| lies within
  measured +- 10^(-D/20). A reverse reading at the floor gives only an upper bound,
  and one between the floor and p_min_w lies below the calibrated range, so it too
  gives a band, not a point.
  When either side of the resulting SWR band is further than the target tolerance
  from the point value, the result is uncertain and the band is the answer. A match of 1:1 is never claimed without
  evidence: at the lower end of the band SWR 1.0 is a bound, not a reading.
- valid:     both sides of the band are within tolerance; the point values are given
  with the band. The band covers the directivity only: the power uncertainty of the
  calibration (#191 target +-10 %) is not modelled, the record has no field for it.

The calibrated power range is p_min_w <= P < p_max_w in both functions: a reading at
p_max_w may already be clipping.

Formulas: |Gamma| = sqrt(P_rev / P_fwd), VSWR = (1 + |Gamma|) / (1 - |Gamma|),
return loss = -20 log10 |Gamma|, net power = P_fwd - P_rev,
mismatch loss = -10 log10 (1 - |Gamma|^2). Simulation or these tests are no
acceptance value; the target tolerances come from #191 and are not yet measured.
"""
from __future__ import annotations

import math
import re
from datetime import date

SWR_TOLERANCE = 0.15            # #191 target: +-0.15 for SWR 1..3 (band half-width)
SWR_CAP = 99.0                  # |Gamma| -> 1: SWR is reported as "at least" this
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_CAL_FIELDS = {"id", "valid_until", "f_min_hz", "f_max_hz", "p_min_w", "p_max_w",
               "directivity_db", "floor_w"}


def _finite(v) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:                        # an int too large for a float
        return False


def vswr(gamma: float) -> float:
    """VSWR of |Gamma|, capped at SWR_CAP for a total reflection."""
    if gamma >= 1.0:
        return SWR_CAP
    return min(SWR_CAP, (1.0 + gamma) / (1.0 - gamma))


def return_loss_db(gamma: float) -> float | None:
    """Return loss in dB; None for |Gamma| = 0 (unbounded)."""
    return None if gamma <= 0 else -20.0 * math.log10(gamma)


def check_calibration(cal) -> list[str]:
    """Problems of a calibration record; empty when it is well formed."""
    if not isinstance(cal, dict):
        return ["no calibration"]
    p = [f"calibration: unknown field {k!r}" for k in sorted(set(cal) - _CAL_FIELDS, key=repr)]
    p += [f"calibration: missing {k}" for k in sorted(_CAL_FIELDS - set(cal))]
    if p:
        return p
    if not isinstance(cal["id"], str) or not cal["id"]:
        p.append("calibration: id must be text")
    try:
        if not (isinstance(cal["valid_until"], str) and _DATE.fullmatch(cal["valid_until"])):
            raise ValueError
        date.fromisoformat(cal["valid_until"])
    except ValueError:
        p.append("calibration: valid_until must be YYYY-MM-DD")
    for k in ("f_min_hz", "f_max_hz", "p_min_w", "p_max_w", "directivity_db", "floor_w"):
        if not _finite(cal[k]) or cal[k] <= 0:
            p.append(f"calibration: {k} must be a positive number")
    if not p:
        if cal["f_min_hz"] >= cal["f_max_hz"]:
            p.append("calibration: f_min_hz must be below f_max_hz")
        if cal["p_min_w"] >= cal["p_max_w"]:
            p.append("calibration: p_min_w must be below p_max_w")
        if cal["floor_w"] > cal["p_min_w"]:
            p.append("calibration: floor_w must not exceed p_min_w")
    return p


def _invalid(reasons, cal_id=None):
    return {"status": "invalid", "reasons": reasons, "calibration": cal_id,
            "p_fwd_w": None, "p_rev_w": None, "p_net_w": None, "gamma": None,
            "gamma_range": None, "vswr": None, "vswr_range": None,
            "return_loss_db": None, "mismatch_loss_db": None}


def _cal_problems(cal, today, freq_hz) -> list[str]:
    """Calibration record, date and frequency: the checks measure and envelope share."""
    reasons = check_calibration(cal)
    if reasons:
        return reasons
    if type(today) is not date:                  # a datetime is a date subclass: refused too
        return ["today must be a date (not a datetime)"]
    if today > date.fromisoformat(cal["valid_until"]):
        reasons.append(f"calibration {cal['id']} expired on {cal['valid_until']}")
    if not _finite(freq_hz) or freq_hz < 0:
        reasons.append("freq_hz missing or not a finite non-negative number")
    elif not cal["f_min_hz"] <= freq_hz <= cal["f_max_hz"]:
        reasons.append(f"frequency {freq_hz:.0f} Hz outside calibration "
                       f"{cal['f_min_hz']:.0f}..{cal['f_max_hz']:.0f} Hz")
    return reasons


def _saturation(saturated) -> list[str]:
    """Only exactly False means "not saturated"; True, None or anything else does not."""
    if saturated is False:
        return []
    return ["detector saturated" if saturated is True else "detector saturation unknown"]


def measure(p_fwd_w, p_rev_w, *, freq_hz, cal, today: date, saturated) -> dict:
    """One SWR/power result from calibrated forward and reverse power. saturated is
    required: the detector's saturation state, exactly False when not saturated."""
    reasons = _cal_problems(cal, today, freq_hz)
    cid = cal.get("id") if isinstance(cal, dict) and not check_calibration(cal) else None
    reasons += _saturation(saturated)
    for name, v in (("p_fwd_w", p_fwd_w), ("p_rev_w", p_rev_w)):
        if not _finite(v) or v < 0:
            reasons.append(f"{name} missing or not a finite non-negative number")
    if reasons:
        return _invalid(reasons, cid)
    if p_fwd_w <= cal["floor_w"]:
        reasons.append("forward power at or below the detection floor")
    elif not cal["p_min_w"] <= p_fwd_w < cal["p_max_w"]:
        reasons.append(f"forward power outside calibration {cal['p_min_w']}..{cal['p_max_w']} W")
    if p_rev_w > p_fwd_w:
        reasons.append("reverse power above forward power (implausible)")
    if reasons:
        return _invalid(reasons, cid)

    eps = 10.0 ** (-cal["directivity_db"] / 20.0)          # leakage in |Gamma|
    at_floor = p_rev_w <= cal["floor_w"]
    below_cal = not at_floor and p_rev_w < cal["p_min_w"]
    g_meas = 0.0 if at_floor else math.sqrt(p_rev_w / p_fwd_w)
    if at_floor:                                             # only an upper bound
        g_lo, g_hi = 0.0, min(1.0, math.sqrt(cal["floor_w"] / p_fwd_w) + eps)
        reasons.append("reverse power at or below the detection floor: upper bound only")
    elif below_cal:                                          # not calibrated there: a band
        g_lo, g_hi = 0.0, min(1.0, math.sqrt(cal["p_min_w"] / p_fwd_w) + eps)
        reasons.append("reverse power below the calibrated range: band only")
    else:
        g_lo, g_hi = max(0.0, g_meas - eps), min(1.0, g_meas + eps)
    s_lo, s_hi, s_pt = vswr(g_lo), vswr(g_hi), vswr(g_meas)
    wide = max(s_pt - s_lo, s_hi - s_pt) > SWR_TOLERANCE      # each side, VSWR is convex
    capped = s_hi >= SWR_CAP                                 # "at least SWR_CAP" is no point value
    if capped:
        reasons.append(f"SWR reaches the display cap {SWR_CAP:g}: lower bound only")
    status = "valid"
    if at_floor or below_cal or wide or capped:
        status = "uncertain"
        if wide:
            reasons.append(f"directivity {cal['directivity_db']} dB limits the result: "
                           f"SWR {s_lo:.2f}..{s_hi:.2f}")
    point = status == "valid"
    rev_cal = not (at_floor or below_cal)            # reverse reading inside the calibration
    return {"status": status, "reasons": reasons, "calibration": cid,
            "p_fwd_w": p_fwd_w, "p_rev_w": p_rev_w if rev_cal else None,
            "p_net_w": p_fwd_w - p_rev_w if rev_cal else None,
            "gamma": round(g_meas, 6) if point else None,
            "gamma_range": (round(g_lo, 6), round(g_hi, 6)),
            "vswr": round(vswr(g_meas), 3) if point else None,
            "vswr_range": (round(s_lo, 3), round(s_hi, 3)),
            "return_loss_db": (round(return_loss_db(g_meas), 2)
                               if point and g_meas > 0 else None),
            "mismatch_loss_db": (round(-10.0 * math.log10(1.0 - g_meas ** 2), 3)
                                 if point and g_meas < 1 else None)}


def envelope(samples_w, *, freq_hz, cal, today: date, saturated, qualified=False) -> dict:
    """Peak (PEP) and mean of calibrated forward-power envelope samples (W).

    invalid: bad, expired or wrong-frequency calibration, saturation, any sample at or
    above p_max_w (the detector may be clipping there, so the peak could be false), no
    samples, non-finite values, or nothing above the floor. Clipping below p_max_w is
    not guessed from the shape (a carrier is flat too): it comes from the detector's
    saturation state, a required argument where only exactly False means "not
    saturated" (None or a missing signal is invalid), and p_max_w must lie below the
    detector's clipping point.
    Otherwise the result is at most uncertain: a maximum of samples is a PEP only once
    the detector bandwidth and sampling are proven with defined test envelopes (#191).
    The caller says so with qualified=True; this module never decides it. A peak on a
    single sample, and samples below p_min_w including those at the floor (counted in
    below_cal; mean and minimum then rest on uncalibrated values), keep it uncertain.
    "Single sample" means the second-highest sample is below half the peak. The mean
    assumes equally spaced samples."""
    try:
        vals = list(samples_w)
    except TypeError:
        vals = None
    empty = {"pep_w": None, "mean_w": None, "min_w": None,
             "n": len(vals) if vals is not None else 0, "below_cal": None}
    reasons = _cal_problems(cal, today, freq_hz)
    reasons += _saturation(saturated)
    if not vals or not all(_finite(v) and v >= 0 for v in vals):
        reasons.append("no samples or non-finite values")
    if reasons:
        return {"status": "invalid", "reasons": reasons, **empty}
    peak = max(vals)
    if peak >= cal["p_max_w"]:
        return {"status": "invalid", "reasons": [f"sample at or above calibration {cal['p_max_w']} W "
                                                 "(possible clipping)"], **empty}
    if not [v for v in vals if v > cal["floor_w"]]:
        return {"status": "invalid", "reasons": ["all samples at or below the floor"], **empty}
    status, reasons = "valid", []
    below = sum(1 for v in vals if v < cal["p_min_w"])
    if below:
        status = "uncertain"
        reasons.append(f"{below} samples below the calibrated range: mean and minimum uncertain")
    if qualified is not True:                    # only exactly True; "False", 1, "no" are not
        status = "uncertain"
        reasons.append("detector bandwidth/sampling not qualified: peak is not yet a PEP")
    top = sorted(vals)[-2:]
    if len(vals) < 2 or top[0] < 0.5 * top[1]:
        status = "uncertain"
        reasons.append("peak rests on a single sample")
    return {"status": status, "reasons": reasons, "pep_w": peak,
            "mean_w": sum(vals) / len(vals), "min_w": min(vals), "n": len(vals), "below_cal": below}
