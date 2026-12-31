# Roadmap

All stages are planned, not complete. Issues are authoritative for progress.

| Stage | Goal | Evidence gate |
|---|---|---|
| M0 | Repo, licenses, CI, issues | Reviewed configuration and green bootstrap CI |
| M1 | Linux Core on available Pi; evaluate FRITZ!Box 7490 Edge | Inventory, reproducible simulation/API test; USB/Ethernet, recovery and Pi fallback (#16) |
| M2 | ESP32 Node | Identify board revision, backup and simulated discovery |
| M3 | Baofeng audio/PTT adapter | Verified K1 wiring/levels, RX test, fail-safe test without TX |
| M4 | Audio over IP / digital FM | Bench latency, PTT timeout, controlled dummy-load test |
| M5 | Rotor digital control | Type/voltage/position verified, interlock and fail-stop tests |
| M6 | TS-700G | Reversible VOX, digital VFO with original controls preserved, repeater/FM validation, RX IF (#7, #11) |
| M7 | 10 m HF front end | RX first, controlled low-power TX with spectral measurements |
| M8 | Modular linear PA | Thermal, duty-cycle, intermodulation and filtering evidence |
| M9 | Expanded station | Band-specific modules, antenna switch/tuner, remote operation, lab tools |
| M10 | Radio Ear/Voice and QSO Engine | Synthetic ASR/TTS tests, deterministic state machine, RX-only Shadow default (#19, #20) |
| M11 | Contest Engine and benchmark | Shadow logs, ADIF/EDI, rotor scan and separate regulatory/contest gates (#17, #18) |

See [Autonomous Radio Operator](AUTONOMOUS_RADIO_OPERATOR.md) for the architecture extension, operating modes and evidence gates. Autonomous live TX is not authorized by this roadmap.

Parallel research: surplus evaluation, Zynq/RFSoC/ADC-DAC options, 868 MHz experimentation, safe power-quality measurement, open hardware donations. Prefer stock hardware for initial milestones.
