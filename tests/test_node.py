# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract tests for the node reference model (#22). Simulation only, no sleeps."""
import hashlib
import hmac
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Health, Registry  # noqa: E402
from borg.guard import LOCAL, MotorState, TxState  # noqa: E402
from borg.manifest import validate  # noqa: E402
from borg.node import (PROFILES, USB, ConfigStore, Node, NodeConfig, NodeState, OtaError,  # noqa: E402
                       OtaManager, SlotState, backoff_delay, build_image, check_manifest,
                       guard_manifest, manifest_for)
from borg.node.config import ConfigError  # noqa: E402
from borg.node.ota import image_board, image_version, slot_limit  # noqa: E402

# TEST DOUBLES ONLY. Real firmware uses an asymmetric signature (public key on
# the node, signing key never in this repository). These keys are public.
TEST_ONLY_KEY = b"test-only-key-not-a-secret"
TEST_ONLY_KEY_ID = "test-only"
DATE = "2026-01-01"


def test_only_sign(data: bytes) -> bytes:
    return hmac.new(TEST_ONLY_KEY, data, hashlib.sha256).digest()


def test_only_verify(data: bytes, signature: bytes, key_id: str) -> bool:
    return key_id == TEST_ONLY_KEY_ID and isinstance(signature, bytes) and \
        hmac.compare_digest(test_only_sign(data), signature)


def test_only_mac(message: bytes, mac) -> bool:
    return isinstance(mac, bytes) and hmac.compare_digest(test_only_sign(message), mac)


CFG = NodeConfig(watchdog_s=1.0, heartbeat_interval_s=2.0, host_timeout_s=3.0, backoff_base_s=1.0,
                 backoff_factor=2.0, backoff_cap_s=16.0, jitter=0.25, seed=7, telemetry_buffer=4)
READY = {"hw_inhibit": False, "estop": False, "limits": {"cw": False, "ccw": False}}


class Link:
    """Simulated Wi-Fi/host link: connect(now) returns `up`."""

    def __init__(self, up=True):
        self.up, self.calls = up, []

    def __call__(self, now):
        self.calls.append(now)
        return self.up


def make(profile="audio-ptt", up=True, provisioned=True, ota=None, **kw):
    link = Link(up)
    nvs = {"provisioned": True} if provisioned else {}
    n = Node("BORG-NODE-01", profile, link, 0.0, config=CFG, ota=ota, verify_mac=test_only_mac,
             read_inputs=lambda: READY, nvs=nvs, evidence_date=DATE, **kw)
    return n, link


def online(n, now=0.0):
    n.tick(now)
    assert n.state is NodeState.ONLINE, n.state
    n.handle_network({"op": "host_heartbeat"}, now)
    return now


def keyed(n, now=0.0):
    online(n, now)
    assert n.local("authorize", now)
    assert n.handle_network({"op": "request_ptt"}, now)["ok"]
    assert n.tx.ptt
    return now


def moving(n, now=0.0):
    online(n, now)
    n.tick(now + 1.0)  # reverse dead time after reset
    n.handle_network({"op": "host_heartbeat"}, now + 1.0)
    assert n.local("enable", now + 1.0)
    assert n.handle_network({"op": "move", "direction": "cw"}, now + 1.0)["ok"]
    assert n.motor.drive is not None
    return now + 1.0


class LifecycleTests(unittest.TestCase):
    def test_boot_is_rx_stop(self):
        for profile in PROFILES:
            n, _ = make(profile)
            self.assertIs(n.state, NodeState.CONNECTING)
            self.assertEqual((n.tx.state, n.motor.state), (TxState.INHIBITED, MotorState.STOPPED))
            self.assertTrue(n.outputs_off)

    def test_unprovisioned_and_usb_provisioning_only_there(self):
        n, link = make(provisioned=False)
        self.assertIs(n.state, NodeState.UNPROVISIONED)
        n.tick(0.5)
        self.assertEqual(link.calls, [])  # no network without credentials
        self.assertFalse(n.provision("net", {"ssid": "x"}, 0.5))
        self.assertFalse(n.handle_network({"op": "provision"}, 0.5)["ok"])
        self.assertTrue(n.provision(USB, {"ssid": "test-only"}, 0.6))
        self.assertIs(n.state, NodeState.CONNECTING)
        self.assertFalse(n.provision(USB, {"ssid": "other"}, 0.7))  # not UNPROVISIONED any more
        n.tick(0.8)
        self.assertIs(n.state, NodeState.ONLINE)
        self.assertFalse(n.provision(USB, {"ssid": "other"}, 0.9))
        self.assertNotIn("test-only", json.dumps(n.health_report(0.9)))

    def test_link_loss_releases_ptt_and_stops_motor_lockout_kept(self):
        n, _ = make()
        keyed(n)
        n.link_lost(0.5)
        self.assertIs(n.state, NodeState.DEGRADED)
        self.assertFalse(n.tx.ptt)
        self.assertIs(n.tx.state, TxState.INHIBITED)  # authorization dropped too
        m, _ = make("rotor-io")
        t = moving(m)
        m.handle_network({"op": "host_heartbeat"}, t)
        m.motor.emergency_stop(t)
        m.link_lost(t + 0.1)
        self.assertIsNone(m.motor.drive)
        self.assertIs(m.motor.state, MotorState.LOCKOUT)  # lockout survives reset

    def test_motor_stops_on_link_loss(self):
        n, _ = make("rotor-io")
        t = moving(n)
        n.link_lost(t + 0.1)
        self.assertIsNone(n.motor.drive)
        self.assertIs(n.motor.state, MotorState.STOPPED)

    def test_host_silence_counts_as_link_loss(self):
        n, _ = make()
        keyed(n)
        for t in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5):
            n.tick(t)
        self.assertIs(n.state, NodeState.DEGRADED)
        self.assertTrue(n.outputs_off)

    def test_backoff_deterministic_bounded(self):
        import random
        seq = [backoff_delay(i, CFG, random.Random(7)) for i in range(12)]
        again = [backoff_delay(i, CFG, random.Random(7)) for i in range(12)]
        self.assertEqual(seq, again)
        self.assertTrue(all(0 < d <= CFG.backoff_cap_s for d in seq))
        self.assertTrue(all(d >= CFG.backoff_cap_s * (1 - CFG.jitter) for d in seq[4:]))
        self.assertLessEqual(backoff_delay(10_000, CFG, random.Random(1)), CFG.backoff_cap_s)

        def attempts(seed):
            cfg = NodeConfig(**{**CFG.__dict__, "seed": seed})
            link = Link(False)
            n = Node("BORG-NODE-01", "telemetry", link, 0.0, config=cfg, nvs={"provisioned": True},
                     evidence_date=DATE)
            t = 0.0
            while t < 200:
                n.tick(t)
                t = round(t + 0.25, 2)
            return link.calls
        a, b = attempts(7), attempts(7)
        self.assertEqual(a, b)
        gaps = [y - x for x, y in zip(a, a[1:])]
        self.assertTrue(all(g <= CFG.backoff_cap_s + 0.25 for g in gaps))
        self.assertGreater(gaps[-1], gaps[0])
        self.assertNotEqual(a, attempts(8))

    def test_reconnect_after_degraded(self):
        n, link = make()
        online(n)
        link.up = False
        n.link_lost(0.1)
        t = 0.1
        while t < 5:
            t = round(t + 0.25, 2)
            n.tick(t)
        self.assertIs(n.state, NodeState.DEGRADED)
        link.up = True
        while n.state is not NodeState.ONLINE and t < 40:
            t = round(t + 0.25, 2)
            n.tick(t)
        self.assertIs(n.state, NodeState.ONLINE)

    def test_watchdog_reset_path(self):
        n, _ = make()
        keyed(n)
        n.tick(5.0)  # 5 s since last tick > watchdog 1 s
        self.assertIs(n.state, NodeState.RECOVERY)
        self.assertEqual(n.last_reset_reason, "watchdog")
        self.assertTrue(n.outputs_off)
        n.tick(5.5)
        self.assertIn(n.state, (NodeState.CONNECTING, NodeState.ONLINE))
        m, _ = make()
        self.assertTrue(m.watchdog(2.0))  # independent hardware timer
        self.assertIs(m.state, NodeState.RECOVERY)

    def test_boot_loop_goes_safe_local_exit_only(self):
        n, _ = make()
        t = 0.0
        for _ in range(3):
            t += 2.0
            n.tick(t)  # each tick is late: watchdog
            if n.state is NodeState.RECOVERY:
                n.tick(t + 0.1)
                t += 0.1
        self.assertIs(n.state, NodeState.SAFE)
        self.assertFalse(n.handle_network({"op": "recover"}, t)["ok"])
        self.assertFalse(n.handle_network({"op": "host_heartbeat"}, t)["ok"])
        self.assertFalse(n.local("authorize", t))
        self.assertFalse(n.recover("net", t))
        self.assertTrue(n.recover(LOCAL, t))
        self.assertIs(n.state, NodeState.CONNECTING)

    def test_safe_survives_late_reset_and_power_loss(self):
        """Review #48: SAFE is left only by recover(LOCAL), also after the boot-loop window."""
        n, _ = make()
        t = 0.0
        for _ in range(3):
            t += 2.0
            n.tick(t)
            if n.state is NodeState.RECOVERY:
                n.tick(t + 0.1)
                t += 0.1
        self.assertIs(n.state, NodeState.SAFE)
        for later in (t + 70, t + 500):
            n.tick(later)            # late tick -> watchdog reset long after the window
            n.tick(later + 0.1)
            self.assertIs(n.state, NodeState.SAFE)
            n.power_cycle(later + 1)
            n.tick(later + 1.1)
            self.assertIs(n.state, NodeState.SAFE)
        # a fresh boot with the same NVS (cold start) is still SAFE
        n2 = Node("BORG-NODE-01", "audio-ptt", Link(True), t + 600, config=CFG,
                  verify_mac=test_only_mac, read_inputs=lambda: READY, nvs=n.nvs,
                  evidence_date=DATE)
        self.assertIs(n2.state, NodeState.SAFE)
        self.assertFalse(n2.handle_network({"op": "recover"}, t + 601)["ok"])
        self.assertTrue(n2.recover(LOCAL, t + 602))
        self.assertNotIn("safe_latched", n2.nvs)
        self.assertIsNot(n2.state, NodeState.SAFE)

    def test_network_can_never_authorize(self):
        n, _ = make()
        online(n)
        for op in ("authorize", "enable", "clear_lockout", "provision", "factory_reset", "recover"):
            self.assertFalse(n.handle_network({"op": op, "source": LOCAL}, 0.1)["ok"], op)
        self.assertIs(n.tx.state, TxState.INHIBITED)
        self.assertIs(n.motor.state, MotorState.STOPPED)
        self.assertFalse(n.handle_network({"op": "request_ptt", "source": LOCAL}, 0.1)["ok"])
        self.assertFalse(n.tx.ptt)
        # lockout cannot be cleared from the network
        n.motor.emergency_stop(0.2)
        n.handle_network({"op": "clear_lockout"}, 0.2)
        self.assertIs(n.motor.state, MotorState.LOCKOUT)
        self.assertTrue(n.local("clear_lockout", 0.3))
        self.assertIs(n.motor.state, MotorState.STOPPED)

    def test_local_function_without_host_bounded_telemetry(self):
        n, link = make(up=False)
        for i in range(10):
            n.tick(i * 0.5)
            n.record_telemetry({"i": i}, i * 0.5)
        self.assertEqual(len(n.telemetry), 4)
        self.assertEqual(n.telemetry_dropped, 6)
        self.assertEqual([s["i"] for _, s in n.telemetry], [6, 7, 8, 9])  # oldest dropped
        link.up = True
        t = 5.0
        while n.state is not NodeState.ONLINE:
            n.tick(t)
            t += 0.5
        n.tick(t)  # first ONLINE tick flushes the buffer
        tel = [m for m in n.outbox if m["type"] == "telemetry"]
        self.assertEqual(len(tel), 1)
        self.assertEqual(tel[0]["dropped"], 6)

    def test_registers_and_heartbeats_into_core_registry(self):
        n, _ = make()
        online(n)
        reg = Registry(heartbeat_ttl_s=5)
        for t in (0.5, 1.0, 1.5, 2.0, 2.5):
            n.tick(t)
            n.handle_network({"op": "host_heartbeat"}, t)
        for m in n.outbox:
            if m["type"] == "register":
                reg.register(m["manifest"], 0)
            elif m["type"] == "heartbeat":
                for mid in m["module_ids"]:
                    reg.heartbeat(mid, m["health"]["uptime_s"])
        self.assertIs(reg.health("BORG-NODE-01", 2.0), Health.OK)
        row = next(r for r in reg.capabilities(2.0) if r["capability"] == "ptt")
        self.assertEqual((row["guard"], row["available"]), ("ok", True))
        hb = [m for m in n.outbox if m["type"] == "heartbeat"][-1]["health"]
        self.assertEqual(hb["module_id"], "BORG-NODE-01")
        self.assertEqual(hb["state"], "online")


def ota_node(running=1, trial=10.0):
    ota = OtaManager(test_only_verify, running, trial_period_s=trial)
    n, link = make(ota=ota)
    return n, link, ota


def offer(n, now, version, body=b"x" * 64, sign=True, sha=None, key_id=TEST_ONLY_KEY_ID, chunks=2):
    img = build_image(version, body)
    sig = test_only_sign(img) if sign else b"\0" * 32
    r = n.handle_network({"op": "ota_begin", "version": version, "size": len(img),
                          "sha256": sha or hashlib.sha256(img).hexdigest(), "signature": sig,
                          "key_id": key_id}, now)
    if not r["ok"]:
        return r
    step = -(-len(img) // chunks)
    for i in range(0, len(img), step):
        n.handle_network({"op": "ota_write", "chunk": img[i:i + step]}, now)
    return n.handle_network({"op": "ota_finish"}, now)


def run_online(n, t0, t1, step=0.5, heartbeat=True):
    t = t0
    while t <= t1:
        n.tick(t)
        if heartbeat and n.state is NodeState.ONLINE:
            n.handle_network({"op": "host_heartbeat"}, t)
        t = round(t + step, 3)
    return t


class OtaTests(unittest.TestCase):
    def test_success_path_confirms(self):
        n, _, ota = ota_node()
        online(n)
        self.assertTrue(offer(n, 0.1, 2)["ok"])
        self.assertIs(n.state, NodeState.RECOVERY)
        run_online(n, 0.5, 3.0)
        self.assertEqual(ota.running_version, 2)
        self.assertIs(ota.slots[ota.active].state, SlotState.CONFIRMED)
        self.assertEqual(ota.rollback_counter, 2)
        self.assertEqual(n.manifests()[0]["module"]["firmware_version"], "2")
        n.power_cycle(10.0)
        n.tick(10.1)
        self.assertEqual(ota.running_version, 2)  # confirmed slot keeps booting

    def test_bad_signature_rejected(self):
        n, _, ota = ota_node()
        online(n)
        self.assertEqual(offer(n, 0.1, 2, sign=False)["reason"], "signature")
        self.assertEqual(offer(n, 0.2, 2, key_id="unknown")["reason"], "signature")
        self.assertEqual(ota.running_version, 1)
        self.assertIs(ota.slots["B"].state, SlotState.INVALID)
        self.assertIs(n.state, NodeState.ONLINE)

    def test_bad_hash_rejected(self):
        n, _, ota = ota_node()
        online(n)
        self.assertEqual(offer(n, 0.1, 2, sha="0" * 64)["reason"], "hash")
        self.assertEqual(ota.running_version, 1)

    def test_downgrade_rejected(self):
        n, _, ota = ota_node(running=5)
        online(n)
        self.assertEqual(offer(n, 0.1, 4)["reason"], "downgrade")
        self.assertEqual(offer(n, 0.1, 5)["reason"], "downgrade")
        # A signed image whose header says 3 but is announced as 6 is caught too.
        img = build_image(3, b"y" * 32)
        n.handle_network({"op": "ota_begin", "version": 6, "size": len(img),
                          "sha256": hashlib.sha256(img).hexdigest(), "signature": test_only_sign(img),
                          "key_id": TEST_ONLY_KEY_ID}, 0.2)
        n.handle_network({"op": "ota_write", "chunk": img}, 0.2)
        self.assertEqual(n.handle_network({"op": "ota_finish"}, 0.2)["reason"], "version-mismatch")
        # anti-rollback counter: a direct begin below the floor is refused as well
        ota.rollback_counter = 7
        with self.assertRaises(OtaError):
            ota.begin(version=6, size=100, sha256="", signature=b"", key_id="", busy=False, now=0)

    def test_ota_refused_during_tx_and_motion(self):
        n, _, ota = ota_node()
        keyed(n)
        self.assertEqual(offer(n, 0.1, 2)["reason"], "busy-tx-or-motion")
        ota2 = OtaManager(test_only_verify, 1)
        m, _ = make("rotor-io", ota=ota2)
        t = moving(m)
        self.assertEqual(offer(m, t, 2)["reason"], "busy-tx-or-motion")
        self.assertEqual((ota.running_version, ota2.running_version), (1, 1))

    def test_no_ptt_while_download_in_progress(self):
        n, _, ota = ota_node()
        online(n)
        img = build_image(2, b"z" * 32)
        n.handle_network({"op": "ota_begin", "version": 2, "size": len(img),
                          "sha256": hashlib.sha256(img).hexdigest(), "signature": test_only_sign(img),
                          "key_id": TEST_ONLY_KEY_ID}, 0.1)
        n.local("authorize", 0.1)
        self.assertEqual(n.handle_network({"op": "request_ptt"}, 0.1)["reason"], "ota-in-progress")
        self.assertEqual(n.handle_network({"op": "ota_write", "chunk": img}, 0.1)["reason"],
                         "busy-tx-or-motion")
        self.assertFalse(ota.busy)

    def test_malformed_chunk_rejected_without_crash(self):
        """Review #48: a non-bytes chunk from the network is a format error, not a crash."""
        for bad in ("text", 42, None, ["x"]):
            with self.subTest(chunk=bad):
                n, _, ota = ota_node()
                online(n)
                img = build_image(2, b"z" * 32)
                n.handle_network({"op": "ota_begin", "version": 2, "size": len(img),
                                  "sha256": hashlib.sha256(img).hexdigest(),
                                  "signature": test_only_sign(img), "key_id": TEST_ONLY_KEY_ID}, 0.1)
                r = n.handle_network({"op": "ota_write", "chunk": bad}, 0.1)
                self.assertFalse(r["ok"])
                self.assertFalse(ota.busy)
                self.assertEqual(n.reset_count, 0)

    def test_interrupted_update_boots_old_slot(self):
        n, _, ota = ota_node()
        online(n)
        img = build_image(2, b"z" * 64)
        n.handle_network({"op": "ota_begin", "version": 2, "size": len(img),
                          "sha256": hashlib.sha256(img).hexdigest(), "signature": test_only_sign(img),
                          "key_id": TEST_ONLY_KEY_ID}, 0.1)
        n.handle_network({"op": "ota_write", "chunk": img[:30]}, 0.1)
        n.power_cycle(0.2)
        n.tick(0.3)
        self.assertEqual((ota.active, ota.running_version), ("A", 1))
        self.assertIs(ota.slots["B"].state, SlotState.INVALID)
        self.assertTrue(n.outputs_off)

    def test_missing_health_check_rolls_back(self):
        n, _, ota = ota_node(trial=5.0)
        online(n)
        offer(n, 0.1, 2)
        run_online(n, 0.5, 10.0, heartbeat=False)  # host never answers: no health check
        self.assertEqual(ota.running_version, 1)
        self.assertIs(ota.slots["B"].state, SlotState.INVALID)
        self.assertEqual(ota.rollback_counter, 1)

    def test_crash_during_trial_rolls_back(self):
        n, _, ota = ota_node()
        online(n)
        offer(n, 0.1, 2)
        n.tick(0.5)
        self.assertTrue(ota.in_trial)
        n.power_cycle(0.6)
        n.tick(0.7)
        self.assertEqual(ota.running_version, 1)


def cfg_msg(counter, changes, node="BORG-NODE-01"):
    b = json.dumps({"node_id": node, "counter": counter, "set": changes}).encode()
    return {"op": "config", "payload": b, "mac": test_only_sign(b)}


class ConfigTests(unittest.TestCase):
    def test_replay_rejected(self):
        n, _ = make()
        online(n)
        m = cfg_msg(1, {"tx.tx_timeout_s": 60})
        self.assertTrue(n.handle_network(m, 0.1)["ok"])
        self.assertEqual(n.handle_network(m, 0.2)["reason"], "replay")
        self.assertEqual(n.handle_network(cfg_msg(1, {"tx.tx_timeout_s": 50}), 0.2)["reason"], "replay")
        self.assertEqual(n.tx.config.tx_timeout_s, 60)

    def test_bad_mac_wrong_node_unknown_key(self):
        n, _ = make()
        online(n)
        m = cfg_msg(1, {"tx.tx_timeout_s": 60})
        m["mac"] = b"\0" * 32
        self.assertEqual(n.handle_network(m, 0.1)["reason"], "mac")
        self.assertEqual(n.handle_network(cfg_msg(2, {"tx.tx_timeout_s": 60}, "BORG-NODE-02"), 0.1)["reason"],
                         "wrong-node")
        r = n.handle_network(cfg_msg(3, {"tx.tx_timeout_s": 60, "wifi.password": "x"}), 0.1)
        self.assertEqual(r["reason"], "unknown-key:wifi.password")
        self.assertEqual(n.tx.config.tx_timeout_s, 120)  # all-or-nothing

    def test_network_cannot_lengthen_timeouts_local_can(self):
        n, _ = make()
        online(n)
        self.assertEqual(n.handle_network(cfg_msg(1, {"tx.tx_timeout_s": 300}), 0.1)["reason"],
                         "unsafe-direction:tx.tx_timeout_s")
        self.assertEqual(n.handle_network(cfg_msg(2, {"motor.reverse_dead_time_s": 0.1}), 0.1)["reason"],
                         "unsafe-direction:motor.reverse_dead_time_s")
        self.assertTrue(n.handle_network(cfg_msg(3, {"motor.reverse_dead_time_s": 2.0,
                                                     "tx.link_timeout_s": 1.0}), 0.1)["ok"])
        self.assertEqual(n.handle_network({"op": "config_local", "changes": {"tx.tx_timeout_s": 300}},
                                          0.1)["reason"], "local-only")
        self.assertEqual(n.tx.config.tx_timeout_s, 120)
        self.assertTrue(n.local("config_local", 0.2, changes={"tx.tx_timeout_s": 300}))
        self.assertEqual(n.tx.config.tx_timeout_s, 300)

    def test_rejected_authenticated_message_consumes_counter(self):
        s = ConfigStore("BORG-NODE-01", {"tx.tx_timeout_s": 40.0}, test_only_mac)
        b = json.dumps({"node_id": "BORG-NODE-01", "counter": 5, "set": {"tx.tx_timeout_s": 50}}).encode()
        with self.assertRaises(ConfigError):
            s.apply_network(b, test_only_sign(b))
        s.apply_local({"tx.tx_timeout_s": 100}, LOCAL)
        with self.assertRaises(ConfigError) as cm:
            s.apply_network(b, test_only_sign(b))
        self.assertEqual(cm.exception.reason, "replay")
        with self.assertRaises(ConfigError):
            s.apply_local({"tx.tx_timeout_s": 10}, "net")


class ProfileTests(unittest.TestCase):
    def test_all_profiles_validate_and_register(self):
        reg = Registry(heartbeat_ttl_s=5)
        for i, name in enumerate(sorted(PROFILES)):
            mid = f"BORG-NODE-{i + 10}"
            gid = f"BORG-GUARD-{i + 10}" if PROFILES[name].needs_guard else None
            doc = manifest_for(name, mid, guard_ref=gid, date=DATE)
            self.assertEqual(validate(doc), [], name)
            self.assertEqual(check_manifest(name, doc), [], name)
            for c in doc["capabilities"]:
                self.assertEqual(c["status"], "simulated")
                self.assertEqual([e["kind"] for e in c["evidence"]], ["simulation"])
            reg.register(doc, 0)
            if gid:
                reg.register(guard_manifest(gid, name, date=DATE), 0)
        self.assertEqual(reg.problems(0), [])
        self.assertEqual(sum(1 for r in reg.capabilities(0) if r["safety_class"] != "none"
                             and r["role"] == "node"), 3)

    def test_profile_contract_enforced(self):
        doc = manifest_for("rotor-io", "BORG-NODE-01", guard_ref="BORG-GUARD-01", date=DATE)
        doc["capabilities"] = [c for c in doc["capabilities"] if c["id"] != "rotor.position"]
        self.assertTrue(check_manifest("rotor-io", doc))
        doc = manifest_for("telemetry", "BORG-NODE-01", date=DATE)
        doc["capabilities"].append(dict(doc["capabilities"][0], id="ptt", interface="borg.radio.ptt",
                                        safety_class="tx", default_state="rx-inhibited",
                                        guard_ref="BORG-GUARD-01"))
        self.assertEqual(validate(doc), [])
        self.assertTrue(check_manifest("telemetry", doc))  # undeclared tx capability
        with self.assertRaises(ValueError):
            manifest_for("audio-ptt", "BORG-NODE-01", date=DATE)  # no guard_ref (S2)


if __name__ == "__main__":
    unittest.main()


class OtaBoardBindingTests(unittest.TestCase):
    """N17: an image for another board, or without a board, is refused (#22)."""
    BOARD = "ESP32-CLASSIC-4M-UFL"

    def stage(self, image, board=BOARD, max_bytes=2 * 1024 * 1024):
        ota = OtaManager(test_only_verify, 1, board_profile=board, max_image_bytes=max_bytes)
        ota.begin(version=2, size=len(image), sha256=hashlib.sha256(image).hexdigest(),
                  signature=test_only_sign(image), key_id=TEST_ONLY_KEY_ID, busy=False, now=0.0)
        ota.write(image)
        return ota, ota.finish(1.0)

    def test_matching_board_is_staged(self):
        img = build_image(2, b"z" * 64, board=self.BOARD)
        self.assertEqual(image_board(img), self.BOARD)
        ota, slot = self.stage(img)
        self.assertIs(ota.slots[slot].state, SlotState.TRIAL)

    def test_wrong_or_missing_board_is_refused(self):
        for img in (build_image(2, b"z" * 64, board="HELTEC-V3"), build_image(2, b"z" * 64),
                    build_image(2, b"z" * 64, board=self.BOARD + "X")):
            with self.subTest(board=image_board(img)):
                with self.assertRaises(OtaError) as e:
                    self.stage(img)
                self.assertEqual(e.exception.reason, "wrong-board")
        ota = OtaManager(test_only_verify, 1, board_profile=self.BOARD)
        img = build_image(2, b"z" * 64, board="HELTEC-V3")
        ota.begin(version=2, size=len(img), sha256=hashlib.sha256(img).hexdigest(),
                  signature=test_only_sign(img), key_id=TEST_ONLY_KEY_ID, busy=False, now=0.0)
        ota.write(img)
        with self.assertRaises(OtaError):
            ota.finish(1.0)
        self.assertIs(ota.slots["B"].state, SlotState.INVALID)
        self.assertEqual((ota.active, ota.running_version), ("A", 1))
        self.assertIn((1.0, "reject:wrong-board"), ota.events)

    def test_unbound_manager_keeps_v1_and_reads_v2_version(self):
        ota = OtaManager(test_only_verify, 1)
        self.assertIsNone(ota.board_profile)
        img = build_image(2, b"z" * 64, board="HELTEC-V3")
        self.assertEqual(image_version(img), 2)
        ota.begin(version=2, size=len(img), sha256=hashlib.sha256(img).hexdigest(),
                  signature=test_only_sign(img), key_id=TEST_ONLY_KEY_ID, busy=False, now=0.0)
        ota.write(img)
        self.assertEqual(ota.finish(1.0), "B")

    def test_board_is_signed(self):
        img = build_image(2, b"z" * 64, board="HELTEC-V3")
        forged = img.replace(b"HELTEC-V3", b"ESP32-CLA", 1)   # same length, other board
        ota = OtaManager(test_only_verify, 1, board_profile="ESP32-CLA")
        ota.begin(version=2, size=len(forged), sha256=hashlib.sha256(forged).hexdigest(),
                  signature=test_only_sign(img), key_id=TEST_ONLY_KEY_ID, busy=False, now=0.0)
        ota.write(forged)
        with self.assertRaises(OtaError) as e:
            ota.finish(1.0)
        self.assertEqual(e.exception.reason, "signature")

    def test_malformed_headers(self):
        good = build_image(2, b"z" * 8, board="AB")
        n = len(b"BORGFW2\0") + 4
        for bad in (good[:n], good[:n] + bytes([0]) + b"z" * 8, good[:n] + bytes([200]) + b"AB",
                    good[:n] + bytes([2]) + b"\xff\xfe" + b"z", b"BORGFW1\0" + good[8:]):
            with self.subTest(bad=bad[:20]):
                self.assertIsNone(image_board(bad))
        for board in ("", "x" * 65, "ä"):
            with self.subTest(board=board[:5]):
                with self.assertRaises((ValueError, UnicodeEncodeError)):
                    build_image(2, b"z", board=board)
                with self.assertRaises(ValueError):
                    OtaManager(test_only_verify, 1, board_profile=board)
        for bad in (True, 0, "2M", 12):
            with self.subTest(max_image_bytes=bad):
                with self.assertRaises(ValueError):
                    OtaManager(test_only_verify, 1, max_image_bytes=bad)

    def test_slot_limit_from_partition_table(self):
        from borg import partitions
        root = pathlib.Path(__file__).resolve().parents[1]
        table = (root / "hardware" / "boards" / "examples" / "esp32-classic-4m-ota.partitions.csv").read_text()
        limit = slot_limit(partitions.summary(table)["app_slots"])
        self.assertEqual(limit, 0x1E0000)
        ota = OtaManager(test_only_verify, 1, board_profile=self.BOARD, max_image_bytes=limit)
        with self.assertRaises(OtaError) as e:
            ota.begin(version=2, size=limit + 1, sha256="0" * 64, signature=b"", key_id="k",
                      busy=False, now=0.0)
        self.assertEqual(e.exception.reason, "size")
        self.assertGreater(OtaManager(test_only_verify, 1).max_image_bytes, limit)  # default is too big
        self.assertEqual(slot_limit({"factory": 0x100000, "ota_0": 0x200000}), 0x100000)
        for bad in ({}, {"a": 0}, {"a": True}, [], None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    slot_limit(bad)
