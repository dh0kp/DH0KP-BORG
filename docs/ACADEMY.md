# BORG ACADEMY (#52), first increment: offline building blocks

Python standard library only, works offline. There are no profiles, roles or supervisor functions yet. The only use of IDENTITY (#51) is the trainee suffix rule `suffix_for()` in the QSO simulation. The Virtual Radio, the Supervisor Console in COMMAND DECK (#49) and the UI are not part of this increment.

## Building blocks
| Module | Content |
|--------|---------|
| `borg.academy.morse` | ITU Morse table (letters, digits, ITU punctuation) and prosigns (`<AR>`, `<SK>`, `<BT>`, `<KN>`, `<AS>`, `<HH>`, `<SN>`, `<KA>`). Strict `encode`/`decode`, PARIS timing with Farnsworth spacing, keying plan, PCM16 tone as bytes, Koch drills and character error rate |
| `borg.academy.phonetic` | ICAO/NATO spelling alphabet, digits (plain or ICAO pronunciation), callsign spelling (`Q1TEST` → `Quebec One Tango Echo Sierra Tango`), reverse lookup |
| `borg.academy.questions` | Catalogue format `borg.question-catalog` v1, `validate()`/`load()`, exam simulation, Leitner review plan |
| `borg.academy.progress` | Separate statistics `practice`, `simulation` and `real_confirmed`, badges as an internal learning status |
| `borg.academy.qso_sim` | Synthetic QSO scenarios (voice, CW) and a grader for the trainee's typed turns: identification at the start and end, partner called, signal report given, no wrong identifier. Results are marked as simulation only |
| `borg.academy.scenario` | Training scenario format `borg.academy.scenario` v1 (JSON) and an offline runner that replays a scenario against a simulated rig and a simulated logbook in memory, scores the trainee's actions and refuses anything that names TX/PTT on real hardware |
| `contracts/academy-scenarios/*.v1.json` | Three synthetic scenarios: simplex voice contact with log entry, CW contact with log entry and DXCC check, fault drill "simulated PTT stuck on" |
| `borg.academy.reference` | Reference (model) action set format `borg.academy.reference` v1 (JSON): the actions that solve one scenario, bound to the sha256 of the scenario file they were written for |
| `contracts/academy-scenarios/reference/<id>.actions.json` | One reference action set per shipped scenario, each reaching full points |
| `contracts/question-catalogs/synthetic-demo.v1.json` | Small self-written synthetic catalogue (class N, 11 questions) |

### Morse timing
- One unit is `1200 / WPM` ms. A dot is 1 unit, a dash 3. The gap inside a character is 1 unit, between characters 3 and between words 7. "PARIS" plus its word gap is 50 units, so 20 WPM means a 60 ms dot.
- **Farnsworth:** characters keep the character speed `wpm`, and only the gaps are stretched to reach `effective_wpm`. Of the 50 PARIS units, 31 belong to the characters and 19 to the spacing (4 × 3 + 7). With `u_c = 1200 / wpm`:
  `31 · u_c + 19 · u_f = 60000 / effective_wpm`, so `u_f = (60000 / effective_wpm − 37200 / wpm) / 19` ms.
  The inter-character gap is `3 · u_f` and the word gap `7 · u_f`. This is the commonly cited ARRL/KE3Z relation `t_a = (60c − 37.2s) / (s·c)` s, with `t_a = 19 · u_f`.
- **Keying plan:** a list of `(key down, ms)`, with no leading or trailing gap.
- **Tone:** `tone_pcm16()` renders a plan as PCM16 little-endian mono at 8 or 16 kHz, the format of `borg.audio.packet`. It uses a sine with raised-cosine ramps (default 5 ms) against key clicks. It only **returns bytes** and never opens an audio device.

### Koch drills and scoring
- The Koch order is data (`KOCH_ORDER`) with a source note. It is the order commonly used by Koch-method trainers (e.g. LCWO.net), recorded offline and **not verified** against a primary source. No official order is claimed.
- `koch_exercise(n, seed)` draws deterministic groups from the first n characters.
- `char_error_rate()` is the Levenshtein distance divided by the length of the expected text, after upper-casing and collapsing whitespace.

### Questions
- **Metadata:** `source`, `version`, `licence` (SPDX expression or `"unknown"`), `rights_checked` (bool), `class` (N/E/A) and `synthetic` (bool) are required.
- **Categories:** `technik`, `betrieb` and `vorschriften`.
- **Questions:** each question has 2 to 8 options and exactly one correct option. An explanation is optional.
- **Exam simulation:** `simulate_exam(doc, seed, per_category, pass_ratio)` draws n questions per category, deterministically for a given seed. `grade()` scores the answers against the pass ratio given by the caller. The result always carries `official: false`.
- **Leitner plan:** boxes 1 to 5 with review intervals of 1, 2, 4, 8 and 16 days (a BORG choice). A correct answer moves a card up one box, at most to box 5. A wrong answer sends it back to box 1. The caller passes the dates in, and nothing reads the clock.

- **Persistence:** `save(progress, path)` writes `borg.academy.progress` v1 atomically (temporary file in the same directory, fsync, rename) with mode 0600; a failed save leaves the old file as it was. The three kinds are separate lists (A2), real contacts are logbook ids only (A3). `load(path, logbook=None)` returns `(progress, skipped_ids)`: every record goes through the same checks as a new one (unknown fields such as `ptt` are refused, A5), strict JSON (no duplicate keys, no NaN, at most 4 MiB, at most 10 000 records per list). Real contacts come back only through `link_real_qso()` against the logbook; without a logbook, or for an entry that is no longer a confirmed QSO, the id is skipped and returned, never taken on trust. Where the file lives is the operator's choice, per profile (#51); it holds no personal data (A8).

### Simulated QSOs
- **Scenario:** id, title, emission (`voice` or `cw`), the trainee's own callsign, the partner's callsign, whether the trainee operates under supervision, and the partner's scripted lines. Both callsigns must be synthetic: `Q` + digit + 1 to 4 letters (the ITU Q series is not issued as callsigns) or `N0CALL` (A8). Three demo scenarios are in `SCENARIOS`.
- **Identifier:** under supervision the callsign plus `borg.identity.session.suffix_for(emission)` (`/Trainee` for voice, `/T` for CW; #51), without supervision the bare callsign. The academy has no suffix rule of its own. As in `TrainingSession.check_identity()`, the identifier has to match exactly, including case.
- **Checks:** `opening_identification` (first turn has the identifier), `partner_called` (first turn has the partner's callsign), `report_given` (a turn has a report: voice two digits such as `59`, CW three such as `599` or `5NN`), `closing_identification` (last turn has the identifier), `no_wrong_identifier` (no turn has the own callsign in another form: bare, the other suffix, other case, an extra part). Words are split on whitespace, and `,.;:!?` around a word are ignored.
- **Score:** the share of passed checks, but **0** if any of the three identification checks fails, so a wrongly identified contact never counts towards WORLD EXPLORER. `passed` is true only if every check holds.
- **Marking:** every result carries `simulated: true`, `real_operation: false`, `transmitted: false` and a note that it is not a real contact, not a logbook entry and no TX permission. `record(progress, result, on)` stores it only as a `qso_sim` simulation record and refuses anything not marked that way (A2, A3).

### Training scenarios
- **Format** `borg.academy.scenario` v1: `scenario` (id, title, `synthetic: true`, emission `voice` or `cw`, own and partner callsign, `trainee`, the initial `sim_rig` state `freq_hz`/`mode`/`ptt`, optional `entities`) and `steps`. Strict: unknown fields are errors, `load()` refuses duplicate keys, NaN/Infinity and files over 256 KiB. Callsigns and the scenario id go through the `qso_sim.Scenario` checks (synthetic callsigns only, A8).
- **Steps:** `partner` is a scripted line. Each of `tune` (frequency within a tolerance), `mode`, `ptt` (`target: "sim"` only), `say` (a typed turn, optionally with required tokens) and `log` (call, mode, reports, optional DXCC check) expects one trainee action, in order. A step is worth 1 to 10 points (default 1).
- **Runner:** `run(scenario, actions)` applies each action to `SimRig` (three fields in memory) and to a list of simulated log entries; it imports no rig adapter, no logbook store, no audio and no network. A `ptt` action only flips `SimRig.ptt`.
- **Score:** points earned divided by points possible. The `say` turns are also graded by `qso_sim.grade()` (identifier from `suffix_for`); a failed identification check makes the score 0. `passed` needs every step, every QSO check, no extra action and the simulated PTT off at the end.
- **Log entry and DXCC check:** the logged mode must equal the expected mode and the simulated rig's mode. With `dxcc: true` the trainee has to name the entity that the scenario's own prefix table gives for the call. That table is parsed with `borg.logbook.cty.CtyTable`; its entities are invented and its prefixes are Q series (or `=N0CALL`) only. As with CTY.DAT the entity is a hint, not a location. The simulated log is never written to the logbook (#31).
- **Refusal (A1):** before validation and before the first action is applied, `refusals()` searches the scenario and every action. A TX kind (`tx`, `transmit`, `key`, ...), a `ptt` without `target: "sim"`, any other `target`, a hardware field (`device`, `port`, `serial`, `rig`, `hamlib`, ...) or a value that looks like a device path or rig daemon (`/dev/...`, `COM3`, `rigctld`, `hamlib`) raise `ScenarioRefused`, and nothing runs.
- **Recording:** `scenario.record()` stores a run with `say` turns through `qso_sim.record()` as a `qso_sim` simulation record. A drill without QSO turns is not a QSO and is refused.

### Reference action sets
- **Format** `borg.academy.reference` v1, one file per scenario, `contracts/academy-scenarios/reference/<scenario id>.actions.json`: `{"contract": "borg.academy.reference", "version": 1, "scenario": "<id>", "scenario_sha256": "<64 lower-case hex>", "actions": [...]}`. The actions are trainee actions of the scenario format (`tune`, `mode`, `ptt` with `target: "sim"`, `say`, `log`) and nothing else.
- **Why a separate file and not scenario v2:** the scenario stays what the trainee gets, without the solution in it, and `borg.academy.scenario` v1 and its loader stay unchanged. The sha256 binds a reference to the exact scenario bytes it was written for, which a field inside the scenario could not do. The files live in a subdirectory, so the scenario loader (`*.v1.json`, not recursive) does not see them. `contracts/academy-scenarios/.gitattributes` keeps the JSON bytes free of line-ending conversion, so the sha256 is the same in every checkout.
- **Strict:** the same JSON rules as the scenario loader (UTF-8, no duplicate keys, no NaN/Infinity, at most 256 KiB), unknown fields are errors, the file name must be `<scenario>.actions.json`, each action passes the scenario action check, and callsign-like tokens in `say` texts must be synthetic (Q series or `N0CALL`; the shipped sets use `Q0TEST` and `Q1TEST`). Before that, the document and each action are searched with `scenario.refusals()`; anything that names TX/PTT on real hardware is refused.
- **Stale:** `reference.demo_actions(ref, scenario_bytes)` gives the actions only when `scenario_sha256` equals the sha256 of the scenario file; otherwise it raises `Stale` and the reference is not run. After a scenario change, update `scenario_sha256` (`sha256sum contracts/academy-scenarios/<id>.v1.json`) and the actions.
- **Full points:** `tests/test_academy_reference.py` replays every shipped reference with `scenario.run()` and requires `earned == total`, `passed` and no fault; every shipped scenario must have a reference and every reference a scenario. Current reference runs: `cw-log-dxcc` 9/9, `stuck-ptt-drill` 4/4, `voice-simplex-log` 12/12.
- **Use:** the COMMAND DECK ACADEMY view shows them as the reference run per scenario ([docs/COMMAND_DECK.md](COMMAND_DECK.md#academy-workspace-52-stage-a-only)). A reference run is a simulation in memory: it is never recorded (`scenario.record` is not called), not a trainee result, nothing is transmitted and no rig is controlled.

### Badges (internal learning status)
| Badge | Basis | Rule |
|-------|-------|------|
| FIRST CONTACT | real_confirmed | at least 1 referenced logbook entry that is **still** a confirmed `qso` in the given logbook |
| WORLD EXPLORER | simulation | `qso_sim` score ≥ 0.8 in ≥ 5 distinct scenarios |
| BAND MASTER | practice | `band_plan` score ≥ 0.9 in ≥ 3 sessions |
| MORSE OPERATOR | practice | `morse` score ≥ 0.9 at effective ≥ 12 WPM in ≥ 3 sessions |
| SIGNAL HUNTER | practice | `signal_id` score ≥ 0.8 in ≥ 10 sessions |
| ENGINEER | practice | `exam_topic` category technik score ≥ 0.8 in ≥ 3 sessions |
| LICENSE READY | simulation | the last 3 exam simulations for one class each scored ≥ 0.75. **Internal learning status, not an official statement of exam readiness** |

## Rules
- **A1:** Nothing in the academy transmits, keys PTT, opens an audio device, controls hardware or uses the network. Tones are returned as bytes only. All HF gates (#17) stay closed.
- **A2:** `practice`, `simulation` and `real_confirmed` are kept and reported separately, never summed.
- **A3:** `real_confirmed` holds only references to logbook (#31) entry ids. `Progress.link_real_qso()` is the only way in, and it accepts only an existing entry of kind `qso` with operator confirmation. The academy never creates or confirms a QSO. The logbook stays the source of real contacts.
- **A4:** FIRST CONTACT is earned only from `real_confirmed`, re-checked against the logbook at evaluation. A retracted QSO no longer counts, and without a logbook the badge is never earned. Simulation never counts.
- **A5:** No badge rewards transmissions outside confirmed contacts. Practice and simulation records reject unknown detail fields, such as `transmitted` or `ptt`.
- **A6:** `load()` refuses a catalogue with `rights_checked: false`. The only exception is the explicit synthetic mode (`allow_unchecked_synthetic=True`) for a catalogue marked `synthetic: true`. A catalogue with licence `"unknown"` cannot claim `rights_checked: true`.
- **A7:** Exam simulations and LICENSE READY never claim official exam readiness. The question selection, the pass ratio and the badge thresholds are BORG choices.
- **A8:** Progress holds no personal data (no names, ages, callsigns or contact details), only skill, score, date and the listed detail fields. Synthetic test data only (`Q1TEST`, `Q0TEST`, `N0CALL`).

## Rights and sources
- The demo catalogue was written for BORG (`source: "DH0KP-BORG synthetic"`, `GPL-3.0-or-later`). It contains nothing from the BNetzA catalogue or any other source.
- 50ohm.de, the BNetzA question catalogue, LCWO.net, ebook2cw, Morse Runner and RufzXP are in the upstream registry as `discovered` (issues #52, #46). They were listed offline, without any web lookup, so their `canonical_url` is `null` ("URL to be verified") and their licence is unknown. Before any of them is used, the canonical source, licence, usage rights, local executability, age and data protection, and maintenance have to be checked (ADR-0005).
- Importing an official catalogue is blocked until its version, source, licence and usage rights have been checked and recorded in the catalogue metadata.

## Limits and open work
- No official exam readiness, no transmission, no external services or accounts, no children's data.
- Still open: the Virtual Radio UI (simulated VFO/SDR/audio/PTT; the scenario runner only has the in-memory `SimRig`), further scenarios (repeater, contest, emergency traffic), a band/mode explorer, the Supervisor Console and roles (needs #51), the UI in COMMAND DECK (#49), and a checked official catalogue.
