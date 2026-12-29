# ADR-0013: K1 Adapter V1.1 – accepted exception: direct PTT wiring without a fail-safe stage
Status: accepted by the operator (dh0kp), 2026-12-26 (#6, #123). Records of the decisions: [risk accepted with TOT](https://github.com/dh0kp/DH0KP-BORG/issues/6#issuecomment-8100244507), [antenna amendment](https://github.com/dh0kp/DH0KP-BORG/issues/6#issuecomment-8100360651), [renewed with the corrected risk](https://github.com/dh0kp/DH0KP-BORG/issues/6#issuecomment-8100907552). Time-limited: until a switching stage or a host-independent ESP32 supply is fitted.

## Context
- **The rule:** AGENTS.md requires local fail-safe behaviour. A network or server failure must not trigger a transmission; default to RX/stop.
- **The wiring:** the operator's wiring plan for the K1 Adapter V1.1 connects BLAU (3.5 mm sleeve, PTT / radio RXD) **directly** to ESP32 IO27, without any component.
- **The risk:** the ESP32 is powered over USB from a host. If the host fails, reboots or shuts down, the USB port is switched off or the cable is pulled, the ESP32 has no power. Its protection diodes then probably pull BLAU low, and the radio transmits.
  - No firmware can prevent this.
  - Only the radio's time-out timer (TOT) ends the transmission.
  - The review of #123 found this. The operator was asked in a separate question whether to fit a switching stage (recommended), accept the risk with TOT, or leave BLAU disconnected.

## Decision
The operator accepts the risk for V1.1, under these binding conditions (the operating rule of `hardware/adapters/borg-k1-adapter-v1.1.md`):
1. **VOX OFF** in the radio menu.
2. **TOT short**, at most 15 s, so a transmission caused by a powerless ESP32 ends after that time.
3. **Antenna or dummy load:** for receive operation the antenna may stay on while BLAU is connected, **only while the operator is present** (amendment of 2026-12-26, operator's answer „Antenne + Blau, Risiko annehmen“). The operator accepts the residual risk: a host failure can then cause an unintended transmission of up to the TOT (at most 15 s) over the antenna, on the channel's **transmit** frequency: with a repeater offset set that is the repeater input, and with CTCSS or a tone burst the carrier can open the repeater for up to 15 s. The amendment was first accepted with a wrong description ("probably on the receive frequency"); the operator renewed the confirmation with the corrected description on 2026-12-26 ("Antenne + Blau - bestätigt", #6). Every deliberate keying (PTT test, TX audio, UART TX) still needs a dummy load and the TX GO (#30); exception: the operator-keyed monitor TX of ADR-0014 may use the antenna.
4. **Order:** ESP32 powered first, radio on last; radio off first. **Never unattended:** the radio is switched off when nobody watches it.
5. **No firmware PTT and no UART TX on IO27** without the separate operator TX GO (#30) and the guard (#5); exception: ADR-0014 (monitor TX, every press is the GO) until #5 is built.

## Consequences
- **Status:** the adapter is documented as **not fail-safe**, in the wiring data, the pin file and `hardware/README.md`. A passing pin check (`inactive_level: high`) does not mean fail-safe here: the radio's pull-up holds IO27 high only while the ESP32 has power.
- **Scope:** this exception covers only BORG K1 Adapter V1.1 on BORG-01. It is no precedent for other nodes, and it does not change the TX gates (#5, #30) or any release gate.
- **End of the exception:** a later adapter version with a switching stage that stays off without power (e.g. an NPN transistor with a base pull-down), or with an ESP32 supply that does not depend on the host. At that point this ADR is superseded.

## Amendment 2026-12-29: TOT 180 s (#23)

Operator decision of 29.12.2026, [recorded in #23](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8175353329): condition 2 now reads **TOT at most 180 s**. The operator accepts the larger risk: a powerless ESP32 can key the radio until the TOT, that is, for up to 180 s instead of 15 s. BORG's own limits (ADR-0014 amendment 4): 20 s without signal ends first; the host maximum of 180 s ends at the latest together with the TOT; the node's 185 s lies behind the TOT and is only a fallback. Every other condition is unchanged.
