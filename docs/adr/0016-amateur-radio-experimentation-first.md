# ADR-0016: Amateur radio experimentation first
Status: proposed (#1, #17). Records the operator guideline of 2026-12-26 (#17) as the project-wide working rule.

## Context
- **What BORG is:** a non-commercial, open amateur radio development project. It is not an industrial radio service or safety-critical communication infrastructure. Building, rebuilding, software, measurement, controlled trials and real contacts are the purpose of the project. A failed trial or a measured limit is a result.
- **The problem:** without a rule for how much checking a step needs, every step tends towards the heaviest review. Then simulation never ends, and ordinary supervised operation that the licence already allows is treated like an autonomous station.
- **The sources:** the operator's guideline in #17 cites AFuG §§ 2, 5, 7; AFuV §§ 11, 12, 13, 13a, 16, 17; ITU RR No. 1.56. This ADR only refers to them. It is a working rule for the project, not legal advice, and it does not decide whether a particular transmission is lawful.

## Decision
1. **Five stages.** Every piece of work names its stage. The checking it needs follows from the real hazard of that stage, not from a release process for products.

   | Stage | What | Needs | Example in BORG |
   |---|---|---|---|
   | A | Development and simulation: code, offline fixtures, device profiles, reversible design work, read-only analysis | tests and CI; no hardware allocation | QSO engine (#19, #43), status check (#133) |
   | B | Electrical bench qualification with RF and PTT safely isolated | lab allocation, identified board, written measurements | flashing and boot log of BORG-01 (#23), Wi-Fi telemetry bench (#22) |
   | C | Alignment and measurement on a transmitter with free radiation effectively prevented (suitable load, attenuation, shielding) | dummy load or attenuator, existing instruments, short traceable record | K1 adapter checklist and PTT on a dummy load (#6) |
   | D | Supervised regular live operation within the licence, a checked configuration and a valid TX release | the licensed operator decides each transmission; local watchdog, timeout and STOP | manual: operator-keyed monitor TX, every press is a GO (ADR-0014, #30); assisted: the QSO engine proposes a transmission and keys only after the operator's approval and through the guard (#19, #43, gate `assisted-attended`/`hf-tx`, released by the operator on 2027-01-02 in #17) |
   | E | Remote operation, unattended or automatic stations, AI-driven operation, contest scoring | an open release gate with operator decision, date and evidence (docs/RELEASE_GATES.md) | `remote` / `hf-tx` released by the operator on 2026-12-29 (#17), all other gates closed; contest only in shadow mode (#18) |

   Results of stage A or B are never reported as a live acceptance (C, D or E). Results of receiving never prove anything about transmitting.
2. **Three kinds of requirement, named as such.** Every rule in an issue, ADR or gate says which kind it is:
   - **Legal requirement:** follows from the licence and the regulations (for example identification, minimising unwanted emissions, preventing free radiation during alignment). It binds always.
   - **Operator contract:** decided by the operator for this project (for example the single GO for each BORG-controlled transmission in #30, the lab allocation, the TOT risk acceptance in ADR-0013, the issue status model of #1 and the independent review before each merge). It binds until the operator changes it; the lane does not loosen it by PR.
   - **Voluntary quality standard:** what the project itself chose to work well (for example reproducible firmware builds, the format of ADRs, the wording of status blocks). It may be adjusted by PR, with independent review.
3. **No general authority GO for ordinary operation.** Ordinary supervised operation inside the licence (stage D) does not wait for a request to the authority. A request or exception is only for a mode or deviation that needs one, or where there is real doubt (stage E, or an experiment outside the general conditions).
4. **Dormant gates do not block independent work.** Stage A work and read-only analysis go on while TX, contest or remote gates are closed. Physical work, device access and processing of real radio content stay within the release that applies to them. If something is unclear, the lane names exactly one missing point and goes on with other safe work.
5. **What stays binding:** concrete evidence, fail-safe default (RX, stop), STOP, real blockers, test levels (docs/TESTING.md), RX at boot and disconnect, RF and personal safety, the guard rules H1–H6 (docs/GUARD.md) with only the exceptions the operator decided and recorded (ADR-0013, ADR-0014), and that the licensed operator, not a script or an AI, decides on actual transmission. No test of an unknown PTT circuit on a freely radiating transceiver.
6. **Nothing is released by this ADR.** All gate states stay as they are. The single-GO principle of #30 is unchanged until the operator decides otherwise in a separate, explicit decision. This ADR opens no gate and starts no hardware, host or RF action.

## Consequences
- An issue or PR names its stage (A–E). For a step at stage B or higher it names the release it relies on.
- docs/RELEASE_GATES.md and AGENTS.md refer to this ADR; the gate register is unchanged.
- Reception, recording, data protection and public content (#20, #31, #25) stay separate questions: the experimental purpose is no general permission to record or publish.
- DB0SE and other relays are third-party stations in regular use: normal considerate operation, no continuous, looping or automatic opening tests, no change to the relay without its operator.

## Kurzfassung (DE)
BORG ist ein nichtkommerzielles Amateurfunk-Entwicklungsprojekt; das Experiment ist der Zweck, nicht die Ausnahme. Jede Arbeit nennt ihre Stufe: A Entwicklung/Simulation, B elektrische Bench-Qualifikation mit isolierter HF/PTT, C Abgleich/Messung ohne freie Abstrahlung (Last), D beaufsichtigter regulärer Live-Funkbetrieb mit gültiger TX-Freigabe, E Remote/Automatik/KI/Contest nur mit offenem Gate. Anforderungen werden als Rechtsanforderung, Betreibervertrag oder freiwilliger Qualitätsstandard benannt. Kein pauschales Behörden-GO für gewöhnlichen zulässigen Betrieb; ruhende Gates blockieren Entwicklung nicht. Sicherheit, STOP, Evidenz und das Einzel-GO für jede BORG-gesteuerte Aussendung bleiben bindend; diese ADR gibt nichts frei.
