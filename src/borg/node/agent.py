# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Node lifecycle reference model for the ESP32 common base (#22).

Deterministic state machine with injected time. The Wi-Fi/host link is the
injected callable `connect(now) -> bool`; the host side reads `outbox`.
No I/O, no sockets, no threads, no sleeps.

BOOT -> UNPROVISIONED (USB provisioning only here) -> CONNECTING -> ONLINE
ONLINE <-> DEGRADED (reconnect with capped exponential backoff, seeded jitter)
watchdog / unplanned reset -> RECOVERY -> BOOT; boot loop -> SAFE (local exit only)

Rules N1..N16 are listed in docs/NODE.md and tested in tests/test_node.py.
"""
from __future__ import annotations

import dataclasses
import random
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from borg.guard import LOCAL, MotorConfig, MotorGuard, MotorState, TxConfig, TxGuard, TxState, couple
from borg.manifest import MODULE_ID

from .config import ConfigError, ConfigStore
from .ota import OtaError, OtaManager
from .profiles import PROFILES, guard_manifest, manifest_for

USB = "usb"   # physical USB console at the node: the only provisioning source
NET = "net"   # every message that arrives over the host link

# Never accepted from the network, whatever the message says (N5).
LOCAL_ONLY_OPS = frozenset({"authorize", "enable", "clear_lockout", "provision", "factory_reset",
                            "recover", "config_local"})
# Resets that count towards boot-loop detection (planned reboots do not).
PLANNED_RESETS = frozenset({"ota", "local"})


class NodeState(str, Enum):
    BOOT = "boot"
    UNPROVISIONED = "unprovisioned"
    CONNECTING = "connecting"
    ONLINE = "online"
    DEGRADED = "degraded"
    SAFE = "safe"
    RECOVERY = "recovery"


@dataclass(frozen=True)
class NodeConfig:
    watchdog_s: float = 1.0            # max gap between tick() calls
    heartbeat_interval_s: float = 2.0  # node -> core heartbeat
    host_timeout_s: float = 6.0        # no host heartbeat for this long = link lost
    backoff_base_s: float = 1.0
    backoff_factor: float = 2.0
    backoff_cap_s: float = 60.0
    jitter: float = 0.25               # fraction, applied downwards only (cap holds)
    seed: int = 0
    telemetry_buffer: int = 32
    max_unplanned_resets: int = 3      # within boot_loop_window_s -> SAFE
    boot_loop_window_s: float = 60.0

    def __post_init__(self):
        for n in ("watchdog_s", "heartbeat_interval_s", "host_timeout_s", "backoff_base_s",
                  "backoff_cap_s", "boot_loop_window_s"):
            if not getattr(self, n) > 0:
                raise ValueError(f"{n} must be > 0")
        if self.backoff_factor < 1 or not 0 <= self.jitter < 1:
            raise ValueError("backoff_factor >= 1 and 0 <= jitter < 1 required")
        if self.telemetry_buffer < 1 or self.max_unplanned_resets < 1:
            raise ValueError("telemetry_buffer and max_unplanned_resets must be >= 1")


def backoff_delay(attempt: int, cfg: NodeConfig, rng: random.Random) -> float:
    """Delay before reconnect attempt `attempt` (0-based): min(cap, base*factor^n),
    reduced by up to `jitter` with a seeded RNG. Never exceeds the cap."""
    d = cfg.backoff_base_s
    for _ in range(max(0, attempt)):
        d *= cfg.backoff_factor
        if d >= cfg.backoff_cap_s:
            break
    d = min(cfg.backoff_cap_s, d)
    return d * (1.0 - cfg.jitter * rng.random())


class Node:
    def __init__(self, node_id: str, profile: str, connect: Callable[[float], bool], now: float, *,
                 config: NodeConfig | None = None, guard_id: str | None = None,
                 board: str = "sim-esp32 (no board)", firmware_version: str = "0.0.0-sim",
                 ota: OtaManager | None = None, verify_mac: Callable[[bytes, bytes], bool] | None = None,
                 tx_config: TxConfig | None = None, motor_config: MotorConfig | None = None,
                 read_inputs: Optional[Callable[[], dict]] = None, nvs: dict | None = None,
                 evidence_date: str | None = None):
        if not (isinstance(node_id, str) and MODULE_ID.fullmatch(node_id)):
            raise ValueError("node_id must match " + MODULE_ID.pattern)
        if profile not in PROFILES:
            raise ValueError(f"unknown profile {profile}")
        self.node_id, self.profile, self.connect = node_id, profile, connect
        self.cfg = config or NodeConfig()
        self.board = board
        self._fw = firmware_version
        self.guard_id = guard_id or (node_id.replace("BORG-", "BORG-GUARD-", 1)
                                     if PROFILES[profile].needs_guard else None)
        self.ota = ota
        self.read_inputs = read_inputs
        self.nvs = nvs if nvs is not None else {}   # survives reset and power loss
        self._date = evidence_date
        self.tx = TxGuard(tx_config, now)
        self.motor = MotorGuard(motor_config, now)
        couple(self.tx, self.motor)
        self.config_store = None
        if verify_mac is not None:
            self.config_store = ConfigStore(node_id, self._config_values(), verify_mac)
        self._rng = random.Random(self.cfg.seed)
        self.telemetry: deque = deque(maxlen=self.cfg.telemetry_buffer)
        self.telemetry_dropped = 0
        self.outbox: list = []
        self.events: list = []
        self.reset_count = 0
        self.last_reset_reason: str | None = None
        self._unplanned: list = []
        self.state = NodeState.BOOT
        self._boot(now, "power-on")

    # -- helpers -----------------------------------------------------------
    def _log(self, now: float, event: str) -> None:
        self.events.append((now, event))

    def _set(self, now: float, to: NodeState, reason: str) -> None:
        if self.state is not to:
            self._log(now, f"{self.state.value}->{to.value}:{reason}")
        self.state = to

    def _config_values(self) -> dict:
        t, m = self.tx.config, self.motor.config
        return {"tx.arm_timeout_s": t.arm_timeout_s, "tx.tx_timeout_s": t.tx_timeout_s,
                "tx.link_timeout_s": t.link_timeout_s,
                "motor.enable_timeout_s": m.enable_timeout_s,
                "motor.motion_timeout_s": m.motion_timeout_s,
                "motor.link_timeout_s": m.link_timeout_s,
                "motor.reverse_dead_time_s": m.reverse_dead_time_s,
                "node.heartbeat_interval_s": self.cfg.heartbeat_interval_s}

    def _apply_config(self, changes: dict) -> None:
        tx = {k[3:]: v for k, v in changes.items() if k.startswith("tx.")}
        mo = {k[6:]: v for k, v in changes.items() if k.startswith("motor.")}
        if tx:
            self.tx.config = dataclasses.replace(self.tx.config, **tx)
        if mo:
            self.motor.config = dataclasses.replace(self.motor.config, **mo)
        if "node.heartbeat_interval_s" in changes:
            self.cfg = dataclasses.replace(self.cfg, heartbeat_interval_s=changes["node.heartbeat_interval_s"])

    @property
    def firmware_version(self) -> str:
        return str(self.ota.running_version) if self.ota is not None else self._fw

    @property
    def outputs_off(self) -> bool:
        return not self.tx.ptt and self.motor.drive is None

    @property
    def active(self) -> bool:
        """TX authorized/keyed or motor enabled/moving: OTA is refused."""
        return (self.tx.state in (TxState.ARMED, TxState.KEYED)
                or self.motor.state in (MotorState.ENABLED, MotorState.MOVING))

    def _safe_outputs(self, now: float, reason: str) -> None:
        # N2: RX/stop. Lockouts survive guard reset (borg.guard).
        self.tx.reset(now, reason)
        self.motor.reset(now, reason)

    # -- lifecycle ---------------------------------------------------------
    def _boot(self, now: float, reason: str) -> None:
        self._set(now, NodeState.BOOT, reason)
        self._safe_outputs(now, f"boot:{reason}")
        if self.nvs.get("safe_latched"):
            # SAFE survives reset and power loss; only recover(LOCAL) clears it (N8).
            self._set(now, NodeState.SAFE, "safe-latched")
            self._last_tick = now
            return
        if self.ota is not None:
            try:
                self.ota.boot(now)
            except OtaError:
                self._set(now, NodeState.SAFE, "no-bootable-slot")
                return
        self._last_tick = now
        self._attempt = 0
        self._next_attempt = now
        self._host_seen: float | None = None
        self._host_hb_seen = False
        self._last_hb: float | None = None
        self._booted_at = now
        if self.nvs.get("provisioned"):
            self._set(now, NodeState.CONNECTING, "provisioned")
        else:
            self._set(now, NodeState.UNPROVISIONED, "no-credentials")

    def reset(self, now: float, reason: str) -> None:
        """Reset path (watchdog, brown-out, panic, OTA reboot, power loss)."""
        self.reset_count += 1
        self.last_reset_reason = reason
        self._safe_outputs(now, f"reset:{reason}")
        if self.ota is not None:
            self.ota.abort(now)  # RAM is lost: an interrupted download leaves its slot invalid
        if self.state is NodeState.SAFE or self.nvs.get("safe_latched"):
            self._set(now, NodeState.SAFE, f"reset-in-safe:{reason}")
            self._last_tick = now
            return
        if reason not in PLANNED_RESETS:
            w = self.cfg.boot_loop_window_s
            self._unplanned = [t for t in self._unplanned if 0 <= now - t <= w] + [now]
            if len(self._unplanned) >= self.cfg.max_unplanned_resets:
                self.nvs["safe_latched"] = True
                self._set(now, NodeState.SAFE, f"boot-loop:{reason}")
                self._last_tick = now
                return
        self._set(now, NodeState.RECOVERY, reason)
        self._last_tick = now

    def power_cycle(self, now: float) -> None:
        self.reset(now, "power-loss")

    def watchdog(self, now: float) -> bool:
        """Independent hardware watchdog timer: fires if tick() stalled."""
        if now - self._last_tick > self.cfg.watchdog_s or now < self._last_tick:
            self.reset(now, "watchdog")
            return True
        return False

    def tick(self, now: float) -> None:
        """Main loop; must run at least every `watchdog_s` (N7)."""
        if self.watchdog(now):
            return
        self._last_tick = now
        if self.read_inputs is not None:
            inp = self.read_inputs() or {}
            if "hw_inhibit" in inp:
                self.tx.set_hw_inhibit(inp["hw_inhibit"], now)
            if "estop" in inp:
                self.motor.set_estop(inp["estop"], now)
            for d, v in (inp.get("limits") or {}).items():
                self.motor.set_limit(d, v, now)
        self.tx.tick(now)
        self.motor.tick(now)
        s = self.state
        if s is NodeState.RECOVERY:
            self._boot(now, self.last_reset_reason or "recovery")
        elif s in (NodeState.CONNECTING, NodeState.DEGRADED):
            if now >= self._next_attempt:
                self._try_connect(now)
        elif s is NodeState.ONLINE:
            if self._host_seen is not None and not 0 <= now - self._host_seen <= self.cfg.host_timeout_s:
                self.link_lost(now, "host-timeout")
                return
            if self._last_hb is None or now - self._last_hb >= self.cfg.heartbeat_interval_s:
                self._emit_heartbeat(now)
            if self.telemetry:
                self.outbox.append({"type": "telemetry", "module_id": self.node_id,
                                    "samples": list(self.telemetry), "dropped": self.telemetry_dropped})
                self.telemetry.clear()
            if self.ota is not None and self.ota.in_trial:
                self.ota.confirm(self.health_check(now), now)
        if (self.ota is not None and self.state is not NodeState.SAFE
                and self.ota.trial_expired(now)):
            self.reset(now, "ota-trial-expired")  # next boot rolls back (N11)

    def _try_connect(self, now: float) -> None:
        ok = bool(self.connect(now))
        if ok:
            self._set(now, NodeState.ONLINE, "connected")
            self._attempt = 0
            self._host_seen = now
            self._host_hb_seen = False
            for m in self.manifests():
                self.outbox.append({"type": "register", "manifest": m})
            self._emit_heartbeat(now)
        else:
            delay = backoff_delay(self._attempt, self.cfg, self._rng)
            self._attempt += 1
            self._next_attempt = now + delay
            self._log(now, f"connect-failed:retry-in:{delay:.3f}")

    def link_lost(self, now: float, reason: str = "link-lost") -> None:
        """Simulated Wi-Fi drop or host silence (N3)."""
        if self.state is not NodeState.ONLINE:
            return
        self._set(now, NodeState.DEGRADED, reason)
        self._safe_outputs(now, reason)
        if self.ota is not None:
            self.ota.abort(now)
        self._host_seen = None
        self._attempt = 0
        delay = backoff_delay(self._attempt, self.cfg, self._rng)
        self._attempt = 1
        self._next_attempt = now + delay

    def health_check(self, now: float) -> bool:
        """Trial health: online, host heartbeat seen since boot, no node-level fault."""
        return self.state is NodeState.ONLINE and self._host_hb_seen

    # -- reports -----------------------------------------------------------
    def manifests(self) -> list:
        out = [manifest_for(self.profile, self.node_id, guard_ref=self.guard_id,
                            firmware_version=self.firmware_version, board_profile=self.board,
                            date=self._date)]
        if self.guard_id is not None:
            out.append(guard_manifest(self.guard_id, self.profile, date=self._date))
        return out

    def health_report(self, now: float) -> dict:
        return {"contract": "borg.node.health", "version": "0.1", "module_id": self.node_id,
                "guard_id": self.guard_id, "profile": self.profile, "state": self.state.value,
                "firmware_version": self.firmware_version, "board_profile": self.board,
                "slot": self.ota.active if self.ota is not None else None,
                "ota_trial": bool(self.ota is not None and self.ota.in_trial),
                "uptime_s": now - self._booted_at, "reset_count": self.reset_count,
                "last_reset_reason": self.last_reset_reason,
                "tx_state": self.tx.state.value, "motor_state": self.motor.state.value,
                "telemetry_buffered": len(self.telemetry), "telemetry_dropped": self.telemetry_dropped}

    def _emit_heartbeat(self, now: float) -> None:
        self._last_hb = now
        ids = [self.node_id] + ([self.guard_id] if self.guard_id else [])
        self.outbox.append({"type": "heartbeat", "module_ids": ids, "health": self.health_report(now)})

    def record_telemetry(self, sample, now: float) -> None:
        """Local function without host (N9): bounded buffer, oldest dropped."""
        if len(self.telemetry) == self.telemetry.maxlen:
            self.telemetry_dropped += 1
        self.telemetry.append((now, sample))

    # -- local (physical) inputs -------------------------------------------
    def provision(self, source: str, credentials: dict, now: float) -> bool:
        """USB provisioning; only in UNPROVISIONED (N6). Credentials are opaque
        and never appear in reports."""
        if source != USB or self.state is not NodeState.UNPROVISIONED or not credentials:
            self._log(now, f"deny-provision:{source}:{self.state.value}")
            return False
        self.nvs["provisioned"] = True
        self.nvs["credentials"] = dict(credentials)
        self._set(now, NodeState.CONNECTING, "provisioned")
        self._next_attempt = now
        return True

    def factory_reset(self, source: str, now: float) -> bool:
        if source != LOCAL:
            return False
        self.nvs.pop("provisioned", None)
        self.nvs.pop("credentials", None)
        self.reset(now, "local")
        return True

    def recover(self, source: str, now: float) -> bool:
        """Leave SAFE: local action only."""
        if source != LOCAL or self.state is not NodeState.SAFE:
            return False
        self._unplanned = []
        self.nvs.pop("safe_latched", None)
        self._boot(now, "local-recover")
        return True

    def local(self, op: str, now: float, **kw) -> bool:
        """Physical controls at the node; always LOCAL."""
        if self.state is NodeState.SAFE and op in ("authorize", "enable"):
            return False
        if op == "authorize":
            return self.tx.authorize(LOCAL, now)
        if op == "enable":
            return self.motor.enable(LOCAL, now)
        if op == "clear_lockout":
            a = self.tx.local_clear_lockout(LOCAL, now)
            b = self.motor.local_clear_lockout(LOCAL, now)
            return a or b
        if op == "config_local":
            if self.config_store is None:
                return False
            try:
                self._apply_config(self.config_store.apply_local(kw["changes"], LOCAL))
            except ConfigError:
                return False
            return True
        raise ValueError(f"unknown local op {op}")

    # -- network -----------------------------------------------------------
    def handle_network(self, msg: dict, now: float) -> dict:
        """Every host message. Network is never LOCAL: it can at most request (N5)."""
        op = msg.get("op") if isinstance(msg, dict) else None
        if op in LOCAL_ONLY_OPS:
            return self._deny(now, op, "local-only")
        if self.state is not NodeState.ONLINE:
            return self._deny(now, op, f"state:{self.state.value}")
        if op == "host_heartbeat":
            self._host_seen = now
            self._host_hb_seen = True
            self.tx.heartbeat(now)
            self.motor.heartbeat(now)
            return {"ok": True}
        ota_busy = self.ota is not None and self.ota.busy
        if op == "request_ptt":
            if ota_busy:
                return self._deny(now, op, "ota-in-progress")
            return {"ok": self.tx.request_ptt(NET, now)}
        if op == "release_ptt":
            self.tx.release_ptt(now)
            return {"ok": True}
        if op == "revoke":
            self.tx.revoke(now)
            return {"ok": True}
        if op == "move":
            if ota_busy:
                return self._deny(now, op, "ota-in-progress")
            try:
                return {"ok": self.motor.move(msg.get("direction"), NET, now)}
            except ValueError:
                return self._deny(now, op, "direction")
        if op == "stop":
            self.motor.stop(now)
            return {"ok": True}
        if op == "disable":
            self.motor.disable(now)
            return {"ok": True}
        if op == "config":
            if self.config_store is None:
                return self._deny(now, op, "no-config-key")
            try:
                changes = self.config_store.apply_network(msg.get("payload"), msg.get("mac"))
            except ConfigError as e:
                return self._deny(now, op, e.reason)
            self._apply_config(changes)
            return {"ok": True, "applied": sorted(changes)}
        if op in ("ota_begin", "ota_write", "ota_finish"):
            return self._ota(op, msg, now)
        return self._deny(now, op, "unknown-op")

    def _ota(self, op: str, msg: dict, now: float) -> dict:
        if self.ota is None:
            return self._deny(now, op, "no-ota")
        try:
            if op == "ota_begin":
                return {"ok": True, "slot": self.ota.begin(
                    version=msg.get("version"), size=msg.get("size"), sha256=msg.get("sha256"),
                    signature=msg.get("signature"), key_id=msg.get("key_id"),
                    busy=self.active or not self.outputs_off, now=now)}
            if op == "ota_write":
                if self.active:
                    self.ota.abort(now)
                    return self._deny(now, op, "busy-tx-or-motion")
                self.ota.write(msg.get("chunk", b""))
                return {"ok": True}
            self.ota.finish(now)
        except OtaError as e:
            return self._deny(now, op, e.reason)
        self.reset(now, "ota")  # reboot into the trial slot
        return {"ok": True, "rebooting": True}

    def _deny(self, now: float, op, reason: str) -> dict:
        self._log(now, f"deny-net:{op}:{reason}")
        return {"ok": False, "reason": reason}
