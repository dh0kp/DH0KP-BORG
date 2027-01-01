# Node profiles (`borg.node-profile` v1, #276)

Status: **stage A, document check only.** A node profile describes one ESP32 node of the common base (#22): its board profile, the I2C, SPI and I2S buses with their GPIOs, the peripherals on them, and the MQTT topics it publishes, with the retained discovery message. No firmware reads a node profile or speaks MQTT yet; BORG-01 still sends signed UDP telemetry only (ADR-0015). Nothing here was built, flashed or measured.

- Schema: [`contracts/node-profile.v1.schema.json`](../contracts/node-profile.v1.schema.json); discovery message: [`contracts/node-discovery.v1.schema.json`](../contracts/node-discovery.v1.schema.json)
- Checker: `borg.node_profile.check` (stdlib only, never raises), CLI `python3 tools/check_node_profile.py hardware/nodes/*.json`
- Example: [`hardware/nodes/borg-01-s3-base.v1.json`](../hardware/nodes/borg-01-s3-base.v1.json) for BORG-01 (`ESP32-S3-N16R8`, base pins = the K1 lines GPIO17/18). Its bus GPIOs and peripherals are **placeholders** (`status: placeholder`): nothing is wired to them.
- Tests: `tests/test_node_profile.py`

## Rules
| Rule | Requirement |
|------|-------------|
| P1 | Closed fields as in the schema, `contract` `borg.node-profile`, `version` 1, `stage` `A`, a non-empty `not_proven` list. `profiles` are names of `borg.node.profiles.PROFILES` (`vfo`, `audio-ptt`, `rotor-io`, `telemetry`). |
| P2 | **Pins:** every bus pin, every SPI chip select (`cs` of a peripheral) and every signal of `base_pins` go through `borg.board.check` against the board profile (ADR-0010) as one assignment. So a GPIO used twice, a pin that does not exist, a flash, PSRAM, console or native USB pin (`forbidden`) and an output on an input-only pin are errors. A bus pin on a strapping or check-first pin (`needs_check`, e.g. S3 GPIO0/3/45/46, JTAG/LED 38–42/48) is an error too: a node profile has no `strap_checked` override. |
| P3 | **Directions:** I2C SDA/SCL are bidirectional; SPI SCLK/MOSI/CS are outputs and MISO an input; I2S DOUT is an output and DIN an input, BCLK/WS are outputs of a `master` and inputs of a `slave`. An I2S DIN may sit on an input-only pin, the clocks of a master and DOUT may not. Bus outputs have safety class `none`; PTT and actuators are never bus pins. |
| P4 | **Buses and peripherals:** ports I2C 0/1, SPI 2/3 (SPI0/1 belong to the flash), I2S 0/1, each once per kind. A peripheral names a bus of the profile; I2C devices have a 7-bit address 0x08–0x77, unique on their bus; SPI devices have a `cs` GPIO; I2S devices have neither. |
| P5 | **Publish only:** `mqtt.control` is `none` and `mqtt.subscribe` is empty. Commands, PTT or motion over MQTT need their own ADR, the guard (#5) and the operator decision (#30); a network failure never keys or moves anything. |
| P6 | **Topics:** `borg/v1/node/<node_id>/<level>[/<level>…]`, at most 128 characters, levels of 1–32 lowercase letters, digits, `_` or `-`. No wildcard (`+`, `#`), no leading `$`, no empty level, no topic twice. Each published topic names a capability of a declared profile. The discovery topic is `borg/v1/node/<node_id>/discovery`, retained, QoS 0 or 1. |
| P7 | **No station location, no device identity:** `node_id` and every topic level are refused if they look like a Maidenhead locator (`jo62`, `jo62qm`), a number (a coordinate), contain words such as `qth`, `locator`, `gps`, `lat`, `lon`, or a long hex string (MAC, serial). Every string in the profile is scanned like an HQF report (MAC, raw dump, device path, USB serial) plus IPv4 addresses and `by-id`/`by-path`. |
| P8 | **Discovery:** `discovery_payload(profile, firmware_version)` builds the retained `borg.node-discovery` v1 message (node, node and board profile, firmware version, topics with interface and safety class, peripherals, `control: none`). `validate_discovery()` checks a received one. A discovery message is the node's claim, not evidence (gate E1). |

## Payload envelope (ADR-0022 point 5, #276)
`borg.node.mqtt_envelope` signs and checks MQTT payloads, with the standard library only. Nothing uses it yet. There is no broker, no subscriber and no firmware.
- **Envelope:** `{node_id, counter, topic, retain, body, mac}`. The mac is HMAC-SHA256(node key, `borg.node.mqtt-envelope/1\n` + canonical JSON of the other fields), with the same canonical JSON as `borg.core.auth`. The topic must pass rule P6 for its `node_id`. The payload is at most 16 KiB.
- **Counter:** `boot_count · 2^32 + seq`, with `boot_count` 1 to 2^31−1 and `seq` 1 to 2^32−1. So the counter rises across reboots and stays within the core's counter range.
- **Checking (`Verifier.verify(raw, topic, retained)`):**
  - The delivered topic must be the signed one.
  - A signed `retain: true` is a claim. It neither consumes nor checks the counter and never counts as liveness.
  - A signed `retain: false` must have a counter above the last accepted one. It is consumed in a `borg.core.auth.CounterStore`, fail closed.
  - A delivery marked retained with a signed `retain: false` is refused.
- **Test vectors:** `tests/fixtures/mqtt_envelope/vectors.v1.json` holds fixed test vectors for the later firmware. Their key (bytes 0x00 to 0x1f) is public and must not be used by any node.

## Limits
- A passing profile proves only that the document is consistent with the board profile. Wiring, pulls, reset levels, bus speeds and the presence of any peripheral need bench evidence (AGENTS.md).
- No broker, client or firmware component is part of this increment. Broker choice, authentication and TLS are proposed in [ADR-0022](adr/0022-node-mqtt-transport.md) (status proposed); no node connects before it is accepted and its host steps have an operator GO.
- The rotor and VFO profiles of #276 (hardware data from #8 and #11) are not defined here; the example only carries a Si5351 placeholder at its datasheet address.
