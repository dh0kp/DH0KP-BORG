# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""MQTT payload envelope (ADR-0022 point 5, migration step 2, #276): fixed vectors,
counter layout, retained-claim rule, replay and fail-closed counter store.
Stage A: no broker, no firmware, no network."""
import hashlib
import hmac
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.core import auth  # noqa: E402
from borg.node import mqtt_envelope as me  # noqa: E402

VECTORS = json.loads((ROOT / "tests" / "fixtures" / "mqtt_envelope" / "vectors.v1.json")
                     .read_text(encoding="utf-8"))
KEY = bytes.fromhex(VECTORS["key_hex"])
OTHER = bytes(range(32, 64))
NODE = "borg-01"
HEALTH = "borg/v1/node/borg-01/health"
DISC = "borg/v1/node/borg-01/discovery"


def payload(boot=1, seq=1, topic=HEALTH, retain=False, body=None, key=KEY, node=NODE):
    return me.encode(me.envelope(node, key, boot, seq, topic, retain, body or {"heap": 1}))


def verifier(counters=None):
    return me.Verifier({NODE: KEY}, counters)


class Vectors(unittest.TestCase):
    def test_vectors_are_reproduced(self):
        self.assertEqual(VECTORS["domain"].encode(), me.DOMAIN)
        for v in VECTORS["vectors"]:
            with self.subTest(v["name"]):
                env = me.envelope(NODE, KEY, v["boot_count"], v["seq"], v["topic"], v["retain"], v["body"])
                self.assertEqual(env["counter"], v["counter"])
                self.assertEqual(env["mac"], v["mac"])
                self.assertEqual(me.encode(env).decode("ascii"), v["payload"])

    def test_mac_independent_of_module(self):
        # Recompute from the written rule, not through compute_mac.
        for v in VECTORS["vectors"]:
            fields = {"node_id": NODE, "counter": v["counter"], "topic": v["topic"],
                      "retain": v["retain"], "body": v["body"]}
            data = b"borg.node.mqtt-envelope/1\n" + json.dumps(
                fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
            self.assertEqual(hmac.new(KEY, data, hashlib.sha256).hexdigest(), v["mac"])

    def test_vectors_verify(self):
        for v in VECTORS["vectors"]:
            msg = verifier().verify(v["payload"].encode(), v["topic"], v["retain"])
            self.assertEqual((msg.boot_count, msg.seq), (v["boot_count"], v["seq"]))
            self.assertEqual(msg.claim, v["retain"])


class Counter(unittest.TestCase):
    def test_layout(self):
        self.assertEqual(me.make_counter(1, 1), 2 ** 32 + 1)
        self.assertEqual(me.make_counter(me.MAX_BOOT, me.MAX_SEQ), auth.MAX_COUNTER)
        self.assertEqual(me.split_counter(me.make_counter(5, 9)), (5, 9))
        self.assertLess(me.make_counter(1, me.MAX_SEQ), me.make_counter(2, 1))

    def test_out_of_range(self):
        for boot, seq in ((0, 1), (1, 0), (me.MAX_BOOT + 1, 1), (1, me.MAX_SEQ + 1), (True, 1), (1, 1.0)):
            with self.subTest((boot, seq)), self.assertRaises(ValueError):
                me.make_counter(boot, seq)
        for c in (0, 5, 2 ** 32, -1, auth.MAX_COUNTER + 1):
            with self.subTest(c), self.assertRaises(ValueError):
                me.split_counter(c)


class Build(unittest.TestCase):
    def test_refuses_bad_fields(self):
        bad = [
            dict(node="BORG-01"), dict(topic="borg/v1/node/other/health"), dict(topic="borg/v1/node/borg-01/+"),
            dict(topic="borg/v1/node/borg-01/jo62"), dict(retain=1), dict(body=[1]), dict(key=b"short"),
        ]
        for b in bad:
            args = dict(node=NODE, key=KEY, topic=HEALTH, retain=False, body={"a": 1}) | b
            with self.subTest(b), self.assertRaises(ValueError):
                me.envelope(args["node"], args["key"], 1, 1, args["topic"], args["retain"], args["body"])

    def test_payload_limit(self):
        with self.assertRaises(ValueError):
            payload(body={"x": "a" * me.MAX_PAYLOAD})

    def test_repr_hides_key(self):
        self.assertNotIn(KEY.hex(), repr(verifier()))
        self.assertNotIn(repr(KEY), repr(verifier()))


class Verify(unittest.TestCase):
    def reason(self, v, raw, topic=HEALTH, retained=False):
        with self.assertRaises(me.EnvelopeError) as cm:
            v.verify(raw, topic, retained)
        return cm.exception.reason

    def test_live_is_fresh_and_consumed(self):
        v = verifier()
        msg = v.verify(payload(seq=1), HEALTH, False)
        self.assertTrue(msg.fresh)
        self.assertEqual(v.counters.get(NODE), msg.counter)
        self.assertEqual(self.reason(v, payload(seq=1)), "replay")
        v.verify(payload(seq=2), HEALTH, False)
        self.assertEqual(self.reason(v, payload(seq=2)), "replay")

    def test_reboot_raises_counter(self):
        v = verifier()
        v.verify(payload(boot=1, seq=900), HEALTH, False)
        self.assertTrue(v.verify(payload(boot=2, seq=1), HEALTH, False).fresh)
        self.assertEqual(self.reason(v, payload(boot=1, seq=901)), "replay")

    def test_retained_is_claim_not_liveness(self):
        v = verifier()
        v.verify(payload(boot=3, seq=10), HEALTH, False)
        old = payload(boot=1, seq=1, topic=DISC, retain=True)
        for retained in (True, False):       # MQTT 3.1.1 clears the flag for live subscribers
            msg = v.verify(old, DISC, retained)
            self.assertTrue(msg.claim)
            self.assertFalse(msg.fresh)
        self.assertEqual(v.counters.get(NODE), me.make_counter(3, 10))   # not consumed, not lowered
        v.verify(old, DISC, True)                                        # a claim may come again

    def test_live_payload_delivered_as_retained_is_refused(self):
        self.assertEqual(self.reason(verifier(), payload(), HEALTH, True), "retain")
        self.assertEqual(self.reason(verifier(), payload(), HEALTH, 1), "retain")

    def test_topic_is_bound(self):
        self.assertEqual(self.reason(verifier(), payload(), "borg/v1/node/borg-01/other"), "topic")

    def test_mac_and_node(self):
        self.assertEqual(self.reason(verifier(), payload(key=OTHER)), "mac")
        self.assertEqual(self.reason(verifier(), payload(node="borg-02", topic="borg/v1/node/borg-02/health"),
                                     "borg/v1/node/borg-02/health"), "unknown-node")
        env = json.loads(payload())
        for field, value in (("retain", True), ("topic", DISC), ("counter", env["counter"] + 1),
                             ("body", {"heap": 2})):
            with self.subTest(field):
                forged = dict(env, **{field: value})
                topic = forged["topic"]
                self.assertEqual(self.reason(verifier(), auth.canonical(forged), topic, False), "mac")

    def test_format(self):
        env = json.loads(payload())
        bad = [b"", b"not json", b"[]", b'{"a":1,"a":2}', auth.canonical(dict(env, extra=1)),
               auth.canonical({k: v for k, v in env.items() if k != "mac"}),
               auth.canonical(dict(env, counter=5)), auth.canonical(dict(env, counter=True)),
               auth.canonical(dict(env, mac="00")), auth.canonical(dict(env, retain="no")),
               auth.canonical(dict(env, body=[])), auth.canonical(dict(env, topic="borg/v1/node/borg-01/#")),
               b'{"counter":NaN}', auth.canonical(dict(env, body={})).replace(b'"body":{}', b'"body":{"x":1e400}')]
        for raw in bad:
            with self.subTest(raw):
                self.assertEqual(self.reason(verifier(), raw), "format")
        self.assertEqual(self.reason(verifier(), b"x" * (me.MAX_PAYLOAD + 1)), "size")
        self.assertEqual(self.reason(verifier(), "text"), "size")

    def test_domain_separation_from_core_http(self):
        env = json.loads(payload())
        core_mac = auth.compute_mac(KEY, NODE, env["counter"], 0, env["body"])
        self.assertNotEqual(core_mac, env["mac"])
        self.assertNotEqual(auth.DOMAIN, me.DOMAIN)

    def test_persisted_counter_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "counters.json"
            verifier(auth.CounterStore(path)).verify(payload(seq=5), HEALTH, False)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            again = verifier(auth.CounterStore(path))
            self.assertEqual(self.reason(again, payload(seq=5)), "replay")
            self.assertTrue(again.verify(payload(seq=6), HEALTH, False).fresh)

    def test_counter_store_failure_fails_closed(self):
        class Broken(auth.CounterStore):
            def put(self, node_id, counter):
                raise OSError("disk full")
        v = verifier(Broken())
        self.assertEqual(self.reason(v, payload()), "counter-store")
        self.assertEqual(v.counters.get(NODE), 0)

    def test_bad_keys_refused(self):
        for keys in ({NODE: b"short"}, {"BAD ID": KEY}, {NODE: "text-key-of-enough-length"}):
            with self.subTest(keys), self.assertRaises(ValueError):
                me.Verifier(keys)


if __name__ == "__main__":
    unittest.main()
