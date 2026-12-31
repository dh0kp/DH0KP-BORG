# Running borg-core on a shared Linux host (#24), plan

Status: **plan, host part 1 done** (2026-12-31, #24). Nothing in this repository installs, enables or starts a service. Each step below that touches a host needs a separate operator GO in #24. No host-specific values (names, addresses, users, paths) are recorded here. The preflight determines them locally at runtime.

## Principles
- **Separation:** own repository checkout, own unprivileged runtime account, own data, log and backup paths, own port. No shared credentials, no sudo, no access to the Docker socket.
- **Simulated data only:** at this stage the unit runs `borg.core` with `contracts/examples` and `SimulatedNodes`. `/health` and `/v0/snapshot` then show simulated modules, not real nodes, until authenticated registration (#22) exists.
- **Exposure:** loopback only. The core API (`python3 -m borg.core`, docs/CORE.md) is read-only, refuses non-loopback binds and rejects non-loopback `Host` headers until authenticated access exists.
- **Fail-safe:** if the core stops or fails, nothing is transmitted and nothing moves. Nodes keep their local guard (#5), and the registry never commands anything.
- **Coexistence:** the service must not affect existing services. Resource limits are enforced by systemd/cgroups, and heavy builds run through the host's single build slot.

## Resource budget (starting values, to be confirmed by measurement)
The shared host is small (a few CPU cores, a few GB RAM; actual values recorded in #24). The values below are conservative starting points for a pure-Python, read-only registry. They are not measured results.

| Resource | Limit | Rationale |
|----------|-------|-----------|
| CPU | `CPUQuota=25%`, `Nice=10` | Registry and JSON only; leaves the cores to existing services |
| Memory | `MemoryHigh=192M`, `MemoryMax=256M` | Python process plus a small registry |
| Tasks | `TasksMax=64` | HTTP threads are short-lived |
| IO | `IOSchedulingClass=idle` | No IO-heavy work |
| Disk | at least 200 MiB free in the data path (preflight) | Logbook database and backups later |

Measure before enabling (a foreground run needs no installation): RSS and CPU of `python3 -m borg.core` under a typical poll rate. Record the results in #24 and adjust the unit.

## Port / USB conflict matrix
| Resource | BORG use | Conflict rule |
|----------|----------|---------------|
| TCP 8740 on loopback | borg-core API (proposed default) | Preflight checks it is free. If it is taken, choose another port and record it in #24. Never share a port with another lane. |
| TCP 8073 on loopback | RX monitor page `borg-monitor.service` (#23), published on the tailnet by the operator with `tailscale serve` | Receive only, every request needs the operator's Tailscale login (ADR-0014 amendment). |
| Other TCP ports | none | No listening sockets beyond loopback |
| USB / serial | **none** | No device access (`PrivateDevices=yes`, `DevicePolicy=closed`). Boards only through the shared lab allocation (exclusive lease with owner, expiry and STOP) and only for provisioning and recovery. Never by `ttyUSB` number. |
| RF / PTT / actuators | none | The core has no output. TX and motion stay with the node's local guard and hardware interlocks. |

## Install plan (after operator GO)
1. Run the preflight as the runtime account: `python3 tools/preflight.py --json --data <data dir>`. The output contains no host details and can be pasted into #24. Expect `data-dir` to FAIL until step 2 has created the directory; everything else must pass.
2. Check out a reviewed release tag into the runtime account's home and create the data directory (`mkdir -p` as the runtime account); `ReadWritePaths=` needs it to exist. Rerun the preflight with `--data` pointing at it.
3. Fill in the placeholders in `deploy/systemd/borg-core.service` and install the unit. This step needs the operator, because installing a system unit requires privileges the lane does not have.
4. `systemctl start borg-core`, then `curl -s http://127.0.0.1:8740/health`.

Example install block (run successfully on the host on 2026-12-31, #24), as the operator account with sudo. Set the three values at the top for the host; they are not recorded here:

```bash
(
set -eo pipefail
RU=<runtime account>
P=<runtime account's checkout>
D=<data dir>
U=/etc/systemd/system/borg-core.service
sudo install -d -o $RU -g $RU -m 0750 $D
sudo -u $RU python3 -I $P/tools/preflight.py --port 8740 --data $D
sudo -u $RU cat $P/deploy/systemd/borg-core.service \
  | sed -e "s#@RUNTIME_USER@#$RU#g" -e "s#@PREFIX@#$P#g" -e "s#@DATA@#$D#g" \
  | sudo tee $U.neu >/dev/null
sudo grep -q '^ExecStart=/usr/bin/python3 -m borg.core' $U.neu && ! sudo grep -q '@' $U.neu \
  || { echo "unit incomplete, nothing enabled"; sudo rm -f $U.neu; exit 1; }
sudo mv $U.neu $U
sudo systemctl daemon-reload
sudo systemctl enable --now borg-core
)
```

Two traps this block avoids, both hit on the first attempt:
- The operator account may not read the runtime account's home. Reading the template as the runtime account (`sudo -u "$RU" cat`) avoids that.
- Without `pipefail`, a failed `sed` at the head of the pipe still lets `tee` write an **empty** unit file, and systemd treats an empty unit as masked ("Unit … is masked"). The block writes to a temporary file, checks that it is complete, and only then moves it into place.

Isolation check: compare `systemctl show -p MainPID --value borg-monitor` before and after `systemctl restart borg-core`. The PID must not change.
5. Record the measured resource use and adjust the limits.

## Uninstall / rollback
1. `systemctl disable --now borg-core`. Nodes are not affected, because they never depend on the core for safety.
2. Remove the unit file and run `systemctl daemon-reload`.
3. Remove the checkout. Keep the data directory until a backup is confirmed.
4. Rollback to a previous version: check out the previous tag and restart. The logbook refuses databases with a newer schema, so restore the backup made before the upgrade.

## Acceptance (from #24, still open)
- [ ] Repo side: ADR, plan, preflight, unit template, budget, matrix (this document, ADR-0004), done once reviewed and merged
- [x] Host side after GO, part 1 (2026-12-31, #24): borg-core runs as a service next to borg-monitor; restarting borg-core left borg-monitor's PID unchanged; /health ok before and after; 13.9 MB of the 256 MB limit, 3 tasks (evidence: https://github.com/dh0kp/DH0KP-BORG/issues/24#issuecomment-8248276132). Still open: resource use measured over a longer period
- [ ] USB exclusivity incl. competing-access test and STOP; autonomous ESP32 agents without USB: **awaiting bench evidence**

## RX monitor page as a service (#23)
`deploy/systemd/borg-monitor.service` keeps the receive-only monitor page for a Wi-Fi node running, also across reboots. The operator installs it; the lane has no root rights.
1. `/etc/borg/monitor.env` (mode 0644, no secret in it) with `BORG_NODE=`, `BORG_TAILNET=` (MagicDNS name of the host) and `BORG_TAILNET_LOGIN=` (the operator's Tailscale login). The node key stays in the runtime account's `~/.config/borg/node.key`.
2. Fill in `@RUNTIME_USER@` and `@PREFIX@`, install the unit to `/etc/systemd/system/`, then `systemctl daemon-reload` and `systemctl enable --now borg-monitor`.
3. `tailscale serve --bg 8073` (once; Funnel stays off). Check: `journalctl -u borg-monitor -n 20`.
4. Remove: `systemctl disable --now borg-monitor`, `tailscale serve --https=443 off`, delete the unit and `/etc/borg/monitor.env`.
The service runs the checked-out tree: after a merge, `systemctl restart borg-monitor`.
TX from the tailnet page (operator decision 2026-12-29, ADR-0014 amendment 2): add `BORG_TX=--tx-node --tailnet-tx` to `/etc/borg/monitor.env`, then `systemctl restart borg-monitor`. Remove the line to go back to receive only.
