# ADR-0014: Operator-keyed TX from the RX monitor, outside `borg.guard.TxGuard`
Status: accepted by the operator (dh0kp), 2026-12-26 ([TX GO, #30](https://github.com/dh0kp/DH0KP-BORG/issues/30#issuecomment-8100607496), [antenna allowed, #30](https://github.com/dh0kp/DH0KP-BORG/issues/30#issuecomment-8105132001), #129). Amends ADR-0013 conditions 3 and 5 for this one path. Interim: until the guard (#5) owns this path.

## Context
- **The rule so far:** PTT goes only through the local guard (`borg.guard.TxGuard`, docs/GUARD.md) and a gate-checked path (docs/ADAPTERS.md). The audio path never keys (docs/AUDIO.md).
- **The request:** for the first supervised repeater test on DB0SE the operator asked for a 1750 Hz button and a hold-to-talk button in the RX monitor, wired to the K1 Adapter V1.1 (BLAU on GPIO27, ADR-0013).
- **The decision:** asked in a separate question with the safety layers listed, the operator chose „Freigabe, jeder Druck = GO“: every press on the page is the operator's own GO for exactly that transmission. The software never keys on its own.

## Decision
`tools/rx_monitor.py --tx-serial … --tx-device …` with `borg.radio_tx` and firmware 0.3.1 may key the radio **without** `TxGuard`, under these binding conditions:
1. **Only an operator's press keys.** A fixed 1750 Hz burst (5 s) or voice while the talk button is held; since amendment 3 the page's 1750 Hz also sounds only while held. No schedule, no script, no remote API, no autonomous TX.
2. **Layers that release:**
   - **Firmware:** GPIO27 open-drain, released at boot and reset, 1 s watchdog, 16 s maximum (up to firmware 0.6.7; 185 s from 0.6.8, amendment 3).
   - **Host:** keepalive only during a transmission; it ends after 0.6 s without audio and after 15 s (180 s, `VOICE_MAX_S`, since amendment 3). Both ends need a new press. Every error and SIGTERM/SIGHUP sends `PTT U`.
   - **Radio:** TOT at most 15 s (ADR-0013); at most 180 s since the operator's decision of 2026-12-29 (amendment 4, #23). The operator sets it on the radio.
3. **Only from the operator's own browser:** 127.0.0.1, Host-header rule, `X-BORG-TX` header and `Origin` check.
4. **Supervised only**, with the operator present, within the operator's licence (stage D in #17).
5. **Antenna allowed, guard not yet required (amends ADR-0013).** For this path only, deliberate keying may go over the antenna instead of a dummy load (ADR-0013 condition 3), and firmware PTT may run before the guard #5 exists (ADR-0013 condition 5). The operator decided this on 2026-12-26 after the review of #129 ([#30](https://github.com/dh0kp/DH0KP-BORG/issues/30#issuecomment-8105132001)). The first QSO over DB0SE was made over the antenna before this decision. For every other keying (PTT tests outside the monitor, UART TX) ADR-0013 stays unchanged.

## Consequences
- **Docs:** docs/ADAPTERS.md and docs/AUDIO.md name this exception.
- **Not evidence:** it is no acceptance of the guard (#5), of H1–H6 or of SWR. No release gate in `contracts/release-gates.v1.json` changes.
- **Residual risk:**
  - A host failure that removes the ESP32's power (ADR-0013).
  - Any local process or user on the host can key with `curl -H 'X-BORG-TX: 1'` on 127.0.0.1 (no `Origin` header). The checks keep out other web pages, not other local programs. Accepted for the supervised test; a per-session token on the page is possible if the host gets more users.
- **Ending the exception:** the path moves under `TxGuard` (local authorization, link watchdog) as soon as #5 is built; then this ADR is superseded.

## Amendment 2026-12-29: receive-only page over the tailnet (#23)

The operator asked to open the monitor page over Tailscale, identified by their Tailscale login, instead of restarting it locally for each session.
- `rx_monitor.py --tailnet NAME --tailnet-login LOGIN` still binds to 127.0.0.1 only. The operator publishes the port on the tailnet with `tailscale serve`; that is a host change only the operator makes. Funnel stays off.
- In this mode every request must carry `Tailscale-User-Login` equal to LOGIN. `tailscale serve` sets this header for tailnet users and drops one sent by the client. A Host of NAME or loopback is accepted. Anything else gets 403, including tagged devices without a user login.
- **Receive only.** Every POST is refused, and `--tailnet` together with `--tx-serial` or `--tx-node` is a start error. TX stays as decided above: only from 127.0.0.1, every press a GO. Keying over the tailnet would need its own decision.
- As before, a local process on the host can forge the header. Its exposure is the same as the existing loopback page (receive only).
- `--reconnect` now also works with `--node`: if no audio comes (no sound card, Wi-Fi gone), the page waits on the same link, which keeps its session, instead of exiting. The link is not closed between attempts (review of #204).

## Amendment 2026-12-29 (2): keying from the tailnet page (#23)

Operator decision of 29.12.2026, recorded in #17 (https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028), which also releases the gate `remote` / `hf-tx` (stage E, ADR-0016). For this mode it replaces exactly three parts: "no remote API" in condition 1, the loopback rule in condition 3, and "operator present" in condition 4. The operator keys from a tailnet device and need not be at the station. Still in force: only an operator's press keys and there is no autonomous TX (1), and operation stays within the operator's licence (4). Wording in the lane chat: "full release over the tailnet … Tailnet must be enough as the safeguard." - `--tailnet-tx` together with `--tailnet` and `--tx-node` or `--tx-serial`: TX POSTs are accepted from the page on the tailnet. Each must carry the operator's `Tailscale-User-Login`, the header `X-BORG-TX: 1` and `Origin: https://NAME`. Any other POST gets 403. Without `--tailnet-tx`, the tailnet mode stays receive only.
- `--reconnect` works with `--tx-node`: waiting for the node's audio never keeps anything keyed, because the node guards PTT itself. With `--tx-serial` it stays a start error.
- As on the loopback page, a local process on the host that forges Host and headers could key. The exposure is the same as before.
- **The gate is enforced:** `--tailnet-tx` refuses to start, and every TX POST except `/tx/stop` gets 403, unless `release_gates.check("remote", "hf-tx")` is open at that moment. A closed, missing or broken register therefore stops keying at once, and releasing still works. TX POSTs need the Host of NAME; loopback Hosts are refused.
- **Scope:** The register entry is narrower than the decision in #17 ("every remote path"). It covers the tailnet page with login check. Other remote paths need their own review.
- **Unchanged:** Every press is the operator's GO, as is the operator's responsibility for the transmission. The node's local guards also stay: PTT watchdog 1 s, maximum `PTT_MAX_MS` (16 s up to firmware 0.6.7, 185 s from 0.6.8, amendment 3), release on link loss, no keying during OTA. A network failure never keys.

## Amendment 2026-12-29 (3): longer transmissions, 1750 Hz held (#23)

Operator decision of 29.12.2026 in the lane chat, after the first keying of BORG-01 over the tailnet: „1750 Hertz … nicht 5 Sekunden, … einen Tastendruck haben wie beim Sprechen“, and „wenn ich wirklich auf die Taste drücke, dann möchte ich so lange sprechen können, wie ich will … mindestens 1 Minute“.
- **1750 Hz:** The tone now sounds while its button is held, like the talk button. The page sends it as voice audio of its own press. Release, blur and a hidden tab stop it, exactly as for the talk button. The fixed burst of `/tx/tone` stays for the API.
- **Maximum:** The host ends a transmission after 180 s (`VOICE_MAX_S`) and then needs a new press. From firmware 0.6.8 the node releases after 185 s (`PTT_MAX_MS`), so the host's limit comes first. The watchdog stays at 1 s, as do release on link loss and the single GO for every press.
- **Radio TOT:** The operator sets the TOT on the radio; BORG does not set or read it. See amendment 4 for the operator's decision on it.

## Amendment 2026-12-29 (4): radio TOT 180 s, no signal for 20 s ends (#23)

Operator decision of 29.12.2026, [recorded in #23](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8175353329): „180 s – Aber beschränke doch intern bitte auf Folgendes. Wenn … wir senden, kein Signal kommt, dann darfst du gerne nach 20 Sekunden zumachen … Da kannst du gerne nochmal eine Stufe zwischenschalten.“
- **Radio TOT:** The operator sets it to 180 s and accepts the larger ADR-0013 risk: a powerless ESP32 can key for up to 180 s instead of 15 s.
- **No signal:**
  - The host ends a transmission after 20 s in which the audio it receives from the page has no sample of at least `SIGNAL_MIN` (16, about −66 dBFS). It then needs a new press (`NO_SIGNAL_S`).
  - From firmware 0.6.10 the node does the same as a second stage after 25 s (`PTT_NOSIGNAL_MS`), for transmissions keyed over Wi-Fi only. On the serial path the host plays its own audio, and the node does not see it.
  - The threshold is below the quietest 1750 Hz level of the page. It is not measured against a real microphone: a noisy room can count as signal, and then the 180 s maximum still applies.
- **Order:** no signal 20 s (host), 25 s (node); maximum 180 s (host, together with the radio TOT of 180 s at the latest), 185 s (node, a fallback behind the TOT); watchdog 1 s. Every press stays a GO.
