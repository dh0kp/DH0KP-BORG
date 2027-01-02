# AD1C Country Files: bundled CTY.CSV (#31)

`cty.csv` in this directory is the CTY.CSV of the AD1C "Country Files" (https://www.country-files.com/), version `VER20261114`. It is third-party data under its own licence, the MIT (Expat) licence in [`LICENSE.CTY`](LICENSE.CTY). It is not covered by the GPL-3.0-or-later of BORG's own data. The operator decided on 2027-01-02 in #31 that DXCC country data may go into the repository when its licence is clean.

## Where the copy comes from
- country-files.com refuses automated requests from here (HTTP 403), so the file was not fetched from the primary site.
- The copy is taken unchanged from QLog (https://github.com/foldynl/QLog) at tag v0.55.1, commit `fa8e87b770a6404d98824537a397ee323137e087`:
  - `res/data/cty.csv`, git blob `50049ad16d46d57c89207800a3590b1258b80a5f`, 295554 bytes, sha256 `5a5f13a673a2d42ffcd1d9eb298e6aa773463a3a224a6e67ad1f924bc7cf32bc`;
  - `LICENSE.CTY`, sha256 `15a14065ac812cafac73cf5e10ad4b7fbf036097a54e70f86704e55518cf15be`.
- Read via the GitHub API on 2027-01-02. The git blob id of the copy here matches the one in QLog's tree.

## Licence evidence
- `LICENSE.CTY` is the MIT permission text below the line "BIG cty.dat was released on 26 August 2026." The copyright line reads "Copyright (c) 1994-" without a name.
- QLog's `debian/copyright` at the same commit names the holder: "Files: res/data/cty.csv / Copyright: 1994-, Jim Reisert AD1C / License: Expat".
- The same permission text, with the same nameless copyright line, is shipped as the AD1C copyright file by other projects too: zLog (release of 30 November 2026) and Nexus (release of 15 January 2025). It is the file that comes with the AD1C archives.
- Gap: the licence was not read on country-files.com itself, and `LICENSE.CTY` is dated 26 August 2026 while the data says `VER20261114`. The licence text is the same in the copies from 2025 and from November 2026.

## Use
- `--cty bundled` in `python3 -m borg.logbook` and `tools/dxcc_hint.py` reads this file. `borg.logbook.cty` pins its sha256 and refuses a changed file.
- A DXCC entity from a callsign prefix is a hint, never proof of where a station is.
- To update, replace `cty.csv` (and `LICENSE.CTY` if it changed) with a newer release whose licence has been checked, then update the pinned sha256 and version in `borg.logbook.cty`, this file and the upstream registry entry `ad1c-country-files`.
