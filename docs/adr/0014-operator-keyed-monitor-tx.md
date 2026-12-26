# ADR-0014: Operator-keyed TX from the RX monitor, outside `borg.guard.TxGuard`
Status: accepted by the operator (dh0kp), 2026-12-26 ([TX GO, #30](https://github.com/dh0kp/DH0KP-BORG/issues/30#issuecomment-8100607496), [antenna allowed, #30](https://github.com/dh0kp/DH0KP-BORG/issues/30#issuecomment-8105132001), #129). Amends ADR-0013 conditions 3 and 5 for this one path. Interim: until the guard (#5) owns this path.

## Context
- **The rule so far:** PTT goes only through the local guard (`borg.guard.TxGuard`, docs/GUARD.md) and a gate-checked path (docs/ADAPTERS.md). The audio path never keys (docs/AUDIO.md).
- **The request:** for the first supervised repeater test on DB0SE the operator asked for a 1750 Hz button and a hold-to-talk button in the RX monitor, wired to the K1 Adapter V1.1 (BLAU on GPIO27, ADR-0013).
- **The decision:** asked in a separate question with the safety layers listed, the operator chose „Freigabe, jeder Druck = GO“: every press on the page is the operator's own GO for exactly that transmission. The software never keys on its own.

## Decision
`tools/rx_monitor.py --tx-serial … --tx-device …` with `borg.radio_tx` and firmware 0.3.1 may key the radio **without** `TxGuard`, under these binding conditions:
1. **Only an operator's press keys.** A fixed 1750 Hz burst (5 s) or voice while the talk button is held. No schedule, no script, no remote API, no autonomous TX.
2. **Layers that release:**
   - **Firmware:** GPIO27 open-drain, released at boot and reset, 1 s watchdog, 16 s maximum.
   - **Host:** keepalive only during a transmission; it ends after 0.6 s without audio and after 15 s. Both ends need a new press. Every error and SIGTERM/SIGHUP sends `PTT U`.
   - **Radio:** TOT at most 15 s.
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
