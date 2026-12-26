# Upstream registry and reuse matrix (#46)

Data: `contracts/upstream-registry.v1.json`. Rules: [ADR-0005](adr/0005-upstream-registry-and-reuse-gates.md).

As of 2026-12-26, **37 of 38 entries are `discovered`.** The exception is **ESP-IDF** (`approved-for-simulation`, #124): its licence (Apache-2.0) is checked against the LICENSE file of the pinned tree v5.5.7, and it is used unmodified from the official container image, at build time only. No other upstream code is used.

## How the data was collected
- **Source:** GitHub REST API (`repos/{owner}/{repo}`, `releases/latest`), read-only.
- **Licence:** GitHub's licence detection (`spdx_detected`). It is **not verified** against the licence files. `GPL-3.0` there does not say whether "or later" applies, and `NOASSERTION` means GitHub could not tell.
- **Not on GitHub:** WSJT-X and JS8Call are recorded without licence data.
- **Organisations:** M17 and LoRa-APRS are GitHub organisations. Concrete repositories still have to be picked from them.
- **Not found:** `k0swe/qlog` returned 404. The project's identity is still open.
- **Academy (#52):** 50ohm.de, the BNetzA question catalogue, LCWO.net, ebook2cw, Morse Runner and RufzXP were added offline, without any web lookup. Their `canonical_url` is `null` ("URL to be verified") and their licence is unknown. See [ACADEMY.md](ACADEMY.md).
- **Redirect:** `drowe67/freedv-gui` redirects to `freedv/freedv-gui`, which is recorded as canonical.

## Licence hints (not decisions)
The decision is made per entry at `evaluated`. These are only hints:
- **GPL-3.0 / LGPL / MIT / BSD / BSL-1.0 / CC0:** usually compatible with GPL-3.0-or-later. Check the exact version and the "or later" wording.
- **GPL-2.0 as detected** (flrig, direwolf): if it is GPL-2.0-only, the code cannot be combined with GPL-3.0 code. Use is then possible only as a separate program behind a process boundary, and that still needs to be checked.
- **AGPL-3.0** (openwebrx, rigcontrol, SHACK-SERVER): combinable with GPL-3.0, but brings network obligations.
- **NOASSERTION / none** (Hamlib, freedv-gui, Rig-Control-Web, PSDR, nanovna-saver): read the licence files first.

## First PoCs (priority)
Nothing is installed on the shared host. A PoC that needs an upstream package installs it only in the hosted CI. Locally, its tests are skipped when the package is missing.

| # | PoC | Upstream | Issue | Path |
|---|-----|----------|-------|------|
| 1 | CAT/rotor adapter against the dummy rig and rotor | Hamlib `rigctld`/`rotctld` (model 1 = dummy) | #2, #7, #8, #14 | TCP protocol, process boundary; PTT commands only via the guard |
| 2 | ADIF round trip against foreign exports | ADIF specification, wavelog exports as fixtures | #31 | data only, no code import |
| 3 | Offline APRS/AX.25 from recorded audio | direwolf (`atest`) | #9, #23 | CLI with audio files, RX only |
| 4 | Virtual IQ source and synthetic filter | SoapySDR, liquid-dsp | #10, #11, #15 | library in a worker, synthetic data |

## Table
| id | area | licence (detected) | latest release | issues |
|----|------|--------------------|----------------|--------|
| `50ohm-de` | academy | – | – | #52, #46 |
| `alexandrerouma-sdrplusplus` | sdr-ui | GPL-3.0 | nightly | #2, #11, #15 |
| `bnetza-fragenkatalog` | academy | – | – | #52, #46 |
| `bruceperens-rigcontrol` | remote | AGPL-3.0 | – | #2, #9, #23, #24 |
| `cgraf63-shack-server` | remote | AGPL-3.0 | manual | #2, #9, #23, #24 |
| `dd5ht-awesome-hamradio` | discovery-seed | CC0-1.0 | – | #46 |
| `drowe67-codec2` | digital-voice | LGPL-2.1 | 1.3.0 | #9, #20 |
| `dslotter-hampi` | discovery-seed | GPL-3.0 | 3.0 | #46 |
| `ebook2cw` | academy | – | – | #52, #46 |
| `f4exb-sdrangel` | sdr-ui | GPL-3.0 | v8.4.0 | #2, #11, #15 |
| `freedv-freedv-gui` | digital-voice | NOASSERTION | v3.0.0 | #9, #20 |
| `gnuradio-gnuradio` | sdr-dsp | GPL-3.0 | v3.10.12.0 | #10, #11, #15 |
| `hamlib-hamlib` | cat-rotor | NOASSERTION | 4.7.2 | #2, #7, #8, #14 |
| `jbdubbs-rig-control-web` | remote | NOASSERTION | v1.6.0 | #2, #9, #23, #24 |
| `jgaeddert-liquid-dsp` | sdr-dsp | MIT | v1.8.4 | #10, #11, #15 |
| `jketterl-openwebrx` | sdr-ui | AGPL-3.0 | – | #2, #11, #15 |
| `js8call` | digital-modes | – | – | #9, #19 |
| `kj7lnw-xnec2c` | antenna-satellite | GPL-3.0 | – | #8, #14, #15 |
| `kk7ds-chirp` | programming | GPL-3.0 | – | #6, #23 |
| `lcwo-net` | academy | – | – | #52, #46 |
| `lora-aprs` | lora | – | – | #4, #22, #15 |
| `m0nka-mchf` | open-trx | GPL-3.0 | – | #10, #11, #15 |
| `m17-project` | digital-voice | – | – | #9, #20 |
| `meshtastic-firmware` | lora | GPL-3.0 | v2.7.26.54e0d8d | #4, #22, #15 |
| `michaelrcolton-psdr` | open-trx | NOASSERTION | – | #10, #11, #15 |
| `morse-runner` | academy | – | – | #52, #46 |
| `nanovna-saver-nanovna-saver` | measurement | – | v0.7.3 | #15, #39 |
| `pothosware-soapysdr` | sdr-dsp | BSL-1.0 | – | #10, #11, #15 |
| `pyvisa-pyvisa` | measurement | MIT | 1.16.2 | #15, #39 |
| `qlog` | log-contest | – | – | #31, #18 |
| `rufzxp` | academy | – | – | #52, #46 |
| `satdump-satdump` | antenna-satellite | GPL-3.0 | 1.2.2 | #8, #14, #15 |
| `scikit-rf-scikit-rf` | measurement | BSD-3-Clause | v2.3.0 | #15, #39 |
| `w1hkj-fldigi` | digital-modes | GPL-3.0 | – | #9, #19 |
| `w1hkj-flrig` | cat-rotor | GPL-2.0 | – | #2, #7 |
| `wavelog-wavelog` | log-contest | MIT | 3.2.7 | #31, #18 |
| `wb2osz-direwolf` | packet-aprs | GPL-2.0 | 1.8.1 | #9, #23 |
| `wsjt-x` | digital-modes | – | – | #9, #19 |
