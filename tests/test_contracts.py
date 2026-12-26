# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import copy
import importlib.util
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("validate_manifest", ROOT / "tools" / "validate_manifest.py")
vm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vm)

BASE = {
    "contract": "borg.capability-manifest",
    "schema_version": 1,
    "module": {"id": "BORG-TEST-01", "role": "node"},
    "capabilities": [{
        "id": "ptt", "interface": "borg.radio.ptt", "interface_version": "0.1",
        "safety_class": "tx", "default_state": "rx-inhibited",
        "guard_ref": "BORG-GUARD-01", "status": "planned",
    }],
}
# Fabricated fixture values for tests only, not measurements.
BENCH = {
    "kind": "bench", "date": "2026-12-26", "ref": "issue #23",
    "hardware_revision": "rev A", "test_setup": "dummy load, scope",
    "measurements": ["FIXTURE: not a real measurement"], "log_ref": "evidence/log.txt",
}


def manifest(**cap_overrides):
    doc = copy.deepcopy(BASE)
    doc["capabilities"][0].update(cap_overrides)
    return doc


def codes(doc):
    return " | ".join(vm.validate(doc))


class ExamplesTests(unittest.TestCase):
    def test_examples_are_valid(self):
        files = sorted((ROOT / "contracts" / "examples").glob("*.json"))
        self.assertTrue(files)
        for f in files:
            with self.subTest(f.name):
                self.assertEqual(vm.validate(json.loads(f.read_text())), [])

    def test_example_modules_are_registered(self):
        reg = {d["id"] for d in json.loads((ROOT / "hardware" / "registry.json").read_text())["devices"]}
        for f in sorted((ROOT / "contracts" / "examples").glob("*.json")):
            mid = json.loads(f.read_text())["module"]["id"]
            if mid.startswith("BORG-GUARD-"):
                continue  # logical guard module, not a hardware item
            with self.subTest(f.name):
                self.assertIn(mid, reg)

    def test_schema_file_is_json_and_matches_enums(self):
        schema = json.loads((ROOT / "contracts" / "capability-manifest.v1.schema.json").read_text())
        cap = schema["$defs"]["capability"]["properties"]
        self.assertEqual(set(cap["status"]["enum"]), vm.STATUSES)
        self.assertEqual(set(cap["safety_class"]["enum"]), vm.SAFETY_CLASSES)
        self.assertEqual(set(cap["default_state"]["enum"]), vm.DEFAULT_STATES)
        self.assertEqual(set(schema["properties"]["module"]["properties"]["role"]["enum"]), vm.ROLES)
        self.assertEqual(set(schema["$defs"]["evidence"]["properties"]["kind"]["enum"]), vm.EVIDENCE_KINDS)


class SafetyRuleTests(unittest.TestCase):
    def test_base_valid(self):
        self.assertEqual(vm.validate(manifest()), [])

    def test_tx_must_default_to_rx_inhibited(self):
        self.assertIn("(S1)", codes(manifest(default_state="idle")))

    def test_actuator_must_default_to_stopped(self):
        rotor = {"interface": "borg.rotor.drive", "safety_class": "actuator"}
        self.assertIn("(S1)", codes(manifest(default_state="rx-inhibited", **rotor)))
        self.assertEqual(vm.validate(manifest(default_state="stopped", **rotor)), [])

    def test_interface_safety_floor(self):
        out = codes(manifest(safety_class="none", default_state="idle"))  # borg.radio.ptt
        self.assertIn("(S3)", out)
        self.assertIn("(S3)", codes(manifest(interface="borg.rotor.drive", safety_class="tx")))
        self.assertIn("(S3)", codes(manifest(interface="borg.relay", safety_class="none",
                                             default_state="idle")))
        self.assertEqual(vm.validate(manifest(interface="borg.rotor.drive", safety_class="actuator",
                                              default_state="stopped")), [])
        # prefix match is on namespace boundaries only
        self.assertIsNone(vm.required_safety_class("borg.rotorinfo"))
        self.assertIsNone(vm.required_safety_class(["borg.radio.ptt"]))
        self.assertEqual(vm.validate(manifest(interface="borg.audio.stream", safety_class="none",
                                              default_state="idle")), [])

    def test_s3_deny_by_default(self):
        f = vm.required_safety_class
        for name in ("borg.radio.ptt", "borg.radio.ptt.v2", "borg.radio.ptt2", "borg.radio.cat",
                     "borg.radio.key", "borg.radio", "borg.amp.bias", "borg.guard.tx",
                     "borg.ptt", "borg.tx.keyer"):
            with self.subTest(name=name):
                self.assertEqual(f(name), "tx")
        for name in ("borg.rotor.drive", "borg.rotor.brake", "borg.relay.k1", "borg.actuator",
                     "borg.motor.step"):
            with self.subTest(name=name):
                self.assertEqual(f(name), "actuator")
        for name in ("borg.radio.status", "borg.radio.rx", "borg.audio.stream", "borg.radiox",
                     "borg.core.registry"):
            with self.subTest(name=name):
                self.assertIsNone(f(name))
        self.assertIn("(S3)", codes(manifest(interface="borg.radio.cat", safety_class="none",
                                             default_state="idle")))

    def test_s3_no_regression_against_previous_rules(self):
        """Nothing that was bound before may become free (review of #29)."""
        f = vm.required_safety_class
        for name, cls in (("borg.rotor.position", "actuator"), ("borg.rotor.position.set", "actuator"),
                          ("borg.rotor.status", "actuator"), ("borg.radio.rx.ptt", "tx"),
                          ("borg.radio.rx.cat", "tx"), ("borg.radio.status.set", "tx"),
                          ("borg.radio.tx", "tx"), ("borg.relay", "actuator")):
            with self.subTest(name=name):
                self.assertEqual(f(name), cls)

    def test_tx_requires_guard_ref(self):
        doc = manifest()
        del doc["capabilities"][0]["guard_ref"]
        self.assertIn("(S2)", codes(doc))


class EvidenceGateTests(unittest.TestCase):
    def test_physical_acceptance_rejected_without_evidence(self):
        self.assertIn("(E1)", codes(manifest(status="physically-accepted")))

    def test_simulation_never_counts_as_physical_acceptance(self):
        sim = {"kind": "simulation", "date": "2026-12-26", "ref": "tests/test_guard.py",
               "hardware_revision": "rev A", "test_setup": "sim", "measurements": ["x"], "log_ref": "ci"}
        self.assertIn("(E1)", codes(manifest(status="physically-accepted", evidence=[sim])))

    def test_incomplete_bench_evidence_rejected(self):
        for missing in vm.BENCH_REQUIRED:
            ev = dict(BENCH)
            del ev[missing]
            with self.subTest(missing=missing):
                self.assertIn("(E1)", codes(manifest(status="physically-accepted", evidence=[ev])))
        ev = dict(BENCH, measurements=[])
        self.assertIn("(E1)", codes(manifest(status="physically-accepted", evidence=[ev])))

    def test_complete_bench_evidence_accepted(self):
        self.assertEqual(vm.validate(manifest(status="physically-accepted", evidence=[BENCH])), [])

    def test_simulated_requires_sim_or_ci_evidence(self):
        self.assertIn("(E2)", codes(manifest(status="simulated")))
        ev = {"kind": "ci", "date": "2026-12-26", "ref": "Bootstrap CI"}
        self.assertEqual(vm.validate(manifest(status="simulated", evidence=[ev])), [])

    def test_blocked_requires_owner_and_next_step(self):
        self.assertIn("(W1)", codes(manifest(status="blocked")))
        self.assertIn("(W1)", codes(manifest(status="blocked", blocker={"missing": "x", "owner": "", "next_step": "y"})))


class StructureTests(unittest.TestCase):
    def test_unknown_fields_rejected(self):
        self.assertIn("unknown field", codes(manifest(tx_power_w=5)))

    def test_duplicate_capability_ids_rejected(self):
        doc = manifest()
        doc["capabilities"].append(copy.deepcopy(doc["capabilities"][0]))
        self.assertIn("duplicate", codes(doc))

    def test_wrong_contract_and_version_rejected(self):
        doc = manifest()
        doc["contract"] = "other"
        doc["schema_version"] = 2
        out = codes(doc)
        self.assertIn("contract", out)
        self.assertIn("schema_version", out)

    def test_bool_is_not_schema_version(self):
        doc = manifest()
        doc["schema_version"] = True
        self.assertIn("schema_version", codes(doc))

    def test_non_object_inputs(self):
        self.assertTrue(vm.validate([]))
        doc = manifest()
        doc["capabilities"] = ["x"]
        self.assertIn("must be an object", codes(doc))

    def test_trailing_newline_rejected(self):
        doc = manifest()
        doc["module"]["id"] = "BORG-TEST-01\n"
        self.assertIn("module.id", codes(doc))
        self.assertIn("interface_version", codes(manifest(interface_version="0.1\n")))

    def test_unhashable_values_reported_not_raised(self):
        for field in ("safety_class", "default_state", "status"):
            for bad in ([], {}, ["tx"]):
                with self.subTest(field=field, bad=bad):
                    self.assertIn(field, codes(manifest(**{field: bad})))
        doc = manifest()
        doc["module"]["role"] = ["node"]
        self.assertIn("module.role", codes(doc))
        ev = dict(BENCH, kind={"x": 1})
        self.assertIn("kind", codes(manifest(evidence=[ev])))
        self.assertIn("schema_version", codes(dict(manifest(), schema_version=[1])))

    def test_notes_must_be_string(self):
        self.assertIn("notes", codes(manifest(notes=5)))

    def test_impossible_date_rejected(self):
        self.assertIn("date", codes(manifest(evidence=[dict(BENCH, date="2026-99-99")])))
        self.assertIn("date", codes(manifest(evidence=[dict(BENCH, date="2026-02-30")])))

    def test_blocker_only_with_blocked_status(self):
        self.assertIn("(W1)", codes(manifest(blocker={"missing": "x", "owner": "y", "next_step": "z"})))
        self.assertIn("(W1)", codes(manifest(blocker=None)))  # schema parity: null not allowed

    def test_cli_rejects_non_utf8(self):
        import tempfile, os
        with tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False) as fh:
            fh.write(b"\xff\xfe{")
        try:
            self.assertEqual(vm.main([fh.name]), 1)
        finally:
            os.unlink(fh.name)

    def test_cli_exit_codes(self):
        ex = str(ROOT / "contracts" / "examples" / "borg-guard-sim.json")
        self.assertEqual(vm.main([ex]), 0)
        self.assertEqual(vm.main([]), 2)
        self.assertEqual(vm.main([str(ROOT / "missing.json")]), 1)


if __name__ == "__main__":
    unittest.main()
