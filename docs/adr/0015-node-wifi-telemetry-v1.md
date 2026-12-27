# ADR-0015: Node Wi-Fi telemetry `BORG/1`, stage 1 (send only)
Status: proposed (#22, #130). The operator asked for Wi-Fi on 2026-12-26 so that the node can stand anywhere; this records the wire format and its limits.

## Context
- **The goal:** an ESP32 node reports over Wi-Fi without a USB cable to the host.
- **What exists:** `docs/NODE.md` defines the node contract. N16 asks for `register` and `heartbeat` messages that fit `borg.core.Registry`. `borg.core.auth.NodeClient` signs these and POSTs them, but only to a core on loopback, on purpose (it refuses any other address). There is no core endpoint for a node on the LAN yet, and no transport for it with its own threat model (#1, #2).
- **The firmware so far** prints BORG lines (BOOT, HB, PTT, RXD) on the USB console, checked by `borg.fwlog`.

## Decision
1. **Stage 1 sends only.** The firmware reads no socket. Nothing on the network can provision, key, reset or configure the node (N5). PTT stays on the USB console with its 1 s watchdog (ADR-0014).
2. **Wire format `BORG/1`, version in the first word:** one UDP datagram per BORG console line, broadcast to port 47801:
   `BORG/1 node=<borg-xxxxxx> boot=<8 hex, random per boot> seq=<n, from 1 per boot> <line> mac=<64 hex>`.
   `mac` is HMAC-SHA256 with a 32-byte key over everything before ` mac=`. A later incompatible format gets a new first word.
3. **Why not `NodeClient` and N16 now:** that needs a core endpoint reachable from the LAN, with authentication and replay rules for that path. That belongs to #1/#2 and gets its own ADR. `BORG/1` carries the existing console lines unchanged, so `borg.fwlog` and later an adapter to `Registry.heartbeat` can use them. This ADR does not satisfy N16.
4. **Provisioning (N6):** only on the USB console, only in UNPROVISIONED. `PROV CLEAR` on the USB console is the local factory reset (whole NVS partition, see Limits); a second `PROV` without it is refused (`need=clear`). WPA2 with an 8 to 63 byte passphrase, or an open network only when asked for explicitly (`-` in place of the passphrase, `tools/node_provision.py --open`; amended 2026-12-27, firmware 0.4.4, because the operator's network is open). The node never falls back to an open network on its own: a WPA2 setting keeps the WPA2 threshold.
5. **Sending never blocks the keying task:** console lines are copied into a queue; a separate low-priority task signs and sends. A full queue drops the telemetry line, never the console line.

## Limits (accepted for stage 1)
- **Replays:** the receiver (`borg.node.telemetry.Receiver`) keeps the last `seq` per node and boot id in memory only. After a restart of the receiver, old datagrams of a still-running boot are accepted once each. Telemetry is display only, nothing acts on it.
- **Confidentiality:** the datagrams are signed, not encrypted. Anyone on the LAN can read HB, PTT and RXD lines (the radio's TXD bytes).
- **Storage:** NVS is not encrypted (no flash encryption, the eFuses stay untouched). SSID, passphrase and key lie in clear text in the node's flash, in namespace `borg`; whoever has the board can read them. The Wi-Fi driver keeps its own copy in RAM only (`esp_wifi_set_storage(WIFI_STORAGE_RAM)`, `CONFIG_ESP_WIFI_NVS_ENABLED=n`), and the PHY calibration is not stored (`CONFIG_ESP_PHY_CALIBRATION_AND_DATA_STORAGE=n`).
- **Factory reset:** `PROV CLEAR` erases the whole NVS partition, also remains in `nvs.net80211` or `phy` from earlier images (0.4.0 and 0.4.1 let the driver store its copy). The firmware also erases the partition at boot when `nvs_flash_init` reports it full or in a newer format. Erasing marks flash pages as erased; whether every copy is gone on BORG-01 is not checked on the bench yet.
- **PTT during PROV:** a `PROV` line first releases PTT and locks it until `PTT U` (`BORG PTT off reason=prov`), because writing or erasing NVS can take longer than the 1 s watchdog. `PROV CLEAR` erases without opening NVS, so the factory reset also works when NVS cannot be opened. The boot report says `radio=wifi` only when the station really started.
- **Open network (0.4.4):** on an open network the link has no encryption and no authentication of the access point. Anyone in range reads the telemetry, and an access point with the same SSID can take the node over; it then receives only signed telemetry, because the node reads no socket and acts on nothing from the network. The receiver still checks every signature.
- **Not measured:** the stack use of the tasks and the PTT timing with Wi-Fi active. Until a bench run with Wi-Fi shows them, they are unproven.

## Consequences
- **Power:** a node on its own power bank does **not** end the risk of ADR-0013. An empty power bank, a pulled cable or a bank that switches off at low current leaves the ESP32 without power, and then BLAU keys the radio up to its TOT, just as with a host failure. ADR-0013 applies unchanged to every power source.
- **Next stages,** each with its own ADR and operator decision: commands and PTT over the network (needs the guard #5 and #30), registration with a core over the LAN (N16), audio over Wi-Fi.
