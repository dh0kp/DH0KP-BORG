# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Manual logbook entry, the fallback from the first RX on (#30, #31):

    PYTHONPATH=src python3 -m borg.logbook --db PATH add-rx  --utc 2026-12-27T18:30:00Z --freq-mhz 438.95 --mode FM [--note ...]
    PYTHONPATH=src python3 -m borg.logbook --db PATH add-swl --utc ... --freq-mhz ... --mode ... --call CALL [--note ...]
    PYTHONPATH=src python3 -m borg.logbook --db PATH add-heard --utc ... [--freq-mhz ...] [--mode ...] (--text TEXT | --stdin) [--dry-run]
    PYTHONPATH=src python3 -m borg.logbook --db PATH list [--kind rx_event|swl|qso_candidate|qso] [FILTER]
    PYTHONPATH=src python3 -m borg.logbook --db PATH confirm-swl --id ID --operator NAME
    PYTHONPATH=src python3 -m borg.logbook --db PATH correct ID --set FIELD=VALUE [...] [--reason TEXT] [--by NAME] [--dry-run]
    PYTHONPATH=src python3 -m borg.logbook --db PATH backup --out NEWFILE
    PYTHONPATH=src python3 -m borg.logbook --db NEWFILE restore --from BACKUP
    PYTHONPATH=src python3 -m borg.logbook --db PATH export-adif [--out FILE] [--include-unconfirmed-asr] [FILTER]
    PYTHONPATH=src python3 -m borg.logbook --db PATH backfill-dxcc --cty FILE [--refresh]
    PYTHONPATH=src python3 -m borg.logbook --db PATH list-dxcc [--check match|mismatch|unchecked] [FILTER]
    PYTHONPATH=src python3 -m borg.logbook --db PATH stats [--by-month] [--by-country] [--cty FILE] [FILTER]
    PYTHONPATH=src python3 -m borg.logbook --db PATH import-adif FILE [--owner ...] [--cty FILE] [--dry-run]

FILTER (search.Filter): [--call CALL|PATTERN] [--band BAND] [--mode MODE] [--path PATH]
[--since UTC] [--until UTC]; every given criterion must hold.

--cty FILE: a local CTY.DAT or CTY.CSV (AD1C), or the word bundled for the pinned
CTY.CSV in data/cty/ (MIT, see data/cty/SOURCE.md).

Exit codes: 0 done; 1 other error (logbook cannot be opened, entry refused,
duplicate in add-rx/add-swl, backup/restore failed, correction refused or no such
logbook file for correct); 2 usage error (argparse, also a bad or not correctable
--set in correct) or a bad --cty file. import-adif also: 3 the input is not a readable
ADI file (missing, symlink, not a regular file, larger than MAX_ADIF_BYTES, not
ASCII, parse error, no records); 4 done, but one or more records were rejected
and skipped (operator decision 31.12.2026: valid records are imported).

Only `rx_event` and `swl` can be added by hand here; `add-heard` makes them from the
callsign candidates of a transcript (#20), see docs/FIRST_CONTACT_RX.md. `import-adif`
makes `qso_candidate` and `swl` entries from an ADI file (adif.import_into). There is
no command that creates or confirms a QSO. An `rx_event` has no callsign; a heard and identified
station is an `swl`. Times must carry an explicit UTC offset.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import sys
from datetime import datetime, timezone

from borg.ear import ident

from . import (Entry, Kind, Logbook, LogbookError, Path, adif, aggregate, correction,
               countries, heard, search, stats)
from .model import is_valid_owner

MAX_TRANSCRIPT = 10_000
# import-adif reads at most this many bytes; about 20 000 records of a typical log.
MAX_ADIF_BYTES = 5_000_000
EXIT_BAD_INPUT = 3       # import-adif: the file is not a readable ADI file
EXIT_REJECTED = 4        # import-adif: done, rejected records skipped


def _add(lb: Logbook, args, kind: Kind) -> int:
    if kind is Kind.RX_EVENT and args.call:
        print("error: an rx_event has no callsign; use add-swl for an identified station",
              file=sys.stderr)
        return 1
    e = Entry(kind=kind, start_utc=args.utc, end_utc=args.end_utc, rx_mhz=args.freq_mhz,
              mode=args.mode.upper(), call_raw=args.call or None, path=Path(args.path),
              repeater_id=args.repeater_id, notes=args.note, source="manual",
              owner_id=args.owner, locator=args.locator, own_locator=args.own_locator,
              my_rig=args.my_rig, my_antenna=args.my_antenna, country=args.country)
    e = e.validated()
    dup = lb.find_duplicate(e)
    if dup and not args.allow_duplicate:
        print(f"error: duplicate of {dup} (same call, band, mode and minute); "
              f"--allow-duplicate to add anyway", file=sys.stderr)
        return 1
    print(lb.add(e, by=args.by, reason="manual entry (cli)"))
    return 0


def _heard(lb: Logbook, args) -> int:
    """Callsign candidates of a transcript as SWL / RX event entries; never a QSO."""
    text = sys.stdin.read(MAX_TRANSCRIPT + 1) if args.stdin else args.text
    if not text or not text.strip():
        print("error: empty transcript", file=sys.stderr)
        return 1
    if len(text) > MAX_TRANSCRIPT:
        print(f"error: transcript longer than {MAX_TRANSCRIPT} characters", file=sys.stderr)
        return 1
    repeater_ids = ()
    if args.repeaters:
        try:
            repeater_ids = ident.expected_from_profile(args.repeaters)
            if not all(isinstance(x, str) and x.strip() for x in repeater_ids):
                raise ValueError("every repeater id must be non-empty text")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # also JSON that is not an object ([] -> AttributeError) or has no list
            print(f"error: repeater profile: {exc or type(exc).__name__}", file=sys.stderr)
            return 1
    kw = dict(rx_mhz=args.freq_mhz, mode=args.mode.upper() if args.mode else None,
              path=Path(args.path), owner_id=args.owner,
              own_calls=tuple(args.own_call or ()), repeater_ids=tuple(repeater_ids))
    if args.dry_run:
        for e, status in heard.plan(lb, text, args.utc, **kw):   # the rule of heard.record
            conf = "" if e.confidence is None else f"{e.confidence:.3f}"
            note = " ".join((e.notes or "").split())    # no tab or newline in a TSV cell
            print("\t".join((status, e.kind.value, e.call or "", conf, note)))
        return 0
    for eid in heard.record(lb, text, args.utc, **kw):
        print(eid)
    return 0


def _confirm_swl(lb: Logbook, args) -> int:
    e = lb.confirm_swl(args.id, args.operator)
    print(f"{e.id}\tconfirmed by {e.call_checked_by}")
    return 0


CORRECT_HEADER = ("field", "old", "new")


def _correct(lb: Logbook, args) -> int:
    """Correction through Logbook.correct(): the previous state stays in the
    revision history. A dry run works on the read-only snapshot from main()."""
    old, new, rows = correction.apply(lb, args.id, args.changes, by=args.by,
                                      reason=args.reason)
    print("\t".join(CORRECT_HEADER))
    for row in rows:
        print("\t".join(row))
    if not rows:
        print(f"# no change: {args.id} already has these values; nothing written")
        return 0
    if old.call_checked_by and not new.call_checked_by:
        print(f"# the callsign check by {old.call_checked_by} is removed; "
              f"confirm-swl again after checking the new callsign")
    if adif.unconfirmed_machine(new):
        print(f"# source {new.source}: still unconfirmed, left out of export-adif "
              f"until confirm-swl")
    if args.dry_run:
        print("# dry run: nothing written")
    else:
        rev = lb.history(args.id)[-1]["rev"]
        print(f"# corrected {args.id}: revision {rev}, previous state kept")
    return 0


def _owner_filter(entries, owner):
    """--owner filter; entries without owner_id count as 'station'."""
    if owner is None:
        return list(entries)
    return [e for e in entries if (e.owner_id or "station") == owner]


def _add_filter_args(p) -> None:
    """Search/filter options shared by list, list-dxcc, stats and export-adif."""
    p.add_argument("--call", help="callsign, or a pattern with * and ? (normalized call)")
    p.add_argument("--band", type=str.lower, choices=search.BAND_CHOICES,
                   help="ADIF band name, or 'unknown'")
    p.add_argument("--mode", dest="filter_mode", metavar="MODE",
                   help="mode as logged (case-insensitive), or 'unknown'")
    p.add_argument("--path", dest="filter_path", choices=[x.value for x in Path])
    p.add_argument("--since", help="start at or after: YYYY-MM-DD (00:00 UTC) or ISO 8601 "
                                   "with offset")
    p.add_argument("--until", help="start before: YYYY-MM-DD (00:00 UTC) or ISO 8601 "
                                   "with offset")
    p.add_argument("--country", dest="filter_country", metavar="CODE",
                   help="recorded country (ISO code of the country catalog), or 'none'")


def _filter(args) -> search.Filter:
    """The checked filter of the options above; raises ValueError."""
    return search.Filter(call=args.call, band=args.band, mode=args.filter_mode,
                         path=args.filter_path, since=args.since,
                         until=args.until,
                         country=getattr(args, "filter_country", None)).checked()


def _selected(lb: Logbook, args):
    """Entries of --kind, --owner and the search filter."""
    kind = Kind(args.kind) if getattr(args, "kind", None) else None
    return search.select(_owner_filter(lb.entries(kind), args.owner), args.filter)


def _load_cty(path):
    """CtyTable from a local CTY.DAT or CTY.CSV, or None after printing the error."""
    from .cty import CtyError, CtyTable
    try:
        return CtyTable.load(path)
    except (OSError, CtyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return None


def _backfill(lb: Logbook, table, refresh: bool) -> int:
    r = lb.backfill_dxcc_hints(table, refresh=refresh)
    print(f"stored DXCC hints: {r['added']}, refreshed: {r['refreshed']} "
          f"(no match: {r['no_match']}); {table.source}")
    return 0


def _owner_arg(value: str) -> str:
    """argparse type for --owner where it is checked before the logbook opens."""
    if not is_valid_owner(value):
        raise argparse.ArgumentTypeError("must be 'station' or a pseudonymous user id u-…")
    return value


def _read_adif(path: str):
    """Text of a local ADI file, or None after printing the error. The file itself
    must not be a symlink (O_NOFOLLOW), must be a regular file (no FIFO or device,
    O_NONBLOCK) of at most MAX_ADIF_BYTES, ASCII, and parse with at least one record."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        print(f"error: cannot open {path} ({type(exc).__name__}); a symlink is not followed",
              file=sys.stderr)
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            print(f"error: {path} is not a regular file", file=sys.stderr)
            return None
        with os.fdopen(fd, "rb") as f:
            fd = None
            data = f.read(MAX_ADIF_BYTES + 1)     # bounded even if the file grows
    except OSError as exc:
        print(f"error: cannot read {path} ({type(exc).__name__})", file=sys.stderr)
        return None
    finally:
        if fd is not None:
            os.close(fd)
    if len(data) > MAX_ADIF_BYTES:
        print(f"error: {path} is larger than {MAX_ADIF_BYTES} bytes", file=sys.stderr)
        return None
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        print(f"error: {path} is not ASCII; ADI lengths are byte counts (ADX is not supported)",
              file=sys.stderr)
        return None
    try:
        records = adif.parse(text)    # whole-file check; adif.plan parses it again
    except ValueError as exc:
        print(f"error: {path} is not a readable ADI file: {exc}", file=sys.stderr)
        return None
    if not records:
        print(f"error: {path} has no ADIF records", file=sys.stderr)
        return None
    return text


def _cell(value) -> str:
    """File values are free text: no tab or newline in a TSV cell."""
    return " ".join((value or "").split())


LIST_DXCC_HEADER = ("id", "kind", "call", "hint_entity", "hint_prefix", "hint_dxcc",
                    "adif_dxcc", "adif_country", "check", "cty_version")


def _list_dxcc(lb: Logbook, args) -> int:
    """Stored DXCC hints next to the file's DXCC/COUNTRY. Empty cells: no value."""
    hints = lb.dxcc_hints(args.check)
    print("\t".join(LIST_DXCC_HEADER))
    for e in _selected(lb, args):
        h = hints.get(e.id)
        if h is None:
            continue
        print(_hint_row(e.id, e, h))
    print(LIST_DXCC_NOTE)
    return 0


LIST_DXCC_NOTE = ("# hint from the callsign prefix (CTY data), not a verified country; "
                  "the file's DXCC/COUNTRY are shown as given")


def _hint_row(eid, e, h) -> str:
    cells = (eid, e.kind.value, h.call, h.entity, h.prefix,
             None if h.dxcc_number is None else str(h.dxcc_number),
             h.adif_dxcc, h.adif_country, h.adif_check, h.cty_version)
    return "\t".join(_cell(c) for c in cells)


IMPORT_HEADER = ("record", "status", "kind", "call", "reason")


def _import(lb: Logbook, args, text: str) -> int:
    """ADI file into the logbook through adif.plan / adif.import_into with
    skip_rejected=True: new records in one transaction, rejected ones listed and
    skipped. A dry run works on the read-only snapshot that main() opened, so
    nothing is written."""
    steps = adif.plan(lb, text, args.owner)      # text and owner were checked in main()
    print("\t".join(IMPORT_HEADER))
    count = {"new": 0, "duplicate": 0, "rejected": 0}
    for n, status, e, reason in steps:
        count[status] += 1
        print("\t".join((str(n), status, e.kind.value if e else "", _cell(e.call if e else ""),
                         _cell(reason))))
    print(f"# new: {count['new']}  duplicate: {count['duplicate']}  "
          f"rejected: {count['rejected']}")
    # Into the snapshot on a dry run.
    adif.import_into(lb, text, owner_id=args.owner, skip_rejected=True)
    print("# dry run: nothing written" if args.dry_run
          else f"# imported {count['new']} entries")
    if lb.cty is not None:
        hints = lb.dxcc_hints()
        print()
        print("\t".join(LIST_DXCC_HEADER))
        stored = mismatch = 0
        for _n, status, e, _r in steps:
            eid = lb.find_duplicate(e) if status == "new" else None
            h = hints.get(eid) if eid else None
            if h is None:
                continue
            stored += 1
            mismatch += h.adif_check == "mismatch"
            print(_hint_row("" if args.dry_run else eid, e, h))
        print(LIST_DXCC_NOTE)
        print(f"# DXCC hints {'computed' if args.dry_run else 'stored'}: {stored}; "
              f"ADIF DXCC/COUNTRY vs hint mismatch: {mismatch}; {lb.cty.source}")
    if count["rejected"]:
        print(f"warning: {count['rejected']} record(s) rejected and "
              f"{'would be ' if args.dry_run else ''}skipped; see the lines with status "
              f"'rejected'", file=sys.stderr)
        return EXIT_REJECTED
    return 0


def _list(lb: Logbook, args) -> int:
    for e in _selected(lb, args):
        conf = "" if e.confidence is None else f"{e.confidence:.3f}"
        freq = "" if e.rx_mhz is None else f"{e.rx_mhz:.6f}"
        print("\t".join((e.id, e.kind.value, e.start_utc.isoformat(), e.band or "", freq,
                         e.mode or "", e.call or "", e.path.value, e.source, conf,
                         e.owner_id or "station")))
    return 0


def _export(lb: Logbook, args) -> int:
    es = _selected(lb, args)
    text = adif.export(es, include_unconfirmed_machine=args.include_unconfirmed_asr,
                       hints=lb.dxcc_hints())
    skipped = sum(1 for e in es if adif.unconfirmed_machine(e))
    if skipped and not args.include_unconfirmed_asr:
        print(f"note: {skipped} unconfirmed asr swl entries left out; confirm-swl to confirm, "
              f"--include-unconfirmed-asr to export anyway", file=sys.stderr)
    if args.out:
        with open(args.out, "w", encoding="ascii", newline="") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return 0


def _stats(lb: Logbook, args) -> int:
    """Local statistics for the operator; not an export (see ADR-0009)."""
    table = None
    if args.cty:                      # load first: a bad file prints nothing but the error
        table = _load_cty(args.cty)
        if table is None:
            return 2
    es = _selected(lb, args)
    print("\t".join(stats.HEADER))
    for r in stats.rows(es, by_month=args.by_month):
        print(r.tsv())
    s = stats.summary(es)
    print(f"# received (rx_event+swl): {s['received']}  candidates: "
          f"{s['totals']['qso_candidate']}  confirmed QSOs: {s['qso_operator_confirmed']}  "
          f"QSL received: {s['qsl_received']}")
    if args.by_country:
        cat = countries.load()
        print()
        print("\t".join(stats.COUNTRY_HEADER))
        for r in stats.country_rows(es):
            print("\t".join(map(str, r)))
        cov = stats.country_coverage(es, cat)
        for name, c in cov.items():
            extra = ""
            if c["not_counted_seen"]:
                extra = f"  not counted: {','.join(c['not_counted_seen'])}"
            print(f"# countries {name}: {c['counted']} of {c['denominator']}{extra}")
        print(f"# country as recorded by the operator, catalog version {cat['version']}; "
              "a DXCC entity is not a country")
    if table is not None:
        print()
        print("\t".join(stats.ENTITY_HEADER))
        for r in stats.entity_rows(es, table):
            print(r.tsv())
        cov = stats.dxcc_coverage(es, table)
        print("# DXCC entities (hint) " + ", ".join(
            f"{name}: {c['counted']} of {c['denominator']}" for name, c in cov.items())
            + f"; counted by DXCC {cov['received']['basis']}")
        print(f"# entity from callsign prefix: a hint, not proof of location; {table.source}")
    h = stats.hint_summary(es, lb.dxcc_hints())
    if h["stored"]:
        print(f"# stored DXCC hints: {h['stored']} of {h['with_call']} entries with a callsign "
              f"(no match: {h['no_match']}); ADIF DXCC/COUNTRY vs hint: {h['mismatch']} "
              f"mismatch, {h['match']} match, {h['unchecked']} unchecked")
    return 0


def _aggregate(lb: Logbook, args) -> int:
    """Counts-only document (contract borg.logbook.aggregate v1). Not a publication."""
    doc = aggregate.build(_owner_filter(lb.entries(), args.owner),
                          generated_utc=datetime.now(timezone.utc), min_cell=args.min_cell)
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as exc:
            print(f"error: cannot write {args.out}: {exc}", file=sys.stderr)
            return 1
    else:
        sys.stdout.write(text)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="borg.logbook", description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True, help="SQLite logbook file (created if missing)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("add-rx", "add-swl"):
        p = sub.add_parser(name)
        p.add_argument("--utc", required=True, help="start, ISO 8601 with offset, e.g. ...Z")
        p.add_argument("--end-utc")
        p.add_argument("--freq-mhz", required=True, type=float, help="receive frequency")
        p.add_argument("--mode", required=True)
        p.add_argument("--call", required=(name == "add-swl"), help="heard callsign (swl only)")
        p.add_argument("--path", default=Path.UNKNOWN.value, choices=[x.value for x in Path])
        p.add_argument("--repeater-id")
        p.add_argument("--locator", help="locator of the heard station, 4/6 characters, only if known")
        p.add_argument("--own-locator", help="own locator, 4/6 characters")
        p.add_argument("--my-rig", help="own receiver as logged (ADIF MY_RIG), only if known")
        p.add_argument("--my-antenna", help="own antenna as logged (ADIF MY_ANTENNA), only if known")
        p.add_argument("--country", help="country of the heard station, ISO code of the country "
                       "catalog, only if known; never taken from the prefix (refused for add-rx: "
                       "an rx_event has no identified station)")
        p.add_argument("--note")
        p.add_argument("--by", default="operator")
        p.add_argument("--allow-duplicate", action="store_true")
        p.add_argument("--owner", help="pseudonymous owner u-… or 'station' (default: station)")
        if name == "add-swl":
            p.add_argument("--cty", help="local CTY.DAT or CTY.CSV (AD1C) file, or 'bundled' for data/cty/cty.csv: store the DXCC hint")
    p = sub.add_parser("add-heard", help="SWL / RX event entries from the callsign candidates "
                                         "of a transcript (never a QSO)")
    p.add_argument("--utc", required=True, help="when it was heard, ISO 8601 with offset")
    p.add_argument("--freq-mhz", type=float, help="receive frequency")
    p.add_argument("--mode")
    p.add_argument("--path", default=Path.UNKNOWN.value, choices=[x.value for x in Path])
    p.add_argument("--owner", help="pseudonymous owner u-… or 'station' (default: station)")
    p.add_argument("--own-call", action="append",
                   help="own callsign for the role in the note (repeatable)")
    p.add_argument("--repeaters", help="repeaters.v1 profile: repeater ids for the role in the note")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--text", help="the transcript")
    src.add_argument("--stdin", action="store_true", help="read the transcript from stdin")
    p.add_argument("--dry-run", action="store_true",
                   help="show the entries with new/duplicate, store nothing and create no file")
    p.add_argument("--cty", help="local CTY.DAT or CTY.CSV (AD1C) file, or 'bundled' for data/cty/cty.csv: store the DXCC hint")
    p = sub.add_parser("list")
    p.add_argument("--kind", choices=[k.value for k in Kind])
    p.add_argument("--owner", help="only entries of this owner ('station' includes unowned)")
    _add_filter_args(p)
    p = sub.add_parser("confirm-swl", help="operator confirms the heard callsign of an swl "
                                           "entry (it stays an swl entry, never a QSO)")
    p.add_argument("--id", required=True)
    p.add_argument("--operator", required=True)
    p = sub.add_parser("correct", help="correct fields of an entry; the previous state is "
                                       "kept in the revision history")
    p.add_argument("id", metavar="ENTRY_ID")
    p.add_argument("--set", dest="sets", action="append", required=True,
                   metavar="FIELD=VALUE",
                   help=f"repeatable; FIELD one of {', '.join(correction.CORRECTABLE)}; "
                        f"an empty VALUE clears the field; times ISO 8601 with offset")
    p.add_argument("--reason", default="manual correction (cli)",
                   help="why; stored in the revision history")
    p.add_argument("--by", default="operator", help="who corrects; stored in the history")
    p.add_argument("--dry-run", action="store_true",
                   help="show the changes, store nothing and create no file")
    p = sub.add_parser("backup", help="copy the logbook to a new file and verify the copy")
    p.add_argument("--out", required=True, help="new file; an existing one is never overwritten")
    p = sub.add_parser("restore", help="restore a verified backup into --db, which must not exist")
    p.add_argument("--from", dest="source", required=True, help="backup file (only read)")
    p = sub.add_parser("export-adif")
    p.add_argument("--out")
    p.add_argument("--include-unconfirmed-asr", action="store_true",
                   help="also export swl entries from transcripts that no operator confirmed")
    p.add_argument("--owner", help="only entries of this owner ('station' includes unowned)")
    _add_filter_args(p)
    p = sub.add_parser("stats", help="local counts by kind, band, mode and path "
                                     "(for the operator; not an export)")
    p.add_argument("--kind", choices=[k.value for k in Kind])
    p.add_argument("--by-month", action="store_true", help="group by UTC month as well")
    p.add_argument("--by-country", action="store_true",
                   help="also count by the recorded country and show coverage of the catalog")
    p.add_argument("--owner", help="only entries of this owner ('station' includes unowned)")
    p.add_argument("--cty", help="local CTY.DAT or CTY.CSV (AD1C) file, or 'bundled' for data/cty/cty.csv: also count by DXCC entity hint")
    _add_filter_args(p)
    p = sub.add_parser("backfill-dxcc", help="store the DXCC hint for entries that have none "
                                             "(idempotent)")
    p.add_argument("--cty", required=True, help="local CTY.DAT or CTY.CSV (AD1C) file, or 'bundled' for data/cty/cty.csv")
    p.add_argument("--refresh", action="store_true",
                   help="also recompute hints made from a CTY file with another sha256")
    p = sub.add_parser("list-dxcc", help="stored DXCC hints next to the file's DXCC/COUNTRY")
    p.add_argument("--check", choices=["match", "mismatch", "unchecked"],
                   help="only entries with this ADIF comparison result")
    p.add_argument("--kind", choices=[k.value for k in Kind])
    p.add_argument("--owner", help="only entries of this owner ('station' includes unowned)")
    _add_filter_args(p)
    p = sub.add_parser("import-adif", help="import an ADI file as qso_candidate / swl entries "
                                           "(duplicates and rejected records skipped)")
    p.add_argument("file", help=f"local ADI file, at most {MAX_ADIF_BYTES} bytes; "
                                f"a symlink is refused")
    p.add_argument("--owner", type=_owner_arg,
                   help="pseudonymous owner u-… or 'station' for every entry (default: station)")
    p.add_argument("--cty", help="local CTY.DAT or CTY.CSV (AD1C) file, or 'bundled' for data/cty/cty.csv: store the DXCC hint and show "
                                 "mismatches with the file's DXCC/COUNTRY")
    p.add_argument("--dry-run", action="store_true",
                   help="show new/duplicate/rejected per record, store nothing and create no file")
    p = sub.add_parser("aggregate", help="counts-only JSON for the #25 privacy gate; "
                                         "never approved for publication by itself")
    p.add_argument("--out")
    p.add_argument("--min-cell", type=int, default=aggregate.DEFAULT_MIN_CELL)
    p.add_argument("--owner", help="only entries of this owner ('station' includes unowned)")
    args = ap.parse_args(argv)
    args.filter = None
    if args.cmd in ("list", "list-dxcc", "stats", "export-adif"):
        try:
            args.filter = _filter(args)  # before the logbook opens: a bad filter changes nothing
        except ValueError as exc:
            ap.error(str(exc))
    if args.cmd == "correct":
        try:
            args.changes = correction.parse_sets(args.sets)  # before the logbook opens
        except ValueError as exc:
            ap.error(str(exc))
        if not args.reason.strip() or not args.by.strip():
            ap.error("--reason and --by must not be empty")
    if args.cmd == "restore":                 # before --db is opened: it must not exist
        try:
            n = Logbook.restore(args.source, args.db)
        except Exception as exc:  # LogbookError, OSError, sqlite3 errors
            print(f"error: cannot restore: {exc}", file=sys.stderr)
            return 1
        print(f"restored {n} entries into {args.db}")
        return 0
    if args.cmd == "correct" and not os.path.isfile(args.db):
        print(f"error: cannot correct: {args.db} is not a file", file=sys.stderr)
        return 1
    if args.cmd == "backup" and not os.path.isfile(args.db):
        print(f"error: cannot back up: {args.db} is not a file", file=sys.stderr)
        return 1
    table = None
    if args.cmd in ("add-swl", "add-heard", "backfill-dxcc", "import-adif") and args.cty:
        table = _load_cty(args.cty)  # before the logbook is opened: a bad file changes nothing
        if table is None:
            return 2
    text = None
    if args.cmd == "import-adif":
        text = _read_adif(args.file)  # before the logbook is opened, as the CTY file
        if text is None:
            return EXIT_BAD_INPUT
    try:
        # A dry run works on a read-only snapshot: it never creates, migrates or
        # changes the logbook file.
        # A backup reads the same way and never creates the source file.
        lb = (Logbook.snapshot(args.db) if getattr(args, "dry_run", False) or args.cmd == "backup"
              else Logbook(args.db))
    except Exception as exc:  # LogbookError, OSError, sqlite3 errors
        print(f"error: cannot open logbook: {exc}", file=sys.stderr)
        return 1
    if args.cmd != "backfill-dxcc":
        lb.cty = table               # add-swl / add-heard / import-adif store the hint
    try:
        if args.cmd == "add-rx":
            return _add(lb, args, Kind.RX_EVENT)
        if args.cmd == "add-swl":
            return _add(lb, args, Kind.SWL)
        if args.cmd == "add-heard":
            return _heard(lb, args)
        if args.cmd == "confirm-swl":
            return _confirm_swl(lb, args)
        if args.cmd == "correct":
            return _correct(lb, args)
        if args.cmd == "list":
            return _list(lb, args)
        if args.cmd == "backup":
            try:
                n = lb.backup(args.out)
            except (LogbookError, OSError, sqlite3.Error) as exc:
                print(f"error: cannot back up: {exc}", file=sys.stderr)
                return 1
            print(f"backup of {n} entries verified: {args.out}")
            return 0
        if args.cmd == "aggregate":
            return _aggregate(lb, args)
        if args.cmd == "backfill-dxcc":
            return _backfill(lb, table, args.refresh)
        if args.cmd == "list-dxcc":
            return _list_dxcc(lb, args)
        if args.cmd == "stats":
            return _stats(lb, args)
        if args.cmd == "import-adif":
            return _import(lb, args, text)
        return _export(lb, args)
    except (LogbookError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        lb.close()


if __name__ == "__main__":
    sys.exit(main())
