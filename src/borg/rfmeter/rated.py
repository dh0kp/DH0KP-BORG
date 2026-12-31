# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A measurement checked against the module's power rating (#191), stage A.

measure_rated() is measure() plus an optional rating check; check_rating() adds the
check to a result that measure() already gave. Without a rating, measure_rated()
returns exactly what measure() returns. With one, the result is a copy of the
measurement with four more keys:

- "rating":      the allowed() result for the measured forward power (and the PEP of
  an envelope() result, if one is given), plus the checked "power_w" and "pep_w";
- "rating_ok":   True only when allowed() says ok, every input to it was usable and
  the margin is "within";
- "over_rating": True when the measured forward power or PEP lies above the limit
  that applies at the given temperature;
- "rating_margin": "within", "uncertain" or "over" (None where no limit is known).

A reading is not exact. The calibration record carries no power uncertainty, so the
check uses POWER_UNCERTAINTY (the #191 target of +-10 %) unless the caller passes
power_uncertainty. The upper bound reading * (1 + u) is compared with the limit:
"within" when it is at or below the limit, "uncertain" when the reading is at or below
the limit but the bound is above it, "over" when the reading itself is above it.
Forward power and PEP are each judged; the worse one counts. "uncertain" denies
(rating_ok False, with a reason); over_rating stays True only for "over". An
uncertainty that is not a number 0 <= u <= 1 is not replaced by the default: it
denies, and every reading at or below the limit is then "uncertain".

The measurement's own status, reasons and values are never changed, so a rating can
not make a reading look more valid. An invalid measurement, an invalid envelope or a
peak that is not yet a qualified PEP gives rating_ok False. over_rating is only set
where the limit is known: without a temperature, or with an unknown frequency or
mode, the reading is denied (rating_ok False), not judged. With a design rating the
block says measured False and why. This is a measuring instrument: nothing here
keys, inhibits or controls a transmitter.
"""
from __future__ import annotations

from datetime import date

from . import ratings as R
from .metrics import _finite, measure

POWER_UNCERTAINTY = 0.10        # #191 target +-10 %; not a measured value
_MARGINS = ("within", "uncertain", "over")


def _margin(value, limit, u):
    """within / uncertain / over for one reading; None when either side is unknown."""
    if value is None or limit is None:
        return None
    if value > limit:
        return "over"
    if u is None or value * (1.0 + u) > limit:
        return "uncertain"
    return "within"


def check_rating(result, rating, *, freq_hz, mode, temp_c=None, duty=None, env=None,
                 power_uncertainty=POWER_UNCERTAINTY) -> dict:
    """A copy of the measure() result with "rating", "rating_ok", "over_rating" and
    "rating_margin".

    env is an optional envelope() result of the same transmission; its peak is checked
    as PEP. freq_hz, mode, temp_c and duty go to allowed() unchanged. power_uncertainty
    is the relative uncertainty u of forward power and PEP (0 <= u <= 1).
    """
    out = dict(result) if isinstance(result, dict) else {}
    pre = []
    u = power_uncertainty
    if not _finite(u) or not 0 <= u <= 1:
        pre.append("power uncertainty must be a number 0 <= u <= 1: upper bound unknown")
        u = None
    power = out.get("p_fwd_w")
    if out.get("status") not in ("valid", "uncertain") or power is None:
        pre.append("measurement invalid: forward power not checked")
        power = None
    pep = None
    if env is not None:
        if not isinstance(env, dict) or env.get("status") not in ("valid", "uncertain") \
                or env.get("pep_w") is None:
            pre.append("envelope invalid: PEP not checked")
        else:
            pep = env["pep_w"]
            if env["status"] != "valid":
                pre.append("envelope uncertain: the peak is not a qualified PEP")
    if power is None:
        block = R._deny(list(pre), getattr(rating, "status", None))
    else:
        block = R.allowed(rating, freq_hz=freq_hz, mode=mode, power_w=power, pep_w=pep,
                          duty=duty, temp_c=temp_c)
        if pre:
            block = {**block, "ok": False, "measured": False, "reasons": pre + block["reasons"]}
    block["power_w"], block["pep_w"] = power, pep
    block["uncertainty"] = u
    block["power_upper_w"] = power * (1.0 + u) if power is not None and u is not None else None
    block["pep_upper_w"] = pep * (1.0 + u) if pep is not None and u is not None else None
    found = [m for m in (_margin(power, block["limit_w"], u),
                         _margin(pep, block["pep_limit_w"], u)) if m is not None]
    margin = max(found, key=_MARGINS.index) if found else None
    if margin == "uncertain":
        block = {**block, "ok": False, "measured": False,
                 "reasons": block["reasons"] + ["reading within the limit, but its upper "
                                                "bound with the power uncertainty is above it"]}
    over = margin == "over"
    out["rating"] = block
    out["rating_ok"] = block["ok"] is True and margin == "within"
    out["over_rating"] = over
    out["rating_margin"] = margin
    return out


def measure_rated(p_fwd_w, p_rev_w, *, freq_hz, cal, today: date, saturated, rating=None,
                  mode=None, temp_c=None, duty=None, env=None,
                  power_uncertainty=POWER_UNCERTAINTY) -> dict:
    """measure(), checked against rating when one is given; unchanged without one."""
    result = measure(p_fwd_w, p_rev_w, freq_hz=freq_hz, cal=cal, today=today,
                     saturated=saturated)
    if rating is None:
        return result
    return check_rating(result, rating, freq_hz=freq_hz, mode=mode, temp_c=temp_c,
                        duty=duty, env=env, power_uncertainty=power_uncertainty)
