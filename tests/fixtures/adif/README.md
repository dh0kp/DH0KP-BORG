# Synthetic ADIF fixtures (#46 PoC 2)

The files in this folder were written by hand for `tests/test_adif_interop.py`, following the ADIF specification. No program exported them, and nothing in them was copied from a real log. They contain only Q test callsigns, which are not ITU prefixes, and no personal data.

Like all tests, they are licensed under GPL-3.0-or-later (see `LICENSING.md`). `variant-c-swl-repeater.adi` has no header text, because that form is one of the cases under test. That is why it carries no SPDX line.

| File | Covers |
|---|---|
| `variant-a-typed-crlf.adi` | type indicators (`<call:6:S>`), lower-case tags, CRLF, free-text header, 4- and 6-digit `TIME_ON`, `SUBMODE`, `APP_` fields of another program, foreign QSL fields, an empty field |
| `variant-b-multiline-band-only.adi` | one field per line, `BAND` without `FREQ`, `/P` call, `QSO_DATE_OFF`/`TIME_OFF`, `STATION_CALLSIGN`, `PROP_MODE` |
| `variant-c-swl-repeater.adi` | SWL report, file starting with a tag, repeater via `PROP_MODE=RPT` |
