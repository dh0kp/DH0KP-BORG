# ADR-0018: RX decode event v1
Status: proposed (#20). Stage A software. It releases no live processing: decoding a live channel still needs the separate RX/processing release from #30/#17 (operator contract), and nothing here is stored.

## Context
- **What exists:** the CW decoder (`borg.ear.cw`, #172–#179) gives per-character events, and `rx_monitor --cw` keeps the last results in memory only.
- **What #20 asks for:** a common versioned RX event contract with radio/channel id, frequency and mode from a documented configuration, UTC, segment and event id, origin, decoder version and a quality/uncertainty status. Unknown values stay unknown.
- **Who uses it later:** #31 (SWL candidates, repeater identification), #49 (display) and ASR. They need one shape, not one per decoder.

## Decision
1. **One event per decoded segment:** `contracts/rx-decode-event.v1.schema.json`, `format` `borg.rx-decode-event`, `version` `1`, `kind` `cw_decode`. ASR gets its own `kind` in a later version.
2. **Always a candidate:** `status` is the constant `candidate`. The event carries text, not a callsign field. Identification (observed/confirmed/conflict, #20) is a separate step in #31 with the operator, never this event.
3. **Radio fields only from configuration:** `radio_id`, `channel_id`, `frequency_hz` and `mode` are `null` unless the caller passes them together with `config_source`, the configuration they came from. The builder and validator refuse values without a source. Nothing is inferred from audio or frequency.
4. **Origin and version:** `origin.source` (for example `rx_monitor`), `decoder` `borg.ear.cw` and `decoder_version` (`cw.DECODER_VERSION`, bumped when the output for a given input changes).
5. **Quality, not confidence:**
   - `unknown_chars`, `uncertain_start` (#179), `masked_marks` (#176), `frames_lost` and `carriers`;
   - per character `known`, `masked_start`, `uncertain_start` and the offset from the first character.
   - There is no probability: a calibrated confidence does not exist.
6. **Stable id:** `event_id` is a UUIDv5 of source, segment id, segment start and first-character offset, so the same decode gives the same id.
7. **Checked twice:** `borg.ear.events.validate` mirrors the schema (stdlib only), and `cw_event` validates what it builds.

## Limits
- Not yet wired into `rx_monitor`, the logbook or #31. That follows in separate PRs.
- The schema says nothing about retention. Events are in memory only until #17 decides otherwise.
- `segment_id` is local to one monitor run.
