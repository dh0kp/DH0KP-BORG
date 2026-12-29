# usb_host_uac (vendored)

- Upstream: espressif/usb_host_uac **1.5.1** from the ESP Component Registry, built from
  github.com/espressif/esp-usb, path host/class/uac/usb_host_uac, commit 023718fea39ce36f6af3299a1a9e28cff059fc06.
- Archive: espressif__usb_host_uac-v1.5.1.zip, SHA-256 in contracts/upstream-registry.v1.json (`espressif-esp-usb-uac`).
- Licence: Apache-2.0 (LICENSE here, unchanged). Compatible one-way with GPL-3.0-or-later.
- Files: include/, uac_host.c, uac_descriptors.c, Kconfig and LICENSE are unchanged. CMakeLists.txt is
  replaced (no cmake_utilities in the offline build; the version macros are set directly).
  idf_component.yml, examples and tests are left out.
- Used by firmware/borg-node/main/audio.c only, for the S3 build (ADR-0019, #23).
