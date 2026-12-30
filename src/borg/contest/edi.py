# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""EDI (REG1TEST) export, as far as the format is publicly documented.

Two modes:
  shadow (default)  every file is marked HYPOTHETICAL/SHADOW in fields that
                    contest software shows (TName, [Remarks]) and in the file
                    name. Candidates and simulated contacts may appear here.
  submission        refused (SubmissionRefused) unless the release gate
                    (operating_mode, "contest-scoring") is open AND every
                    contact is an operator-confirmed Kind.QSO, not simulated,
                    with a complete exchange. Never contains a shadow marker.
No file is written and nothing is sent: the caller gets a string.
"""
from __future__ import annotations

from datetime import timezone

from .. import release_gates
from ..logbook import Kind
from .engine import ContestResult, Status

SHADOW_MARK = "SHADOW-HYPOTHETICAL-NOT-FOR-SUBMISSION"
# REG1TEST mode codes (TX/RX same mode). Other modes are not mapped.
EDI_MODE = {"SSB": "1", "CW": "2", "AM": "5", "FM": "6"}
HEADER_FIELDS = ("PCall", "PWWLo", "PExch", "PAdr1", "PAdr2", "PSect", "PClub",
                 "RName", "RCall", "SPowe", "SAnte", "SAntH", "MOpe1", "MOpe2")


class SubmissionRefused(Exception):
    """A submission export was refused; the message says why."""


def _clean(name, value) -> str:
    s = "" if value is None else str(value)
    if not s.isascii() or any(ch in s for ch in ";\r\n[]"):
        raise ValueError(f"EDI field {name}: must be ASCII without ';', '[', ']' or line breaks")
    return s


def _is_simulated(e) -> bool:
    src = (e.source or "").lower()
    x = e.extra if isinstance(e.extra, dict) else {}
    return ("sim" in src.split("-") or src.endswith("-sim") or src == "simulation"
            or str(x.get("APP_BORG_SIMULATION", "")).upper() in ("Y", "TRUE", "1")
            or str(x.get("APP_BORG_QSO_MODE", "")).lower() == "autonomous")


def _refuse_submission(result: ContestResult, profile, operating_mode, gate_check):
    if not result.contacts:
        raise SubmissionRefused("no contacts")
    if not profile.scores or profile.edi_band is None:
        raise SubmissionRefused(f"profile {profile.id} is not a scoring contest profile")
    if operating_mode not in release_gates.MODES:
        raise SubmissionRefused(f"operating mode {operating_mode!r} unknown or not given")
    try:
        d = gate_check(operating_mode, "contest-scoring")
        is_open = isinstance(d, release_gates.Decision) and d.open is True
        reason = getattr(d, "reason", "no decision")
    except Exception as exc:  # any gate error counts as closed
        is_open, reason = False, f"gate check failed: {exc}"
    if not is_open:
        raise SubmissionRefused(f"release gate ({operating_mode}, contest-scoring) closed: {reason}")
    bad = []
    for i, c in enumerate(result.contacts):
        e = c.entry
        if e.kind is not Kind.QSO:
            bad.append(f"#{i + 1} kind {getattr(e.kind, 'value', e.kind)} is not an operator-confirmed qso")
        else:
            try:
                e.validated()
            except ValueError as exc:
                bad.append(f"#{i + 1} invalid qso: {exc}")
        if _is_simulated(e):
            bad.append(f"#{i + 1} simulated contact")
        if c.status not in (Status.VALID, Status.DUPE):
            bad.append(f"#{i + 1} status {c.status.value}")
    if bad:
        raise SubmissionRefused("; ".join(bad))


def edi_filename(result: ContestResult, mode: str = "shadow") -> str:
    call = (result.own_call or "NOCALL").replace("/", "_")
    base = f"{call}_{result.profile_id}.edi"
    return f"{SHADOW_MARK}_{base}" if mode == "shadow" else base


def export_edi(result: ContestResult, profile, header: dict | None = None, mode: str = "shadow",
               operating_mode: str | None = None, contest_name: str | None = None,
               gate_check=release_gates.check) -> str:
    if mode not in ("shadow", "submission"):
        raise ValueError("mode must be 'shadow' or 'submission'")
    if (profile.id, profile.version) != (result.profile_id, result.profile_version):
        raise ValueError("result was evaluated with a different profile")
    header = dict(header or {})
    unknown = set(header) - set(HEADER_FIELDS)
    if unknown:
        raise ValueError(f"unknown EDI header fields: {sorted(unknown)}")
    if mode == "submission":
        _refuse_submission(result, profile, operating_mode, gate_check)
        contacts = list(result.contacts)
    else:  # shadow: only things that look like contacts
        contacts = [c for c in result.contacts
                    if c.status not in (Status.NOT_A_CONTACT, Status.INVALID)]
    name = contest_name or profile.title
    if mode == "shadow":
        name = f"{SHADOW_MARK} {name}"
    times = [c.entry.start_utc.astimezone(timezone.utc) for c in contacts]
    tdate = (f"{min(times):%Y%m%d};{max(times):%Y%m%d}" if times else ";")
    header.setdefault("PCall", result.own_call or "")
    header.setdefault("PWWLo", result.own_locator or "")
    lines = ["[REG1TEST;1]", f"TName={_clean('TName', name)}", f"TDate={tdate}"]
    for k in HEADER_FIELDS:
        if k in header:
            lines.append(f"{k}={_clean(k, header[k])}")
        if k == "PExch":
            lines.append(f"PBand={_clean('PBand', profile.edi_band or '')}")
    scored = [c for c in contacts if c.status is Status.VALID]
    odx = result.odx
    lines += [f"CQSOs={len(scored)};1", f"CQSOP={sum(c.points for c in scored)};1",
              f"CToSc={sum(c.points for c in scored)}",
              ("CODXC=" + (f"{odx.entry.call};{odx.locator_rcvd};{round(odx.distance_km)}"
                           if odx else ";;"))]
    lines.append("[Remarks]")
    if mode == "shadow":
        lines += [SHADOW_MARK,
                  "HYPOTHETICAL shadow evaluation by BORG. Not real contest contacts.",
                  "Do not submit. Points are a simplified model, organiser rules apply.",
                  f"Profile {profile.id} v{profile.version}, engine {result.engine_version}."]
    else:
        lines.append(f"Profile {profile.id} v{profile.version}, engine {result.engine_version}.")
    lines.append(f"[QSORecords;{len(contacts)}]")
    for c in contacts:
        e, x = c.entry, (c.entry.extra if isinstance(c.entry.extra, dict) else {})
        t = e.start_utc.astimezone(timezone.utc)
        srx = x.get("SRX")
        stx = x.get("STX")
        fields = [f"{t:%y%m%d}", f"{t:%H%M}", e.call or "",
                  EDI_MODE.get((e.mode or "").upper(), "0"),
                  e.rst_sent or "", f"{int(stx):03d}" if str(stx or "").isdigit() else "",
                  e.rst_rcvd or "", f"{int(srx):03d}" if str(srx or "").isdigit() else "",
                  "", c.locator_rcvd or "", str(c.points), "", "", "",
                  "D" if c.status is Status.DUPE else ""]
        lines.append(";".join(_clean("QSO", f) for f in fields))
    return "\r\n".join(lines) + "\r\n"


# --- reading (#18): EDI text back into logbook candidates, for replay and round trips ---

# PBand text -> ADIF band. Only the bands the profiles know; anything else is reported.
EDI_BAND = {"50 MHz": "6m", "70 MHz": "4m", "144 MHz": "2m", "145 MHz": "2m",
            "432 MHz": "70cm", "435 MHz": "70cm", "1,3 GHz": "23cm", "1.3 GHz": "23cm"}
EDI_MODE_BACK = {v: k for k, v in EDI_MODE.items()}
QSO_FIELDS = 15


class EdiError(ValueError):
    """The EDI text is malformed; the message names the line."""


def parse_edi(text: str, by: str = "edi-import"):
    """(header, entries, info) from REG1TEST text.

    Every QSO line becomes an `Entry` of kind QSO_CANDIDATE with source `by`: an EDI
    file is no operator confirmation, as with ADIF import. The fields the contest engine
    reads go where `evaluate` expects them: STX, SRX, GRIDSQUARE, BAND (from PBand) and
    MY_GRIDSQUARE (from PWWLo) in `extra`. Points, NewExch/NewWWL/NewDXCC and the
    duplicate flag of the file are kept in `extra` as EDI_* fields, never trusted.
    Any malformed line raises EdiError for the whole file (nothing half-read)."""
    from datetime import datetime
    from ..logbook import Entry, Path as LogPath

    if not isinstance(text, str):
        raise EdiError("EDI text must be a string")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines or lines[0].strip() != "[REG1TEST;1]":
        raise EdiError("line 1: [REG1TEST;1] expected")
    header, section, n_decl, records = {}, "header", None, []
    for no, raw in enumerate(lines[1:], start=2):
        line = raw.strip()
        if not line:
            continue
        if not line.isascii():
            raise EdiError(f"line {no}: not ASCII")
        if line.startswith("["):
            if line == "[Remarks]":
                section = "remarks"
            elif line.startswith("[QSORecords;") and line.endswith("]"):
                try:
                    n_decl = int(line[len("[QSORecords;"):-1])
                except ValueError:
                    raise EdiError(f"line {no}: bad [QSORecords;n]") from None
                section = "qso"
            else:
                raise EdiError(f"line {no}: unknown section {line[:40]!r}")
            continue
        if section == "header":
            k, sep, v = line.partition("=")
            if not sep or not k:
                raise EdiError(f"line {no}: key=value expected in the header")
            if k in header:
                raise EdiError(f"line {no}: {k} twice")
            header[k] = v
        elif section == "remarks":
            header.setdefault("_remarks", []).append(line)
        else:
            f = line.split(";")
            if len(f) != QSO_FIELDS:
                raise EdiError(f"line {no}: {len(f)} fields, {QSO_FIELDS} expected")
            records.append((no, f))
    if n_decl is None:
        raise EdiError("no [QSORecords;n] section")
    if n_decl != len(records):
        raise EdiError(f"[QSORecords;{n_decl}] but {len(records)} QSO lines")
    pband = header.get("PBand", "")
    band = EDI_BAND.get(pband)
    own_call = header.get("PCall") or None
    own_loc = header.get("PWWLo") or None
    shadow = SHADOW_MARK in header.get("TName", "") or SHADOW_MARK in header.get("_remarks", [])
    entries = []
    for no, f in records:
        date, hhmm, call, mode, rs, ns, rr, nr, rexch, wwl, pts, nexch, nwwl, ndxcc, dupe = f
        try:
            start = datetime.strptime(date + hhmm, "%y%m%d%H%M").replace(tzinfo=timezone.utc)
        except ValueError:
            raise EdiError(f"line {no}: date/time {date};{hhmm} malformed") from None
        if not call:
            raise EdiError(f"line {no}: call missing")
        extra = {k: v for k, v in (("STX", ns.lstrip("0") or ("0" if ns else "")),
                                   ("SRX", nr.lstrip("0") or ("0" if nr else "")),
                                   ("GRIDSQUARE", wwl), ("BAND", band), ("MY_GRIDSQUARE", own_loc),
                                   ("EDI_RCVD_EXCH", rexch), ("EDI_POINTS", pts), ("EDI_NEW_EXCH", nexch),
                                   ("EDI_NEW_WWL", nwwl), ("EDI_NEW_DXCC", ndxcc), ("EDI_DUPE", dupe))
                 if v}
        try:
            entries.append(Entry(kind=Kind.QSO_CANDIDATE, start_utc=start, call_raw=call, own_call=own_call,
                                 mode=EDI_MODE_BACK.get(mode), rst_sent=rs or None, rst_rcvd=rr or None,
                                 path=LogPath.UNKNOWN, source=by, extra=extra).validated())
        except ValueError as e:
            raise EdiError(f"line {no}: {e}") from None
    info = {"records": len(entries), "band": band, "pband": pband, "shadow": shadow,
            "notes": ([] if band or not pband else [f"PBand {pband!r} not mapped to a band"])
            + ([] if pband else ["no PBand: entries carry no band"])}
    header.pop("_remarks", None)
    return header, entries, info
