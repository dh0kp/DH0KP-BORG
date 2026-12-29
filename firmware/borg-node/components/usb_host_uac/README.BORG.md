# usb_host_uac (vendored)

- Upstream: espressif/usb_host_uac **1.5.1** from the ESP Component Registry, built from
  github.com/espressif/esp-usb, path host/class/uac/usb_host_uac, commit 023718fea39ce36f6af3299a1a9e28cff059fc06.
- Archive: espressif__usb_host_uac-v1.5.1.zip, SHA-256 in contracts/upstream-registry.v1.json (`espressif-esp-usb-uac`).
- Licence: Apache-2.0 (LICENSE here, unchanged). Compatible one-way with GPL-3.0-or-later.
- **Modified by BORG (Apache-2.0 section 4(b)):** `uac_host.c` is changed. From firmware 0.6.5 (#23,
  PR #206) it carries diagnostic counters for the IN (capture) transfers: the global
  `borg_uac_rx_xfers`, `borg_uac_rx_pkts`, `borg_uac_rx_bad`, `borg_uac_rx_bytes`, `borg_uac_rx_ovf` and
  `borg_uac_rx_err`, counted in `stream_rx_xfer_done()` and printed by main/audio.c as `BORG UACDIAG`.
  The change only counts; it does not alter what the driver does. Every change is marked `BORG` in the
  file, and a notice at the top of the file says so.
- Files: include/, uac_descriptors.c, Kconfig and LICENSE are unchanged. uac_host.c is changed as above.
  CMakeLists.txt is replaced (no cmake_utilities in the offline build; the version macros are set directly).
  idf_component.yml, examples and tests are left out.
- Used by firmware/borg-node/main/audio.c only, for the S3 build (ADR-0019, #23).
