# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local alerts for rare callsigns and unusual activity, with a duplicate filter (#252).

Pure computation: no I/O, no network, no sending, no audio. An alert is a hint for
the operator on the local screen. It is not a logbook entry: nothing here writes to
#31. A callsign hint stays a candidate until the operator checks it there.

Two kinds of alert:

- `rare_call`: a callsign candidate (`Sighting`) whose reading is sure enough
  (`confidence >= min_confidence`) and that was seen fewer than `rare_below` times
  before, counting the `history` the caller gives and earlier sightings in this
  run. Readings below the confidence are counted as `low_confidence`, not alerted.
- `activity`: a channel hour of a watch ledger (#340, `borg.station.watch`) whose
  active share is at least `factor` times the channel's baseline share, and at
  least `min_ratio`. Only hours with at least `min_observed_s` of observation count:
  an hour that was hardly observed says nothing. A channel without a baseline gets
  no activity alert; there is nothing to compare with.

Duplicate filter: an alert with the same key (kind and callsign, or kind and
channel) as an alert raised less than `dedup_s` earlier is suppressed. The kept
alert counts how many duplicates it suppressed. Sightings are taken in time order.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from ..logbook.model import normalize_call

FORMAT = "borg.station.alerts"
VERSION = "1"
MAX_RECORDS = 100_000
DEFAULTS = {"rare_below": 1, "min_confidence": 0.8, "dedup_s": 3600.0,
            "factor": 3.0, "min_ratio": 0.2, "min_observed_s": 1800.0}


@dataclass(frozen=True)
class Sighting:
    at: datetime
    call: str
    confidence: float
    freq_mhz: float | None = None


def _aware(t, what):
    if not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None:
        raise ValueError(f"{what}: times must be timezone-aware datetimes")
    return t.astimezone(timezone.utc)


def _number(v, what, lo=0.0, hi=math.inf):
    if (not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v)
            or not lo <= v <= hi):
        raise ValueError(f"{what} must be a number within {lo}..{hi}")
    return float(v)


def _params(kw):
    unknown = set(kw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown parameter(s): {', '.join(sorted(unknown))}")
    p = dict(DEFAULTS, **kw)
    if not isinstance(p["rare_below"], int) or isinstance(p["rare_below"], bool) \
            or p["rare_below"] < 1:
        raise ValueError("rare_below must be an integer of at least 1")
    _number(p["min_confidence"], "min_confidence", 0.0, 1.0)
    _number(p["dedup_s"], "dedup_s")
    _number(p["factor"], "factor", 1.0)
    _number(p["min_ratio"], "min_ratio", 0.0, 1.0)
    _number(p["min_observed_s"], "min_observed_s", 1.0)
    return p


def alerts(sightings=(), history=None, ledger=None, baseline=None, **params) -> dict:
    """Alerts for `sightings` (see `Sighting`), `history` ({call: times seen before}),
    a watch `ledger` report and a `baseline` ({channel key: usual active share})."""
    p = _params(params)
    sightings = list(sightings)
    history = dict(history or {})
    baseline = dict(baseline or {})
    if len(sightings) > MAX_RECORDS or len(history) > MAX_RECORDS:
        raise ValueError(f"at most {MAX_RECORDS} records per input")
    seen = {}
    for call, n in history.items():
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise ValueError(f"history[{call!r}] must be a count of at least 0")
        key = normalize_call(call)
        seen[key] = seen.get(key, 0) + n
    for k, v in baseline.items():
        _number(v, f"baseline[{k!r}]", 0.0, 1.0)

    raw = []                           # (at, kind, key, detail)
    low = 0
    checked = []
    for s in sightings:
        if not isinstance(s, Sighting):
            raise ValueError("sightings must be Sighting records")
        checked.append((_aware(s.at, "sighting"), normalize_call(s.call),
                        _number(s.confidence, "confidence", 0.0, 1.0), s))
    for at, call, conf, s in sorted(checked, key=lambda x: x[0]):
        if conf < p["min_confidence"]:
            low += 1
            continue
        before = seen.get(call, 0)
        seen[call] = before + 1
        if before < p["rare_below"]:
            raw.append((at, "rare_call", call,
                        {"call": call, "seen_before": before, "confidence": conf,
                         "freq_mhz": s.freq_mhz}))

    if ledger is not None:
        if not isinstance(ledger, dict) or ledger.get("format") != "borg.station.watch-ledger":
            raise ValueError("ledger must be a borg.station.watch-ledger report")
        for ch, hours in ledger.get("hourly", {}).items():
            base = baseline.get(ch)
            if base is None:
                continue
            for h in hours:
                ratio = h.get("ratio")
                if ratio is None or h["observed_s"] < p["min_observed_s"]:
                    continue
                if ratio >= p["min_ratio"] and ratio >= p["factor"] * base:
                    raw.append((_aware(datetime.fromisoformat(h["hour"]), "hour"), "activity",
                                ch, {"channel": ch, "hour": h["hour"], "ratio": ratio,
                                     "baseline": base, "observed_s": h["observed_s"]}))

    out, last = [], {}
    for at, kind, key, detail in sorted(raw, key=lambda x: (x[0], x[1], x[2])):
        prev = last.get((kind, key))
        if prev is not None and at - prev["_at"] < timedelta(seconds=p["dedup_s"]):
            prev["suppressed"] += 1
            continue
        a = {"kind": kind, "at": at.isoformat(), **detail, "suppressed": 0, "_at": at}
        last[(kind, key)] = a
        out.append(a)
    for a in out:
        del a["_at"]
    return {"format": FORMAT, "version": VERSION, "params": p, "alerts": out,
            "low_confidence": low,
            "note": "local hints only; nothing is sent, nothing is logged in #31"}
