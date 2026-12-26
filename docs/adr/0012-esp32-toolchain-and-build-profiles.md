# ADR-0012: ESP32 toolchain, build profiles and board binding
Status: proposed (#22). **Update 2026-12-26:** the first build exists, see `firmware/README.md`. Chosen for it is ESP-IDF v5.5.7 in `docker.io/espressif/idf@sha256:aa17bee083eb2dddc80b9e42303da1b37c2339cec539fcb38ebf32c5c3e5cafe`. Until build-profile v2 carries release tag and digest machine-readably (point 2), they stand in `firmware/README.md` and are enforced by `tools/build_firmware.sh`, which refuses an image that is not pinned by digest. No board has been flashed yet. The licence is checked: registry entry `espressif-esp-idf` is `approved-for-simulation` (Apache-2.0 against the pinned tree's LICENSE, #124).

## Context
The common base for ESP32 nodes (#22) needs one way to build firmware for several board families: the classic ESP32 of BORG-01, and later ESP32-S3, Heltec and PoE boards. The rules for this are:
- **No forks:** the operator asks for no project-specific core fork and no universal pin map or PSRAM assumption.
- **Reproducible:** builds must be reproducible and have a pinned toolchain.
- **Hardware-free CI:** CI never touches hardware, and every flash needs its own GO (#23).

The repository already has the hardware-free pieces:
- board profiles and pin checks (ADR-0010);
- the HQF report contract (ADR-0011);
- partition tables (`tools/check_partitions.py`);
- build profiles (`tools/check_build.py`);
- the OTA reference model with board binding (docs/NODE.md, N17).

What is missing is the decision how a real build uses them.

## Decision
1. **ESP-IDF is the reference framework.**
   - It is maintained by the chip vendor. Which of the targets in `borg.build_profile.TARGETS` a release supports depends on the release; newer chips such as the ESP32-C6 need newer releases.
   - **Licence not checked yet:** upstream states Apache-2.0. Whether it may be combined with the project's GPL-3.0-or-later software is decided only after the check against its LICENSE file under ADR-0005. Until then the entry `espressif-esp-idf` in `contracts/upstream-registry.v1.json` stays at `discovered`, with `verified: false`.
   - BORG code lives in its own components on top of an unmodified ESP-IDF. There is no fork.
2. **The toolchain is pinned.**
   - A build names one exact ESP-IDF release tag and one container image by digest; a branch name or `latest` is not allowed.
   - Both go into the build profile once the first build exists. That needs a new contract version, `borg.build-profile` v2.
   - The version itself is chosen when the first build is made, not in this ADR.
3. **The build profile is the single entry point.** A build takes its inputs from `hardware/builds/<id>.json`:
   - the target, the board profile and the partition table;
   - the PSRAM need.

   It must pass `tools/check_build.py`. The partition table already comes from the profile (v1). `sdkconfig.defaults` is meant to come from it as well, but v1 has no field for it and there is no generator yet; that is part of `borg.build-profile` v2. Nothing board-specific is edited by hand in a build directory.
4. **The pin registry comes from a checked assignment.** Firmware takes its GPIO numbers only from a pin assignment that passes `tools/check_pins.py` for the board profile (ADR-0010). There is no pin constant in component code.
5. **Images are bound to a board.**
   - Every image names its board profile id inside the signed image. A node refuses an image for another board or for none, as in rule N17 of the OTA reference model.
   - Where the id lives in the real ESP-IDF image is still open. Two options are the application description or a dedicated section. It must be covered by the signature and secure version.
6. **CI builds, it never flashes.**
   - CI may build images, check sizes against the partition table and run host-side tests.
   - It never flashes, opens a serial port or runs on a runner with hardware attached.
   - Untrusted code from public pull requests never runs on networked or hardware-attached runners (AGENTS.md, ADR-0005). That includes any build of such code.
7. **HQF runs only on the bench.** The hardware qualification firmware is one more build profile per board. It runs only on a board allocated in the lab (JAR-JAR #15, BORG #23), after a separate GO, and reports in `borg.hqf-report` v1.

## Open points
- **ESP-IDF:** which release, and whether its long-term support window fits.
- **Container:** image source and digest. ADR-0005 allows upstream programs on the hosted CI runner only from the distribution's package archive. Running an ESP-IDF container there needs its own decision, either an amendment to ADR-0005 or a different build environment.
- **Licence and registry:** the ADR-0005 check of ESP-IDF, including the NOTICE obligations of Apache-2.0, and the move of its registry entry beyond `discovered`.
- **sdkconfig from the profile:** a field in `borg.build-profile` v2 and a generator for `sdkconfig.defaults` (point 3).
- **Board binding:** where the board id and secure version sit in the real image (point 5).
- **Signing:** key handling outside the repository (NODE.md N12) and the secure boot scheme. eFuse changes are irreversible and need their own GO.
- **Other boards:** profiles for the ESP32-S3 and the Heltec and PoE boards, each with its own evidence.

## Consequences
- **Reuse:** the existing checks become the build's input checks, and no second set of rules is written.
- **Not proven:** whether the firmware fits the 1.875 MiB OTA slots without PSRAM. The build profile reports the budget as `unknown` until a real image size exists.
- **Contract change:** the first real build changes the contract (`borg.build-profile` v2 with toolchain pin). That is intended: this ADR describes what must be pinned before the first build counts.
