# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A measurement checked against the module's power rating (#191), stage A.

measure_rated() is measure() plus an optional rating check; check_rating() adds the
check to a result that measure() already gave. Without a rating, measure_rated()
returns exactly what measure() returns. With one, the result is a copy of the
measurement with three more keys:

- "rating":      the allowed() result for the measured forward power (and the PEP of
  an envelope() result, if one is given), plus the checked "power_w" and "pep_w";
- "rating_ok":   True only when allowed() says ok and every input to it was usable;
- "over_rating": True when the measured forward power or PEP lies above the limit
  that applies at the given temperature.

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
from .metrics import measure


def check_rating(result, rating, *, freq_hz, mode, temp_c=None, duty=None, env=None) -> dict:
    """A copy of the measure() result with a "rating" block, "rating_ok" and "over_rating".

    env is an optional envelope() result of the same transmission; its peak is checked
    as PEP. freq_hz, mode, temp_c and duty go to allowed() unchanged.
    """
    out = dict(result) if isinstance(result, dict) else {}
    pre = []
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
    over = False
    if power is not None and block["limit_w"] is not None and power > block["limit_w"]:
        over = True
    if pep is not None and block["pep_limit_w"] is not None and pep > block["pep_limit_w"]:
        over = True
    out["rating"] = block
    out["rating_ok"] = block["ok"] is True and not over
    out["over_rating"] = over
    return out


def measure_rated(p_fwd_w, p_rev_w, *, freq_hz, cal, today: date, saturated, rating=None,
                  mode=None, temp_c=None, duty=None, env=None) -> dict:
    """measure(), checked against rating when one is given; unchanged without one."""
    result = measure(p_fwd_w, p_rev_w, freq_hz=freq_hz, cal=cal, today=today,
                     saturated=saturated)
    if rating is None:
        return result
    return check_rating(result, rating, freq_hz=freq_hz, mode=mode, temp_c=temp_c,
                        duty=duty, env=env)
