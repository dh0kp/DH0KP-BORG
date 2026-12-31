# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Machine-readable training scenarios `borg.academy.scenario` v1 and an offline runner (#52).

Document:

  {"contract": "borg.academy.scenario", "version": 1,
   "scenario": {"id", "title", "synthetic": true, "emission": "voice"|"cw",
                "own_call", "partner_call", "trainee": bool,
                "sim_rig": {"freq_hz", "mode", "ptt"},
                "entities"?: [{"name", "prefixes", "continent", "cq", "itu"}]},
   "steps": [{"id", "kind", "points"?, "text"?, "target"?, "expect"?, "hint"?}]}

Step kinds. `partner` is a scripted line of the partner station (`text`), the
others expect one trainee action each, in order:

  tune  expect {"freq_hz", "tolerance_hz"}      action {"action": "tune", "freq_hz"}
  mode  expect {"mode"}                         action {"action": "mode", "mode"}
  ptt   "target": "sim", expect {"state"}       action {"action": "ptt", "target": "sim", "state"}
  say   expect {"contains"?: [token, ...]}      action {"action": "say", "text"}
  log   expect {"call", "mode", "rst_sent",     action {"action": "log", "call", "mode",
               "rst_rcvd", "dxcc"}                      "rst_sent", "rst_rcvd", "entity"?}

`run()` replays the steps against a simulated rig (`SimRig`, three fields in
memory) and a simulated logbook (a list of dicts in memory). It never imports
or opens a rig adapter, the logbook store, an audio device or the network. A
`ptt` step only flips `SimRig.ptt`; nothing is keyed (A1).

Scoring: each trainee step earns its `points` (1..10, default 1) when the
action matches. The `say` turns are also graded by `qso_sim.grade()` with
the identifier from BORG IDENTITY (`suffix_for`). If any identification check
fails there, the score is 0, as in `qso_sim`. A simulated PTT still on at the
end is a fault. `passed` is true only if every step and every QSO check holds.

DXCC check: a `log` step with `dxcc: true` expects the trainee to name the
entity that the scenario's own synthetic prefix table (`entities`, parsed with
`borg.logbook.cty.CtyTable`) gives for the call. The entities are invented,
prefixes are Q series only; like CTY.DAT the result is a hint, not a location.

Refusal (fail safe): before anything is validated or run, the scenario and
every trainee action are searched for anything that names TX/PTT on real
hardware: a TX kind (`tx`, `transmit`, `key`, ...), a `ptt` step or action
whose target is not `sim`, any `target` other than `sim`, a hardware key
(`device`, `port`, `serial`, `rig`, `hamlib`, ...) or a value that looks like
a device path or rig daemon (`/dev/...`, `COM3`, `rigctld`, `hamlib`).
`ScenarioRefused` is raised and nothing runs.

Callsigns are synthetic only (Q series, `N0CALL`), checked by `qso_sim`.
Every result carries `simulated: True`, `real_operation: False`,
`transmitted: False`; it is no logbook entry and no TX permission (A3).
"""
from __future__ import annotations

import datetime as _dt
import json
import pathlib
import re
from dataclasses import dataclass, asdict

from borg.academy import qso_sim
from borg.logbook.cty import CtyError, CtyTable

CONTRACT = "borg.academy.scenario"
VERSION = 1
SCENARIO_DIR = pathlib.Path(__file__).resolve().parents[3] / "contracts" / "academy-scenarios"
MAX_FILE = 256 * 1024
MAX_STEPS = 100
MODES = ("FM", "AM", "USB", "LSB", "CW")
CONTINENTS = ("AF", "AN", "AS", "EU", "NA", "OC", "SA")
TRAINEE_KINDS = ("tune", "mode", "ptt", "say", "log")
KINDS = ("partner",) + TRAINEE_KINDS
TX_KINDS = frozenset({"tx", "transmit", "transmission", "key", "keydown", "key_down",
                      "ptt_on", "send_rf"})
HARDWARE_KEYS = frozenset({"device", "port", "serial", "tty", "rig", "rig_path", "host",
                           "address", "hamlib", "rigctl", "rigctld", "cat", "gpio",
                           "audio_device", "hardware", "real"})
_HARDWARE_VALUE = re.compile(r"(^|[\s:=])/dev/|^COM[0-9]+$|\brigctld?\b|\bhamlib\b", re.I)
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_STEP_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_PREFIX = re.compile(r"Q[0-9A-Z]{0,4}|=N0CALL")
_ENTITY_NAME = re.compile(r"[A-Za-z][A-Za-z -]{0,39}")
_RST = {"voice": re.compile(r"[1-5][1-9]"), "cw": re.compile(r"[1-5][1-9N][1-9N]")}
STEP_KEYS = {"partner": {"id", "kind", "text", "hint"},
             "tune": {"id", "kind", "points", "expect", "hint"},
             "mode": {"id", "kind", "points", "expect", "hint"},
             "ptt": {"id", "kind", "points", "target", "expect", "hint"},
             "say": {"id", "kind", "points", "expect", "hint"},
             "log": {"id", "kind", "points", "expect", "hint"}}
EXPECT_KEYS = {"tune": ({"freq_hz", "tolerance_hz"}, set()), "mode": ({"mode"}, set()),
               "ptt": ({"state"}, set()), "say": (set(), {"contains"}),
               "log": ({"call", "mode", "rst_sent", "rst_rcvd", "dxcc"}, set())}
ACTION_KEYS = {"tune": ({"freq_hz"}, set()), "mode": ({"mode"}, set()),
               "ptt": ({"target", "state"}, set()), "say": ({"text"}, set()),
               "log": ({"call", "mode", "rst_sent", "rst_rcvd"}, {"entity"})}
NOTE = ("simulated training scenario: nothing was transmitted, no rig was controlled, not a "
        "real contact, not a logbook entry and no TX permission")


class ScenarioError(ValueError):
    """Invalid scenario document or trainee action."""


class ScenarioRefused(ScenarioError):
    """The scenario or an action names TX/PTT on real hardware; nothing runs."""


def _walk(v, path="$"):
    if isinstance(v, dict):
        for k, x in v.items():
            yield path, k, None
            yield from _walk(x, f"{path}.{k}")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from _walk(x, f"{path}[{i}]")
    else:
        yield path, None, v


def refusals(doc) -> list[str]:
    """Reasons why `doc` (scenario or action) names TX/PTT on real hardware; empty if none."""
    out = []
    for path, key, val in _walk(doc):
        if key is not None and isinstance(key, str) and key.lower() in HARDWARE_KEYS:
            out.append(f"{path}: hardware field {key!r}")
        if isinstance(val, str) and _HARDWARE_VALUE.search(val):
            out.append(f"{path}: value names real hardware")
    nodes = [doc] if isinstance(doc, dict) else []
    nodes += [s for s in (doc.get("steps") or []) if isinstance(s, dict)] \
        if isinstance(doc, dict) and isinstance(doc.get("steps"), list) else []
    for n in nodes:
        kind = n.get("kind", n.get("action"))
        if isinstance(kind, str) and kind.lower() in TX_KINDS:
            out.append(f"{kind!r}: TX is not a simulator step")
        if "target" in n and n["target"] != "sim":
            out.append(f"target {n['target']!r}: only 'sim' is allowed")
        if isinstance(kind, str) and kind.lower() == "ptt" and n.get("target") != "sim":
            out.append("ptt without target 'sim'")
    return out


def _refuse(doc) -> None:
    r = refusals(doc)
    if r:
        raise ScenarioRefused("refused, names TX/PTT on real hardware: " + "; ".join(r))


def _int(v, lo, hi) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _text(v, limit=500) -> bool:
    return isinstance(v, str) and bool(v.strip()) and len(v) <= limit


def _keys(d, required, optional, where) -> list[str]:
    if not isinstance(d, dict):
        return [f"{where}: must be an object"]
    p = [f"{where}: missing {k!r}" for k in sorted(required - set(d))]
    p += [f"{where}: unknown field {k!r}" for k in sorted(set(d) - required - optional)]
    return p


def _table(entities) -> CtyTable:
    text = "".join(f"{e['name']}: {e['cq']}: {e['itu']}: {e['continent']}: 0.00: 0.00: 0.0: "
                   f"{e['prefixes'][0].lstrip('=')}:\n    {','.join(e['prefixes'])};\n"
                   for e in entities)
    return CtyTable.parse(text)


def validate(doc) -> list[str]:
    """Problems of a scenario document (empty if valid). Does not check refusals."""
    p = _keys(doc, {"contract", "version", "scenario", "steps"}, set(), "$")
    if p:
        return p
    if doc["contract"] != CONTRACT or doc["version"] != VERSION:
        return [f"$: contract must be {CONTRACT!r} version {VERSION}"]
    meta = doc["scenario"]
    p = _keys(meta, {"id", "title", "synthetic", "emission", "own_call", "partner_call",
                     "trainee", "sim_rig"}, {"entities"}, "scenario")
    if p:
        return p
    if meta["synthetic"] is not True:
        p.append("scenario.synthetic must be true")
    rig = meta["sim_rig"]
    p += _keys(rig, {"freq_hz", "mode", "ptt"}, set(), "scenario.sim_rig")
    if not p:
        if not _int(rig["freq_hz"], 1, 10**10):
            p.append("scenario.sim_rig.freq_hz must be a positive integer")
        if rig["mode"] not in MODES:
            p.append(f"scenario.sim_rig.mode must be one of {MODES}")
        if not isinstance(rig["ptt"], bool):
            p.append("scenario.sim_rig.ptt must be true or false")
    table = None
    if "entities" in meta:
        ents = meta["entities"]
        if not isinstance(ents, list) or not 1 <= len(ents) <= 20:
            p.append("scenario.entities must be a list of 1..20 entities")
        else:
            for i, e in enumerate(ents):
                w = f"scenario.entities[{i}]"
                q = _keys(e, {"name", "prefixes", "continent", "cq", "itu"}, set(), w)
                if not q:
                    if not isinstance(e["name"], str) or not _ENTITY_NAME.fullmatch(e["name"]):
                        q.append(f"{w}.name must be letters, spaces and '-'")
                    if not isinstance(e["prefixes"], list) or not 1 <= len(e["prefixes"]) <= 20 \
                            or not all(isinstance(x, str) and _PREFIX.fullmatch(x)
                                       for x in e["prefixes"]):
                        q.append(f"{w}.prefixes must be synthetic (Q series or =N0CALL)")
                    if e["continent"] not in CONTINENTS:
                        q.append(f"{w}.continent must be one of {CONTINENTS}")
                    if not _int(e["cq"], 1, 40) or not _int(e["itu"], 1, 90):
                        q.append(f"{w}: cq must be 1..40 and itu 1..90")
                p += q
            if not p:
                try:
                    table = _table(ents)
                except CtyError as e:
                    p.append(f"scenario.entities: {e}")
    try:
        _qso_scenario(meta, [])          # id, title, emission, synthetic callsigns, trainee
    except qso_sim.SimulationError as e:
        p.append(f"scenario: {e}")
    steps = doc["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        return p + [f"steps must be a list of 1..{MAX_STEPS} steps"]
    seen = set()
    for i, s in enumerate(steps):
        w = f"steps[{i}]"
        if not isinstance(s, dict) or s.get("kind") not in KINDS:
            p.append(f"{w}: kind must be one of {KINDS}")
            continue
        kind = s["kind"]
        req = {"id", "kind"} | ({"text"} if kind == "partner" else {"expect"}) \
            | ({"target"} if kind == "ptt" else set())
        q = _keys(s, req, STEP_KEYS[kind] - req, w)
        if q:
            p += q
            continue
        if not isinstance(s["id"], str) or not _STEP_ID.fullmatch(s["id"]) or s["id"] in seen:
            p.append(f"{w}.id must be a unique lower-case id")
        seen.add(s["id"])
        if "hint" in s and not _text(s["hint"]):
            p.append(f"{w}.hint must be non-empty text")
        if kind == "partner":
            if not _text(s["text"], qso_sim.MAX_TURN_LEN):
                p.append(f"{w}.text must be non-empty text")
            continue
        if "points" in s and not _int(s["points"], 1, 10):
            p.append(f"{w}.points must be 1..10")
        ex = s["expect"]
        q = _keys(ex, *EXPECT_KEYS[kind], f"{w}.expect")
        if q:
            p += q
            continue
        if kind == "tune" and not (_int(ex["freq_hz"], 1, 10**10)
                                   and _int(ex["tolerance_hz"], 0, 10**6)):
            p.append(f"{w}.expect: freq_hz must be positive, tolerance_hz 0..1000000")
        elif kind == "mode" and ex["mode"] not in MODES:
            p.append(f"{w}.expect.mode must be one of {MODES}")
        elif kind == "ptt" and not isinstance(ex["state"], bool):
            p.append(f"{w}.expect.state must be true or false")
        elif kind == "say" and "contains" in ex and not (
                isinstance(ex["contains"], list) and 1 <= len(ex["contains"]) <= 10
                and all(_text(t, 40) and len(t.split()) == 1 for t in ex["contains"])):
            p.append(f"{w}.expect.contains must be 1..10 single tokens")
        elif kind == "log":
            if ex["call"] != meta["partner_call"]:
                p.append(f"{w}.expect.call must be the partner_call")
            if ex["mode"] not in MODES:
                p.append(f"{w}.expect.mode must be one of {MODES}")
            rst = _RST.get(meta["emission"])
            if rst is None or not all(isinstance(ex[k], str) and rst.fullmatch(ex[k])
                                      for k in ("rst_sent", "rst_rcvd")):
                p.append(f"{w}.expect: rst_sent/rst_rcvd must be a report for the emission")
            if not isinstance(ex["dxcc"], bool):
                p.append(f"{w}.expect.dxcc must be true or false")
            elif ex["dxcc"] and (table is None or table.lookup(ex["call"]) is None):
                p.append(f"{w}.expect.dxcc needs scenario.entities that resolve the call")
    if not any(isinstance(s, dict) and s.get("kind") in TRAINEE_KINDS for s in steps):
        p.append("steps: at least one trainee step required")
    return p


def _qso_scenario(meta, steps) -> qso_sim.Scenario:
    return qso_sim.Scenario(meta["id"], meta["title"], meta["emission"], meta["own_call"],
                            meta["partner_call"], meta["trainee"],
                            tuple(s["text"] for s in steps if s.get("kind") == "partner"))


@dataclass(frozen=True)
class TrainingScenario:
    doc: dict
    table: CtyTable | None

    @property
    def id(self) -> str:
        return self.doc["scenario"]["id"]

    @property
    def qso(self) -> qso_sim.Scenario:
        return _qso_scenario(self.doc["scenario"], self.doc["steps"])


def check(doc) -> TrainingScenario:
    """Refusal check first, then validation; returns a runnable scenario."""
    _refuse(doc)
    problems = validate(doc)
    if problems:
        raise ScenarioError("; ".join(problems))
    ents = doc["scenario"].get("entities")
    return TrainingScenario(doc, _table(ents) if ents else None)


def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ScenarioError(f"duplicate key {k!r}")
        d[k] = v
    return d


def _no_constant(c):
    raise ScenarioError(f"{c} is not allowed")


def read_limited(path, what="scenario") -> bytes:
    """The bytes of `path`, at most MAX_FILE; ScenarioError when unreadable or larger."""
    p = pathlib.Path(path)
    try:
        with p.open("rb") as f:
            data = f.read(MAX_FILE + 1)
    except OSError as e:
        raise ScenarioError(f"cannot read {what}: {e}") from None
    if len(data) > MAX_FILE:
        raise ScenarioError(f"{what} larger than {MAX_FILE} bytes")
    return data


def parse_strict(data: bytes, what="scenario"):
    """Strict JSON: UTF-8, no duplicate keys, no NaN/Infinity."""
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_no_dupes,
                          parse_constant=_no_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ScenarioError(f"cannot parse {what}: {e}") from None


def loads(data: bytes) -> TrainingScenario:
    """A scenario from the bytes of its file: parse_strict(), then check()."""
    if len(data) > MAX_FILE:
        raise ScenarioError(f"scenario larger than {MAX_FILE} bytes")
    return check(parse_strict(data))


def load(path) -> TrainingScenario:
    """Strict JSON (no duplicate keys, no NaN/Infinity, at most MAX_FILE bytes), then check()."""
    return loads(read_limited(path))


def load_all(directory=SCENARIO_DIR) -> dict:
    out = {}
    for f in sorted(pathlib.Path(directory).glob("*.v1.json")):
        s = load(f)
        if s.id in out:
            raise ScenarioError(f"duplicate scenario id {s.id!r}")
        out[s.id] = s
    return out


@dataclass
class SimRig:
    """The simulated rig: three fields in memory, nothing else."""
    freq_hz: int
    mode: str
    ptt: bool


def _action(a, kind) -> str | None:
    """Structural check of one trainee action; returns a fault or None."""
    _refuse(a)
    if not isinstance(a, dict) or a.get("action") not in TRAINEE_KINDS:
        raise ScenarioError(f"action must be an object with action one of {TRAINEE_KINDS}")
    req, opt = ACTION_KEYS[a["action"]]
    p = _keys(a, req | {"action"}, opt, "action")
    if p:
        raise ScenarioError("; ".join(p))
    if a["action"] == "tune" and not _int(a["freq_hz"], 1, 10**10):
        raise ScenarioError("action.freq_hz must be a positive integer")
    if a["action"] == "ptt" and not isinstance(a["state"], bool):
        raise ScenarioError("action.state must be true or false")
    for k in ("mode", "text", "call", "rst_sent", "rst_rcvd", "entity"):
        if k in a and not _text(a[k], qso_sim.MAX_TURN_LEN):
            raise ScenarioError(f"action.{k} must be non-empty text")
    if a["action"] != kind:
        return f"expected a {kind!r} action, got {a['action']!r}"
    return None


def run(scenario: TrainingScenario, actions) -> dict:
    """Replay the scenario with the trainee's actions; see the module docstring."""
    if not isinstance(scenario, TrainingScenario):
        raise ScenarioError("scenario must come from check() or load()")
    if not isinstance(actions, (list, tuple)) or len(actions) > MAX_STEPS:
        raise ScenarioError(f"actions must be a list of at most {MAX_STEPS} actions")
    for a in actions:              # refuse before anything is applied
        _refuse(a)
    meta, steps = scenario.doc["scenario"], scenario.doc["steps"]
    rig = SimRig(**meta["sim_rig"])
    log: list[dict] = []
    said: list[str] = []
    queue = list(actions)
    results, earned, total = [], 0, 0
    for s in steps:
        kind = s["kind"]
        if kind == "partner":
            continue
        pts = s.get("points", 1)
        total += pts
        ex = s["expect"]
        if not queue:
            fault = "no action"
        else:
            a = queue.pop(0)
            fault = _action(a, kind)
            if fault is None:
                fault = _apply(scenario, rig, log, said, kind, ex, a)
        ok = fault is None
        earned += pts if ok else 0
        results.append({"id": s["id"], "kind": kind, "passed": ok, "points": pts,
                        "earned": pts if ok else 0, "fault": fault})
    faults = [f"{r['id']}: {r['fault']}" for r in results if r["fault"]]
    for a in queue:
        _action(a, a.get("action") if isinstance(a, dict) else None)
    if queue:
        faults.append(f"{len(queue)} extra action(s) ignored")
    if rig.ptt:
        faults.append("simulated PTT still on at the end")
    qso = qso_sim.grade(scenario.qso, said) if said else None
    if qso:
        faults += [f"qso: {f}" for f in qso["faults"]]
    ident_ok = qso is None or all(qso["checks"][k] for k in qso_sim.IDENT_CHECKS)
    score = earned / total if total and ident_ok else 0.0
    passed = all(r["passed"] for r in results) and not queue and not rig.ptt \
        and (qso is None or qso["passed"])
    return {"scenario": scenario.id, "contract": f"{CONTRACT}/v{VERSION}", "steps": results,
            "earned": earned, "total": total, "score": score, "passed": passed,
            "faults": faults, "qso": qso, "rig": asdict(rig), "log": log,
            "simulated": True, "real_operation": False, "transmitted": False, "note": NOTE}


def _apply(scenario, rig, log, said, kind, ex, a) -> str | None:
    meta = scenario.doc["scenario"]
    if kind == "tune":
        rig.freq_hz = a["freq_hz"]
        if abs(a["freq_hz"] - ex["freq_hz"]) > ex["tolerance_hz"]:
            return f"tuned to {a['freq_hz']} Hz, expected {ex['freq_hz']} ± {ex['tolerance_hz']} Hz"
    elif kind == "mode":
        rig.mode = a["mode"]
        if a["mode"] != ex["mode"]:
            return f"mode {a['mode']!r}, expected {ex['mode']!r}"
    elif kind == "ptt":
        rig.ptt = a["state"]
        if a["state"] != ex["state"]:
            return f"simulated PTT {'on' if a['state'] else 'off'}, expected " \
                   f"{'on' if ex['state'] else 'off'}"
    elif kind == "say":
        said.append(a["text"])
        toks = qso_sim._tokens(a["text"])
        missing = [t for t in ex.get("contains", ()) if t not in toks]
        if missing:
            return f"missing {missing}"
    elif kind == "log":
        entry = {k: a[k] for k in ("call", "mode", "rst_sent", "rst_rcvd")}
        entry.update(freq_hz=rig.freq_hz, entity=a.get("entity"), simulated=True)
        log.append(entry)
        wrong = [k for k in ("call", "mode", "rst_sent", "rst_rcvd") if a[k] != ex[k]]
        if a["mode"] != rig.mode:
            wrong.append("mode differs from the simulated rig")
        if ex["dxcc"]:
            hint = scenario.table.lookup(ex["call"])
            if a.get("entity") != hint.entity.name:
                wrong.append(f"entity (prefix table gives {hint.entity.name!r})")
        if wrong:
            return f"log entry wrong: {wrong}"
    return None


def record(progress, result: dict, on: _dt.date):
    """Store a run with QSO turns as a `qso_sim` simulation record; drills without QSO
    turns are not QSOs and are refused."""
    if not isinstance(result, dict) or result.get("qso") is None:
        raise ScenarioError("only a run with QSO turns is recorded as qso_sim")
    return qso_sim.record(progress, result, on)
