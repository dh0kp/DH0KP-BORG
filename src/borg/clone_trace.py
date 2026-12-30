# SPDX-License-Identifier: GPL-3.0-or-later
"""Decode the clone edge trace of firmware 0.7.6 (#246) as UART 8N1, both directions.

The node prints, after a clone handshake, one start line and the edges in parts:

    BORG CLONE edges n=<edges> ovf=<0|1> window_us=<us> blau0=<level> braun0=<level>
    BORG CLONE edges part=<i>/<parts> d=<c><dt>,...

`c` is B/b (BLAU, the request towards the radio, to 1/0) or R/r (BRAUN, the radio's answer, to
1/0); `dt` the microseconds since the previous edge of either line (the first since the start).
`parse()` rebuilds the edge list from any text that contains those lines (node_listen output, the
monitor log, a copied page), `decode()` turns one line's edges into bytes by sampling each bit in
its middle, `report()` puts both directions next to the CHIRP sequence (chirp/drivers/uv5r.py,
`_do_ident`): magic, ACK 0x06, 0x02, ident ending 0xDD, ACK.

The decoder only reads what the node recorded; it says nothing about levels between 0 and 1 (the
pads read a digital level) and cannot see an edge the interrupt missed. Stage A until a bench trace.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

BAUD = 9600
ACK = 0x06

_START = re.compile(r"BORG CLONE edges n=(\d+) ovf=([01]) window_us=(\d+) blau0=([01]) braun0=([01])")
_PART = re.compile(r"BORG CLONE edges part=(\d+)/(\d+) d=([BbRr0-9,]*)")
_ITEM = re.compile(r"([BbRr])(\d+)")


class TraceError(ValueError):
    pass


@dataclass
class Trace:
    n: int
    ovf: bool
    window_us: int
    level0: dict                       # {"blau": 0|1, "braun": 0|1}
    edges: list = field(default_factory=list)   # (t_us, line, level), line "blau" or "braun"
    missing_parts: list = field(default_factory=list)

    def line(self, name: str) -> list:
        return [(t, lv) for t, ln, lv in self.edges if ln == name]


def parse(text: str) -> Trace:
    """The last complete-or-partial trace in `text`. TraceError without a start line."""
    starts = list(_START.finditer(text))
    if not starts:
        raise TraceError("no 'BORG CLONE edges n=' line")
    s = starts[-1]
    tr = Trace(n=int(s.group(1)), ovf=s.group(2) == "1", window_us=int(s.group(3)),
               level0={"blau": int(s.group(4)), "braun": int(s.group(5))})
    parts, total = {}, None
    for m in _PART.finditer(text, s.end()):
        i, k = int(m.group(1)), int(m.group(2))
        if total is None:
            total = k
        elif k != total:
            break                      # a later trace's parts
        if i in parts:
            break                      # a repeated part number starts the next trace
        parts[i] = m.group(3)
    total = total or 0
    tr.missing_parts = [i for i in range(1, total + 1) if i not in parts]
    t = 0
    for i in sorted(parts):
        for c, dt in _ITEM.findall(parts[i]):
            t += int(dt)
            tr.edges.append((t, "braun" if c in "Rr" else "blau", 1 if c.isupper() else 0))
    if not tr.missing_parts and len(tr.edges) != tr.n:
        raise TraceError(f"start line says {tr.n} edges, parts hold {len(tr.edges)}")
    return tr


@dataclass
class Byte:
    t_us: int                          # start bit edge
    value: int
    framing_ok: bool                   # stop bit high
    end_us: int                        # end of the stop bit


def _level_at(edges: list, level0: int, t: float) -> int:
    lv = level0
    for te, le in edges:
        if te > t:
            break
        lv = le
    return lv


def decode(edges: list, level0: int, baud: int = BAUD, end_us: int | None = None) -> list:
    """UART 8N1, idle high: a falling edge while idle starts a frame; bits are read in their middle.
    A frame whose stop bit is low is kept with framing_ok False (a break shows as 0x00 so)."""
    bit = 1e6 / baud
    out, busy_until = [], -1.0
    for t0 in (t for t, lv in edges if lv == 0):
        if t0 < busy_until:
            continue                   # a falling edge inside the current frame
        if end_us is not None and t0 + 10 * bit > end_us:
            break                      # frame runs past the recorded window
        v = 0
        for k in range(8):
            v |= _level_at(edges, level0, t0 + (1.5 + k) * bit) << k
        stop = _level_at(edges, level0, t0 + 9.5 * bit)
        out.append(Byte(t_us=int(t0), value=v, framing_ok=stop == 1, end_us=int(t0 + 10 * bit)))
        busy_until = t0 + 9.5 * bit
    return out


def report(tr: Trace, expect: bytes | None = None) -> dict:
    """Both directions decoded, gaps between request bytes, first answer latency, and the first
    step of the CHIRP sequence that is not met (`stops_at`)."""
    req = decode(tr.line("blau"), tr.level0["blau"], end_us=tr.window_us)
    ans = decode(tr.line("braun"), tr.level0["braun"], end_us=tr.window_us)
    gaps = [b.t_us - a.end_us for a, b in zip(req, req[1:])]
    latency = None
    if ans:
        before = [b for b in req if b.end_us <= ans[0].t_us]
        if before:
            latency = ans[0].t_us - before[-1].end_us   # end of the last request byte to the answer
    rq = bytes(b.value for b in req)
    an = bytes(b.value for b in ans)
    if tr.ovf or tr.missing_parts:
        stops = "trace incomplete (overflow or lost parts)"
    elif not req:
        stops = "no request on BLAU"
    elif expect is not None and rq[:len(expect)] != expect:
        stops = f"request differs from {expect.hex()}"
    elif not all(b.framing_ok for b in req):
        stops = "request framing error on BLAU"
    elif not ans:
        stops = "no answer on BRAUN"
    elif an[0] != ACK:
        stops = f"answer {an[0]:02x} is not ACK 06"
    else:
        stops = None
    return {
        "request": rq.hex(), "request_framing_ok": all(b.framing_ok for b in req),
        "gaps_us": gaps, "answer": an.hex(), "answer_framing_ok": all(b.framing_ok for b in ans),
        "latency_us": latency, "edges": len(tr.edges), "ovf": tr.ovf,
        "missing_parts": tr.missing_parts, "stops_at": stops,
    }


# --- test vectors: encode bytes as the node would record their edges -------------------------
def encode(data: bytes, t0: float = 1000.0, gap_us: float = 0.0, baud: int = BAUD) -> list:
    """Edges (t_us, level) of `data` as UART 8N1 from idle high, `gap_us` idle between frames."""
    bit = 1e6 / baud
    edges, t, lv = [], t0, 1
    for byte in data:
        bits = [0] + [(byte >> k) & 1 for k in range(8)] + [1]
        for k, b in enumerate(bits):
            if b != lv:
                edges.append((int(round(t + k * bit)), b))
                lv = b
        t += 10 * bit + gap_us
    return edges


def render(blau: list, braun: list, window_us: int = 1500000, per_line: int = 32,
           blau0: int = 1, braun0: int = 1) -> str:
    """The node's text for two edge lists (for tests and offline replay)."""
    merged = sorted([(t, "B" if lv else "b") for t, lv in blau] + [(t, "R" if lv else "r") for t, lv in braun])
    lines = [f"BORG CLONE edges n={len(merged)} ovf=0 window_us={window_us} blau0={blau0} braun0={braun0}"]
    parts = (len(merged) + per_line - 1) // per_line
    prev = 0
    for p in range(parts):
        items = []
        for t, c in merged[p * per_line:(p + 1) * per_line]:
            items.append(f"{c}{t - prev}")
            prev = t
        lines.append(f"BORG CLONE edges part={p + 1}/{parts} d=" + ",".join(items))
    return "\n".join(lines) + "\n"
