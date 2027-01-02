# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Watch ledger for one receiver (#252): what was observed, when, and how sure.

Pure computation, no I/O, no device access. The inputs are records, the output is a
report as plain data:

- `Span(freq_mhz, start, end, tuning)`: the receiver was on this frequency for this
  time. `tuning` says how that is known: `fixed` (a fixed-frequency watch the
  operator set), `verified` (a channel report read back from the radio during a
  scan) or `unverified` (e.g. the last stored memory, or a scan without channel
  report). One receiver hears one frequency at a time, so spans must not overlap.
- `Activity(start, end, freq_mhz=None)`: a signal was heard (squelch open, a decode,
  an audio event of #20). The frequency is optional and is never taken as proof.
- `Gap(start, end, reason)`: time in which nothing was observed, e.g. a clone
  read (`clone`), a restart or a dropped link. A gap cuts through any span.

`ledger(window_start, window_end, spans, activity, gaps)` returns for the window:

- per channel (frequency) that had a `fixed` or `verified` span: observed, active
  and silent seconds, the number of activity bursts, first and last activity;
- `unobserved_s` and the gaps (with reason) that fall into the window;
- `unassigned`: activity that is not on a usable span (no span, an `unverified`
  span, a different frequency than the span, or inside a gap). It is counted, not
  dropped, and it is never given to a channel;
- `hourly`: per channel and UTC hour, observed and active seconds and their ratio.
  An hour without observation has ratio None: unobserved is not silent.

Activity is clipped to the spans it falls on. The part of an event that is not on a
usable span (outside every span, on an `unverified` span, on another frequency or in
a gap) is booked as unassigned time, so nothing is dropped. Time is counted as a
union: overlapping reports of the same signal (squelch and a decode) are counted once,
so active never exceeds observed. A burst is a group of events that overlap or touch
in time; it counts once per channel it reaches, also when a gap or a span boundary
cuts it, and once in `unassigned` if any of it is unassigned. Times are
timezone-aware datetimes; naive ones are refused.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

FORMAT = "borg.station.watch-ledger"
VERSION = "1"
TUNING = ("fixed", "verified", "unverified")
USABLE = ("fixed", "verified")
MAX_RECORDS = 100_000
FREQ_TOLERANCE_MHZ = 0.0005            # 500 Hz: a stated frequency equals the span's


@dataclass(frozen=True)
class Span:
    freq_mhz: float
    start: datetime
    end: datetime
    tuning: str


@dataclass(frozen=True)
class Activity:
    start: datetime
    end: datetime
    freq_mhz: float | None = None


@dataclass(frozen=True)
class Gap:
    start: datetime
    end: datetime
    reason: str


def _aware(t, what):
    if not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None:
        raise ValueError(f"{what}: time must be a timezone-aware datetime")
    return t.astimezone(timezone.utc)


def _interval(rec, what):
    s, e = _aware(rec.start, what), _aware(rec.end, what)
    if e < s:
        raise ValueError(f"{what}: end before start")
    return s, e


def _freq(f, what):
    if isinstance(f, bool) or not isinstance(f, (int, float)) or not f > 0 or f != f \
            or f == float("inf"):
        raise ValueError(f"{what}: frequency must be a positive number in MHz")
    return float(f)


def _clip(a, b, lo, hi):
    s, e = max(a, lo), min(b, hi)
    return (s, e) if e > s else None


def _minus(intervals, cuts):
    """intervals minus the union of cuts; both lists of (start, end)."""
    out = []
    for s, e in intervals:
        pieces = [(s, e)]
        for cs, ce in cuts:
            nxt = []
            for ps, pe in pieces:
                if ce <= ps or cs >= pe:
                    nxt.append((ps, pe))
                    continue
                if cs > ps:
                    nxt.append((ps, cs))
                if ce < pe:
                    nxt.append((ce, pe))
            pieces = nxt
        out.extend(pieces)
    return out


def _secs(intervals) -> float:
    return sum((e - s).total_seconds() for s, e in intervals)


def _union(intervals):
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _hours(s, e):
    """(hour start, seconds) pieces of [s, e) split at UTC hour boundaries."""
    h = s.replace(minute=0, second=0, microsecond=0)
    while h < e:
        nh = h + timedelta(hours=1)
        part = _clip(s, e, h, nh)
        if part:
            yield h, (part[1] - part[0]).total_seconds()
        h = nh


def _key(f: float) -> str:
    return f"{f:.4f}"


def ledger(window_start, window_end, spans=(), activity=(), gaps=()) -> dict:
    ws, we = _aware(window_start, "window"), _aware(window_end, "window")
    if we <= ws:
        raise ValueError("window: end must be after start")
    if len(spans) + len(activity) + len(gaps) > MAX_RECORDS:
        raise ValueError(f"at most {MAX_RECORDS} records")

    cut_gaps = []
    gap_out = []
    for g in gaps:
        s, e = _interval(g, "gap")
        if not isinstance(g.reason, str) or not g.reason.strip():
            raise ValueError("gap: reason must be named")
        part = _clip(s, e, ws, we)
        if part:
            cut_gaps.append(part)
            gap_out.append({"start": part[0].isoformat(), "end": part[1].isoformat(),
                            "reason": g.reason.strip()})
    cut_gaps = _union(cut_gaps)

    checked = []
    for sp in spans:
        s, e = _interval(sp, "span")
        if sp.tuning not in TUNING:
            raise ValueError(f"span: tuning must be one of {', '.join(TUNING)}")
        checked.append((s, e, _freq(sp.freq_mhz, "span"), sp.tuning))
    checked.sort()
    for (s1, e1, *_), (s2, _e2, *_) in zip(checked, checked[1:]):
        if s2 < e1:
            raise ValueError("spans overlap: one receiver hears one frequency at a time")

    # observed pieces per span (clipped to the window, gaps cut out)
    pieces = []          # (start, end, freq, tuning)
    for s, e, f, tuning in checked:
        part = _clip(s, e, ws, we)
        if part:
            for ps, pe in _minus([part], cut_gaps):
                pieces.append((ps, pe, f, tuning))
    usable = [p for p in pieces if p[3] in USABLE]

    channels: dict[str, dict] = {}
    hourly: dict[str, dict] = {}
    for ps, pe, f, _t in usable:
        ch = channels.setdefault(_key(f), {"freq_mhz": f, "observed_s": 0.0, "active_s": 0.0,
                                           "bursts": 0, "first_activity": None,
                                           "last_activity": None})
        ch["observed_s"] += (pe - ps).total_seconds()
        for h, sec in _hours(ps, pe):
            hourly.setdefault(_key(f), {}).setdefault(h, [0.0, 0.0])[0] += sec

    # 1. activity clipped to the window; an instant decode is a point [s, s]
    events = []          # (start, end, freq or None)
    for a in activity:
        s, e = _interval(a, "activity")
        f = None if a.freq_mhz is None else _freq(a.freq_mhz, "activity")
        part = _clip(s, e, ws, we) if e > s else ((s, s) if ws <= s < we else None)
        if part is not None:
            events.append((part[0], part[1], f))
    # 2. bursts: events that overlap or touch in time form one burst, whatever the
    #    frequency, so a duplicate report (squelch and #20) or a burst cut by a gap
    #    or a span boundary counts once
    order = sorted(range(len(events)), key=lambda i: events[i][:2])
    burst_of, n_bursts, reach = {}, 0, None
    for i in order:
        s, e, _f = events[i]
        if reach is None or s > reach:
            n_bursts += 1
            reach = e
        else:
            reach = max(reach, e)
        burst_of[i] = n_bursts
    # 3. each event split into pieces on usable spans of its frequency and a rest
    assigned: dict[str, list] = {}       # channel -> [(start, end)]
    touched: dict[str, set] = {}         # channel -> burst ids
    rest, rest_bursts = [], set()
    for i, (s, e, f) in enumerate(events):
        on = []
        for ps, pe, pf, _t in usable:
            if f is not None and abs(f - pf) > FREQ_TOLERANCE_MHZ:
                continue
            ov = _clip(s, e, ps, pe) if e > s else ((s, s) if ps <= s < pe else None)
            if ov is None:
                continue
            on.append(ov)
            assigned.setdefault(_key(pf), []).append(ov)
            touched.setdefault(_key(pf), set()).add(burst_of[i])
        left = _minus([(s, e)], on) if e > s else ([] if on else [(s, s)])
        left = [x for x in left if x[1] > x[0] or e == s]
        if left:
            rest.extend(left)
            rest_bursts.add(burst_of[i])
    # 4. time is counted as a union: overlapping reports are not added up
    for k, pieces_k in assigned.items():
        ch, merged = channels[k], _union(pieces_k)
        ch["active_s"] = _secs(merged)
        ch["bursts"] = len(touched[k])
        ch["first_activity"] = merged[0][0].isoformat()
        ch["last_activity"] = merged[-1][1].isoformat()
        for ms, me in merged:
            for h, sec in _hours(ms, me):
                hourly[k][h][1] += sec
    unassigned = {"count": len(rest_bursts), "active_s": _secs(_union(rest))}

    hours = [h for h, _ in _hours(ws, we)]
    for k in hourly:                     # every hour of the window, observed or not
        for h in hours:
            hourly[k].setdefault(h, [0.0, 0.0])
    for ch in channels.values():
        ch["active_s"] = round(ch["active_s"], 3)
        ch["observed_s"] = round(ch["observed_s"], 3)
        ch["silent_s"] = round(max(0.0, ch["observed_s"] - ch["active_s"]), 3)
    unassigned["active_s"] = round(unassigned["active_s"], 3)
    observed = _secs(_union([(p[0], p[1]) for p in pieces]))
    unverified_s = _secs(_union([(p[0], p[1]) for p in pieces if p[3] not in USABLE]))
    return {
        "format": FORMAT, "version": VERSION,
        "window": {"start": ws.isoformat(), "end": we.isoformat(),
                   "seconds": (we - ws).total_seconds()},
        "channels": [channels[k] for k in sorted(channels)],
        "unverified_tuning_s": round(unverified_s, 3),
        "unobserved_s": round((we - ws).total_seconds() - observed, 3),
        "gaps": gap_out,
        "unassigned": unassigned,
        "hourly": {k: [{"hour": h.isoformat(), "observed_s": round(o, 3),
                        "active_s": round(a, 3),
                        "ratio": round(a / o, 4) if o > 0 else None}
                       for h, (o, a) in sorted(v.items())]
                   for k, v in sorted(hourly.items())},
    }
