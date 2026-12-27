# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Host-side bridge from the node's Wi-Fi telemetry to the core registry (#22, ADR-0017).

The node stays send-only (ADR-0015). The bridge accepts only correctly signed,
non-replayed BORG/1 datagrams (``telemetry.Receiver``), maps the node id to one
module id, registers that module's manifest once and then sends a heartbeat at
most every ``min_interval_s``. It talks to the core only through a client with
``post(body)`` (``borg.core.auth.NodeClient``, loopback only).

Because anyone who holds the telemetry key can make the module look alive, the
bridge refuses a manifest that could matter for safety: role ``guard``, or any
capability whose safety class is not ``none``. A heartbeat from here never makes
a guard fresh and never stands for a PTT or motor path.
"""
from dataclasses import dataclass, field

from borg.manifest import validate


class BridgeError(ValueError):
    pass


def check_manifest(manifest: dict) -> str:
    """The module id of a manifest the bridge may register; BridgeError otherwise."""
    errors = validate(manifest)
    if errors:
        raise BridgeError("invalid manifest: " + errors[0])
    module = manifest["module"]
    if module["role"] == "guard":
        raise BridgeError("a guard is never registered through the telemetry bridge")
    for cap in manifest["capabilities"]:
        if cap["safety_class"] != "none":
            raise BridgeError(f"capability {cap['id']} has safety class {cap['safety_class']}; "
                              "the bridge registers telemetry-only manifests")
    return module["id"]


@dataclass
class Bridge:
    client: object                    # .post(body) -> (status, dict)
    node: str                         # node id in the telemetry, e.g. borg-4f7e04
    manifest: dict
    clock: object                     # monotonic seconds
    min_interval_s: float = 3.0       # + 2 s HB period + one lost datagram < core TTL (10 s)
    module_id: str = field(init=False)
    registered: bool = field(default=False, init=False)
    last_sent: float = field(default=None, init=False)
    log: list = field(default_factory=list, init=False)

    def __post_init__(self):
        self.module_id = check_manifest(self.manifest)

    def handle(self, msg: dict):
        """Feed one accepted telemetry message. Returns what was sent, or None."""
        if msg.get("node") != self.node or not msg.get("payload", "").startswith("BORG HB "):
            return None
        now = self.clock()
        if self.registered and self.last_sent is not None and now - self.last_sent < self.min_interval_s:
            return None
        if not self.registered:
            status, _ = self.client.post({"type": "register", "manifest": self.manifest})
            self.log.append(("register", status))
            if status != 200:
                return None                 # try again with the next heartbeat
            self.registered = True
        status, _ = self.client.post({"type": "heartbeat", "module_ids": [self.module_id],
                                      "health": {"source": "wifi-telemetry", "boot": msg["boot"],
                                                 "seq": msg["seq"]}})
        self.log.append(("heartbeat", status))
        if status == 409:                   # core restarted and forgot the module
            self.registered = False
            return None
        if status == 200:
            self.last_sent = now
            return "heartbeat"
        return None
