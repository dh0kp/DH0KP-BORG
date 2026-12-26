# DH0KP-BORG

**Open Radio Assimilation Project — Old hardware. New intelligence.**

*Assimilate. Don't replace. / Mach flott den Schrott.*

An independent amateur-radio open hardware/software initiative by DH0KP: retrofit existing radios and station peripherals with modern, modular, networked control and signal processing rather than discarding working analog RF hardware.

## Goals
- Reversible interfaces first; keep useful RF stages, original controls and protection circuits.
- Low-cost ESP32 and Linux platforms; Ethernet preferred for fixed installations.
- Separate audio/DSP, IF, synthesis, conversion, filtering, amplification and station control.
- Initial prototypes: Baofeng UV-5R++ (FM), TRIO TS-700G (2 m all-mode), antenna rotator; TS-520 HF transceiver if available.
- First HF target: 10 m. Long-term: modular HF transceiver up to 100 W, with band-specific VHF/UHF extensions. These are development goals, not current capabilities.
- Separate laboratory applications: RF spectrum/filter analysis, suitably isolated power-quality instrumentation and 868 MHz LoRaWAN experimentation.

## Getting involved
Start with [the architecture](docs/ARCHITECTURE.md), [roadmap](docs/ROADMAP.md), [hardware registry](hardware/README.md) and [contribution rules](CONTRIBUTING.md). See the [issue tracker](../../issues) for work packages.

**Status:** bootstrap / concept. No hardware functionality or transmitter performance has yet been validated. Do not connect circuits based on unverified pinouts. Do not operate experimental transmitters without appropriate authorization, local TX inhibition, suitable load and measurements.

Software is licensed under GPL-3.0-or-later and original hardware designs under CERN-OHL-S-2.0; see [LICENSING.md](LICENSING.md). The licence for documentation and data is still pending (#3): until then, no licence is granted for those parts. No third-party manuals or proprietary firmware are included.

73 de DH0KP
