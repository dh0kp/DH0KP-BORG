# Upstream registry and reuse matrix (#46)

Data: `contracts/upstream-registry.v1.json`. Rules: [ADR-0005](adr/0005-upstream-registry-and-reuse-gates.md).

As of 2027-01-02, **29 of 49 entries are `discovered`.** Thirteen are `evaluated` (see [Evaluated entries](#evaluated-entries)), one is `integrated` (Astro, #25) and six are `approved-for-simulation`:
- **ESP-IDF** (#124): licence (Apache-2.0) checked against the LICENSE file of the pinned tree, used unmodified at build time only.
- **ESP-USB usb_host_uac** (#23): licence (Apache-2.0) checked against the LICENSE file of the pinned archive. It is vendored in `firmware/borg-node/components/usb_host_uac`, with a replaced `CMakeLists.txt` and a BORG patch to `uac_host.c` (see `README.BORG.md` there and the next section). Because of that patch the entry is classed as `fork` (ADR-0005, rank 4): the justification and the upstream update plan are in its notes.
- **CHIRP** (#207): licence checked at the pinned commit, used unmodified as an optional library to decode radio images offline (see below).
- **AD1C Country Files** (`ad1c-country-files`, #31): CTY.CSV `VER20261114` bundled unchanged in `data/cty/`, MIT (Expat) per the AD1C copyright file `LICENSE.CTY` and QLog's `debian/copyright` (holder Jim Reisert AD1C). Taken from QLog v0.55.1, because country-files.com refuses automated requests (HTTP 403). The sha256 is pinned in `borg.logbook.cty`; origin and gaps in `data/cty/SOURCE.md`.

- **Hamlib** and **Dire Wolf** (`approved-for-simulation`, #46): licence checked against the licence files at the pinned upstream tags 4.5.5 (commit `6eecd3d0…8068`) and 1.7 (commit `de293a1f…cdf4`) and at the newer tags 4.7.2 and 1.8.1. The licence files are byte-identical and the notices are the same at both tags, so the licence does not differ between the CI version and the latest release. The Ubuntu noble copyright files of both source packages agree (links in the registry evidence). Hamlib is LGPL-2.1-or-later for the library and GPL-2.0-or-later for `rigctld`/`rotctld`. Dire Wolf is GPL-2.0-or-later: its LICENSE file is the GPL-2.0 text, and the source notices say "or (at your option) any later version". Its `external/` directory bundles third-party code with its own terms (geotranz, regex LGPL-2.1-or-later, BSD-or-GPL-2.0-or-later files from Cygwin, hidapi); BORG neither links nor redistributes it, so the entry names only the project licence. Both are compatible with GPL-3.0-or-later. Both are used only as separate programs (PoCs 1 and 3) over a process boundary, and only in the hosted CI. The hosted CI runs on the fixed image `ubuntu-24.04` (not `ubuntu-latest`) and installs exact package versions: `libhamlib-utils=4.5.5-3.2build2` (upstream 4.5.5) and `direwolf=1.7+dfsg-2build2` (upstream 1.7). Both entries record these as `pinned_version` and `ci_package` (see below). **Simulation evidence:** hosted CI run [52972153549](https://github.com/dh0kp/DH0KP-BORG/actions/runs/52972153549) on `main` (head `f5c30586`, after the merges of #291 and #293, image `ubuntu-24.04`). Its install log unpacks `libhamlib-utils` and `libhamlib4t64` `4.5.5-3.2build2` and `direwolf` `1.7+dfsg-2build2`. The unittest step ends with `Ran 1637 tests` and `OK (skipped=2)`; both skips are the CHIRP tests. Reported `ok` against the pinned packages: for Hamlib `RealRigctldTests` and `RealRotctldTests` (2 tests, dummy model `-m 1` on 127.0.0.1), for Dire Wolf `DireWolfAtestTests`, `DireWolfPathTests` and `DireWolfIqTests` (5 tests, `atest`/`gen_packets` on WAV files). Run 52968997492 (head `7f0ce005`, the #293 merge) shows the same. On this evidence both entries are `approved-for-simulation`, so `may_integrate()` is true for them: hardware-free use as a separate program, in the hosted CI only. They list no `vendored_paths`, so no Hamlib or Dire Wolf source may be copied into the repo; that would need its own entry and licence check. They are not `integrated` (no `ci` evidence) and not bench-verified; simulation never counts as bench evidence.

### CI package pins (`ci_package`)
- **Field:** the optional `ci_package` `{runner, package, version, source}` records the distribution package the hosted CI installs. `borg.upstream.validate_entry()` requires all four as non-empty strings and no other keys, a fixed runner `ubuntu-NN.NN`, a Debian package name, an exact Debian version (no ranges or wildcards) and `version` equal to `pinned_version`.
- **Check:** `tests/test_upstream.py` (`CiWorkflowMatchesRegistry`) reads `.github/workflows/ci.yml` as text. Every `runs-on:` must be the registry's runner, the one `apt-get install` line must name exactly the `ci_package` packages as `package=version`, and every `uses:` action must be pinned to a 40-character commit SHA.
- **Why exact apt pins:** if Ubuntu replaces a version in the archive, `apt-get install` fails loudly, and the CI never runs silently against an unregistered version. The fix is then a deliberate update of `ci.yml` and the registry together. The noble release has no update for either package (see below), so the pins are stable for now.
- **Source of the versions (2026-12-31):** Launchpad `getPublishedBinaries` for noble/amd64 (status Published) and the `Packages` indexes of `noble`, `noble-updates` and `noble-security` on archive.ubuntu.com. Both packages are only in the noble release pocket (universe). packages.ubuntu.com could not be read (expired certificate).

No other upstream code is used.

## Vendored code
Third-party source kept in this repo is checked by `borg.upstream.check_vendored()`, run by `tests/test_upstream.py` (`VendoredCodeTests`). It reads only file names and text from the git-tracked files; it does not build or run anything.

- **Vendored directory:** a directory directly under a directory named `components`; any directory with its own `LICENSE*`, `LICENCE*`, `COPYING*`, `NOTICE*` or `idf_component.yml`/`.yaml` (the repository root and `LICENSES/` hold BORG's own texts and are left out); a git submodule from `.gitmodules`. Our own firmware code therefore belongs in `main/`, not in `components/`. Untracked files are not seen until they are added to git.
- **Coverage:** exactly one registry entry must list the directory in `vendored_paths`, and that entry must pass `may_integrate()` (`approved-for-simulation` or above). A directory without an entry, or with an entry below that state, fails the test and is listed by path.
- **Licence match:** the entry's `spdx_detected` must cover (1) every licence recognised in a `LICENSE*`/`LICENCE*`/`COPYING*` file at the top of the directory, (2) the `license:` line of its `idf_component.yml`, and (3) every `SPDX-License-Identifier` in its files. Licence texts are recognised by fixed phrases (`LICENCE_TEXTS`: Apache-2.0, MIT, BSD-3-Clause, GPL-2.0, GPL-3.0, LGPL-2.1). A GNU text alone fits both `-only` and `-or-later`; the entry must name one. An unrecognised text, or a directory with neither a licence file nor a manifest licence, fails.
- **Nested directories** (a vendored directory inside another) need their own entry; their files are not checked against the outer entry.
- **Stale paths:** a `vendored_paths` value with no vendored directory behind it fails. `validate()` refuses a path claimed by two entries.

As of 2026-12-31 there is one vendored directory, `firmware/borg-node/components/usb_host_uac`, covered by `espressif-esp-usb-uac` (`approved-for-simulation`, Apache-2.0). Its LICENSE is the Apache License 2.0 text (SHA-256 `cfc7749b…3d30`, the value the entry records). Its four source and header files say `SPDX-License-Identifier: Apache-2.0`. It ships no `idf_component.yml` (see `README.BORG.md`). The version 1.5.1 comes from `README.BORG.md` and the version macros in its `CMakeLists.txt`.

## How the data was collected
- **Source:** GitHub REST API (`repos/{owner}/{repo}`, `releases/latest`), read-only.
- **Licence:** GitHub's licence detection (`spdx_detected`). It is **not verified** against the licence files. `GPL-3.0` there does not say whether "or later" applies, and `NOASSERTION` means GitHub could not tell.
- **Not on GitHub:** WSJT-X and JS8Call are recorded without licence data.
- **Organisations:** M17 and LoRa-APRS are GitHub organisations. Concrete repositories still have to be picked from them.
- **Not found:** `k0swe/qlog` returned 404 (2026-12-26). On 2027-01-02 the QLog logbook at `foldynl/QLog` was taken as the project meant; this identity is an assumption (see [Evaluated entries](#evaluated-entries)).
- **Academy (#52):** 50ohm.de, the BNetzA question catalogue, LCWO.net, ebook2cw, Morse Runner and RufzXP were added offline, without any web lookup. Their `canonical_url` is `null` ("URL to be verified") and their licence is unknown. See [ACADEMY.md](ACADEMY.md).
- **Redirect:** `drowe67/freedv-gui` redirects to `freedv/freedv-gui`, which is recorded as canonical.

## Licence hints (not decisions)
The decision is made per entry at `evaluated`. `borg.upstream` checks two things from `evaluated` on (ADR-0005): the verified licence is a flat SPDX expression whose GNU ids say `-only` or `-or-later`, and an expression in which every `OR` alternative needs `GPL-1.0-only` or `GPL-2.0-only` is never marked `compatible`. Beyond that, these are only hints:
- **GPL-3.0 / LGPL / MIT / BSD / BSL-1.0 / CC0:** usually compatible with GPL-3.0-or-later. Check the exact version and the "or later" wording.
- **GPL-2.0 as detected** (direwolf turned out to be GPL-2.0-or-later, flrig GPL-3.0-or-later by its file notices): if it is GPL-2.0-only, the code cannot be combined with GPL-3.0 code. Use is then possible only as a separate program behind a process boundary, and that still needs to be checked.
- **AGPL-3.0** (openwebrx, rigcontrol, SHACK-SERVER): combinable with GPL-3.0, but brings network obligations.
- **NOASSERTION / none** (freedv-gui, Rig-Control-Web, PSDR): read the licence files first. nanovna-saver turned out to be GPL-3.0-or-later (evaluated on 2027-01-02).

## Evaluated entries
Eight entries were moved to `evaluated` on 2026-12-31 (#46), a ninth (nanovna-saver), a tenth (QLog), an eleventh (flrig), a twelfth (PyVISA) and a thirteenth (xnec2c) on 2027-01-02. For each, the licence file and the licence notices in key source files were read via the GitHub API at the latest upstream release tag (or the newest tag where the repository has no GitHub releases). The registry records the tag, the commit SHA and the SHA-256 of each licence file, with links to the files at that commit. Nothing was cloned, downloaded, built or run. `evaluated` is below the reuse gate: `may_integrate()` stays false, no entry has a `pinned_version` (the ladder needs one only from `approved-for-simulation` on), and pinning a different version needs the licence checked again at that version.

**Choice.** The entries closest to current work: the logbook (Wavelog, #31), RX and CW decoding (fldigi as the CW reference in docs/CW_RX.md, SDRangel's RX decoders, Codec 2), the RX/IQ chain of PoC 4 (liquid-dsp, SoapySDR, GNU Radio) and the RF METER in the command deck (scikit-rf, #191/#39). Astro (`withastro-astro`) and the four ASR/TTS entries (#277) were left as they are: ADR-0020 and ADR-0021 tie their move to `evaluated` to the PR that pins the version and adds the PoC. UV-5R/CHIRP and the ESP32 toolchain are already `approved-for-simulation`.

| id | tag (commit) | licence | integration | note |
|----|--------------|---------|-------------|------|
| `wavelog-wavelog` | 3.2.8 (`5db32e87`) | MIT | local-service | bundles Apache-2.0 (`Adif_parser.php`) and GPL-2.0-or-later (php-gettext) parts; PoC 2 uses its ADIF exports as data only |
| `w1hkj-fldigi` | v4.1.23 (`61b97f41`) | GPL-3.0-or-later | api-cli | the GitHub repository is a stale SourceForge mirror (newest tag from 2022); a newer SourceForge release needs a new check |
| `jgaeddert-liquid-dsp` | v1.8.4 (`edae350e`) | MIT | plugin-library | |
| `pothosware-soapysdr` | soapy-sdr-0.9.0 (`8b0970de`) | BSL-1.0 | plugin-library | no GitHub releases; device modules have their own licences |
| `gnuradio-gnuradio` | v3.10.12.0 (`ec7a3239`) | GPL-3.0-or-later | plugin-library | |
| `drowe67-codec2` | 2.0.0 (`19e36bad`) | LGPL-2.1-only | plugin-library | notices say "version 2.1" without "or later"; compatible through LGPL-2.1 section 3. 2.0.0 drops the legacy FreeDV voice modes (last in 1.3.0) |
| `f4exb-sdrangel` | v8.4.0 (`6a000a30`) | GPL-3.0-or-later | local-service | headless server with REST API on loopback, RX only; bundled parts have their own licence files |
| `scikit-rf-scikit-rf` | v2.3.0 (`2f5be6c4`) | BSD-3-Clause | plugin-library | |
| `nanovna-saver-nanovna-saver` | v0.7.3 (`e2785672`) | GPL-3.0-or-later | api-cli | evaluated on 2027-01-02: run as its own program, its Touchstone exports used as data (for example with scikit-rf); no NanoVNA in the pool, so no measurement evidence |
| `qlog` | v0.55.1 (`fa8e87b7`) | GPL-3.0-or-later | api-cli | identity assumed: the listed `k0swe/qlog` returns 404, taken as `foldynl/QLog`; ADIF export/import as the data path, as with Wavelog; bundled cty.dat has its own licence and is not taken over |
| `pyvisa-pyvisa` | 1.16.2 (`8a01eab9`) | MIT | package | evaluated on 2027-01-02: Python dependency of a future measurement tool; needs a VISA backend, pyvisa-py (not checked) or a vendor VISA (often proprietary, needs its own decision); no VISA instrument in the pool |
| `kj7lnw-xnec2c` | v4.4.18 (`2408f783`) | GPL-2.0-or-later AND GPL-3.0-or-later | api-cli | evaluated on 2027-01-02: all 62 files in src/ checked, 55 GPL-2.0-or-later, 2 GPL-3.0-or-later, 5 without notice; COPYING is the GPL-3.0 text; run as its own program, NEC2 decks and results as data; no GitHub releases, newest tag |
| `w1hkj-flrig` | v2.0.00 (`915d98c5`) | GPL-3.0-or-later AND GPL-3.0-only AND LGPL-3.0-or-later | api-cli | all 363 source files checked: 344 GPL-3.0-or-later, bundled xmlrpcpp LGPL-3.0-or-later, bundled HIDAPI GPL-3.0-only, 18 without notice; COPYING is the GPL-2.0 text and disagrees, the notices count; XML-RPC on loopback; stale SourceForge mirror |

All thirteen are `compatible` with GPL-3.0-or-later. None is GPL-2.0-only.

**Checked, not promoted.** Four further candidates stay `discovered`; the findings are in their notes:
- **`meshtastic-firmware`** (release v2.7.26.54e0d8d, `54e0d8d0`): LICENSE is the GPL-3.0 text, but README.md and `src/main.cpp` carry no notice, so `-only` or `-or-later` cannot be named.
- **`alexandrerouma-sdrplusplus`** (tag 1.0.4, `f539cfad`; the release `nightly` is a rolling build): `license` is the GPL-3.0 text, but the project's own sources carry no notice (140 of 228 files in `core/src`; the other 88 are bundled MIT/fmt/WTFPL code) and the readme says nothing, so `-only` or `-or-later` cannot be named.
- **`satdump-satdump`** (release 1.2.2, `7aef0fe8`): LICENSE is the GPL-3.0 text, but 1602 of 1788 C++ files carry no notice, the 5 with "or any later version" are bundled SDDC code and the rest is bundled third-party code, so `-only` or `-or-later` cannot be named.
- **`jketterl-openwebrx`** (head of `develop`, `640c5b0b`, 2024-12-11; no releases): LICENSE.txt is the AGPL-3.0 text, the README says "Affero GPL v3" plus a commercial licence on request, and none of the 153 Python files carries a notice, so `-only` or `-or-later` cannot be named.

## First PoCs (priority)
Nothing is installed on the shared host. A PoC that needs an upstream package installs it only in the hosted CI. Locally, its tests are skipped when the package is missing.

| # | PoC | Upstream | Issue | Path |
|---|-----|----------|-------|------|
| 1 | CAT/rotor adapter against the dummy rig and rotor | Hamlib `rigctld`/`rotctld` (model 1 = dummy) | #2, #7, #8, #14 | TCP protocol, process boundary; PTT commands only via the guard |
| 2 | ADIF round trip against foreign exports | ADIF specification, wavelog exports as fixtures | #31 | data only, no code import |
| 3 | Offline APRS/AX.25 from recorded audio | direwolf (`atest`) | #9, #23 | CLI with audio files, RX only |
| 4 | Virtual IQ source and synthetic filter | SoapySDR, liquid-dsp | #10, #11, #15 | library in a worker, synthetic data |

## CHIRP: offline UV-5R image decoding (#207)
`borg.radio_image` (CLI: `tools/radio_image.py IMAGE.img [--model UV-5R]`) turns the raw image that `borg.radio_clone` reads into a JSON channel list. The image is 0x1948 bytes: an 8-byte ident, then the main and aux areas. For each stored channel the list gives the number, name, RX frequency, duplex/offset (and the TX frequency derived from them), tone mode, CTCSS/DCS, mode, power and skip. The result is marked `"kind": "configuration", "live": false`. It lists the memories stored in the file, not the radio's active channel or any live state.

- **Reuse, no copy:** BORG checks only the size and the ident. The memory format is decoded by CHIRP's own driver `chirp.drivers.uv5r`, imported unmodified as a library. There is no fork, and no CHIRP code or `MEM_FORMAT` is in this repo.
- **Headless:** the adapter imports only `chirp.directory`, `chirp.memmap` and `chirp.drivers.uv5r`. It does not use the wx GUI, the `chirpc` CLI (which imports every driver and pyserial) or any serial port. It puts the radio class on a `MemoryMapBytes` built from the file's bytes. CHIRP expects a gettext `_` builtin; if none is set, the adapter installs an identity function, as CHIRP's own CLI does.
- **Pinned version:** kk7ds/chirp commit `fcfe966d4b2f2bcea3174370fb58afa0f3b89449` (master, 2026-12-23). The output records both the pinned commit and the commit pip recorded at install time (`decoder.installed`, null if unknown).
- **Optional dependency:** the test suite does not need CHIRP. Without it, the adapter stops with the install command. Install it in a separate virtual environment, never system-wide:
  `pip install "chirp @ git+https://github.com/kk7ds/chirp@fcfe966d4b2f2bcea3174370fb58afa0f3b89449"`
  Decoding imports no third-party package. CHIRP declares pyserial, requests, yattag, suds and lark as dependencies, and they are installed unless you pass `--no-deps`. Both variants were tried.
- **Licence:** the repository COPYING is GPL-3.0. The modules this path loads carry GPL-3.0-or-later or GPL-2.0-or-later headers (`uv5r.py`, `baofeng_common.py`, `settings.py`). Both combine with GPL-3.0-or-later. The bundled `chirp/pyPEG.py` has no header of its own; check its origin before redistributing CHIRP. BORG does not redistribute it.
- **Model detection:** CHIRP picks the model from the firmware string in the image. If it does not recognise the string, give the model with `--model`.
- **Evidence:** `tests/test_radio_image.py`. Without CHIRP, it checks the size and ident, the error message and the JSON shape, using a fake driver. With CHIRP installed, `RealChirpTests` decodes synthetic images: a blank image, then one channel written by CHIRP itself. That test passed on 2026-12-29 in a throwaway venv. It is skipped in CI, so the entry has no CI evidence. Never commit a real radio image.
- **Not covered:** writing to the radio, import/export, diff, settings decoding, and images that CHIRP saved with its metadata trailer (only the raw 0x1948-byte image is accepted).

## Table
| id | area | licence (detected) | latest release | issues |
|----|------|--------------------|----------------|--------|
| `50ohm-de` | academy | – | – | #52, #46 |
| `alexandrerouma-sdrplusplus` | sdr-ui | GPL-3.0 | nightly | #2, #11, #15 |
| `alphacep-vosk-api` | speech | Apache-2.0 (read: Apache-2.0, see ADR-0021) | v0.3.50 | #277, #20, #46 |
| `bnetza-fragenkatalog` | academy | – | – | #52, #46 |
| `bruceperens-rigcontrol` | remote | AGPL-3.0 | – | #2, #9, #23, #24 |
| `cgraf63-shack-server` | remote | AGPL-3.0 | manual | #2, #9, #23, #24 |
| `dd5ht-awesome-hamradio` | discovery-seed | CC0-1.0 | – | #46 |
| `drowe67-codec2` | digital-voice | LGPL-2.1 (verified: LGPL-2.1-only) | 2.0.0 | #9, #20 |
| `dslotter-hampi` | discovery-seed | GPL-3.0 | 3.0 | #46 |
| `ebook2cw` | academy | – | – | #52, #46 |
| `eclipse-mosquitto-mosquitto` | messaging | NOASSERTION (read: EPL-2.0 OR BSD-3-Clause, see ADR-0022) | – | #276, #22, #46 |
| `emqx-emqx` | messaging | NOASSERTION (read: BUSL-1.1, see ADR-0022) | 6.3.4 | #276, #22, #46 |
| `espeak-ng-espeak-ng` | speech | GPL-3.0 (read: GPL-3.0-or-later, see ADR-0021) | 1.52.0 | #277, #20, #46 |
| `f4exb-sdrangel` | sdr-ui | GPL-3.0 (verified: GPL-3.0-or-later) | v8.4.0 | #2, #11, #15 |
| `freedv-freedv-gui` | digital-voice | NOASSERTION | v3.0.0 | #9, #20 |
| `ggml-org-whisper.cpp` | speech | MIT (read: MIT, see ADR-0021) | v1.9.6 | #277, #20, #46 |
| `gnuradio-gnuradio` | sdr-dsp | GPL-3.0 (verified: GPL-3.0-or-later) | v3.10.12.0 | #10, #11, #15 |
| `hamlib-hamlib` | cat-rotor | NOASSERTION (verified: LGPL-2.1-or-later AND GPL-2.0-or-later) | 4.7.2 | #2, #7, #8, #14 |
| `jbdubbs-rig-control-web` | remote | NOASSERTION | v1.6.0 | #2, #9, #23, #24 |
| `jgaeddert-liquid-dsp` | sdr-dsp | MIT (verified: MIT) | v1.8.4 | #10, #11, #15 |
| `jketterl-openwebrx` | sdr-ui | AGPL-3.0 | – | #2, #11, #15 |
| `js8call` | digital-modes | – | – | #9, #19 |
| `kj7lnw-xnec2c` | antenna-satellite | GPL-3.0 (verified: GPL-2.0-or-later AND GPL-3.0-or-later) | v4.4.18 (tag) | #8, #14, #15 |
| `kk7ds-chirp` | programming | GPL-3.0-or-later (verified, #207) | – | #6, #23, #207 |
| `lcwo-net` | academy | – | – | #52, #46 |
| `lora-aprs` | lora | – | – | #4, #22, #15 |
| `m0nka-mchf` | open-trx | GPL-3.0 | – | #10, #11, #15 |
| `m17-project` | digital-voice | – | – | #9, #20 |
| `meshtastic-firmware` | lora | GPL-3.0 (read: version unclear, see notes) | v2.7.26.54e0d8d | #4, #22, #15 |
| `michaelrcolton-psdr` | open-trx | NOASSERTION | – | #10, #11, #15 |
| `morse-runner` | academy | – | – | #52, #46 |
| `nanomq-nanomq` | messaging | MIT (read: MIT, see ADR-0022) | 0.25.7 | #276, #22, #46 |
| `nanovna-saver-nanovna-saver` | measurement | – (verified: GPL-3.0-or-later) | v0.7.3 | #15, #39 |
| `ohf-voice-piper1-gpl` | speech | GPL-3.0 (read: GPL-3.0-or-later, see ADR-0021) | v1.9.3 | #277, #20, #46 |
| `pothosware-soapysdr` | sdr-dsp | BSL-1.0 (verified: BSL-1.0) | soapy-sdr-0.9.0 (tag) | #10, #11, #15 |
| `pyvisa-pyvisa` | measurement | MIT (verified: MIT) | 1.16.2 | #15, #39 |
| `qlog` | log-contest | – (verified: GPL-3.0-or-later, `foldynl/QLog`) | v0.55.1 | #31, #18 |
| `rufzxp` | academy | – | – | #52, #46 |
| `satdump-satdump` | antenna-satellite | GPL-3.0 | 1.2.2 | #8, #14, #15 |
| `scikit-rf-scikit-rf` | measurement | BSD-3-Clause (verified: BSD-3-Clause) | v2.3.0 | #15, #39 |
| `w1hkj-fldigi` | digital-modes | GPL-3.0 (verified: GPL-3.0-or-later) | v4.1.23 (tag) | #9, #19 |
| `w1hkj-flrig` | cat-rotor | GPL-2.0 (verified: GPL-3.0-or-later AND GPL-3.0-only AND LGPL-3.0-or-later) | v2.0.00 (tag) | #2, #7 |
| `wavelog-wavelog` | log-contest | MIT (verified: MIT) | 3.2.8 | #31, #18 |
| `wb2osz-direwolf` | packet-aprs | GPL-2.0 (verified: GPL-2.0-or-later) | 1.8.1 | #9, #23 |
| `withastro-astro` | website | NOASSERTION (read: MIT, see ADR-0020) | astro@7.5.5 | #25 |
| `wsjt-x` | digital-modes | – | – | #9, #19 |
