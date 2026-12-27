#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bridge the node's signed Wi-Fi telemetry to the core registry (#22, ADR-0017).

    python3 tools/node_bridge.py --node borg-4f7e04 \\
        --manifest contracts/nodes/borg-01-wifi-telemetry.json \\
        --telemetry-key-file ~/.config/borg/node.key \\
        --core-node-id BORG-01 --core-key-file ~/.config/borg/core-node.key \\
        [--core-url http://127.0.0.1:8740] [--min-interval 3] [--seconds 0]

Receives only; sends nothing to the node. Talks to a core on loopback only.
Registers telemetry-only manifests (no guard, no tx or actuator capability).
Both key files: hex, mode 600, outside the repository.
"""
import argparse
import json
import pathlib
import socket
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core.auth import KeyringError, NodeClient, _read_private  # noqa: E402
from borg.node.bridge import Bridge, BridgeError  # noqa: E402
from borg.node.telemetry import MAX_DATAGRAM, PORT, Receiver  # noqa: E402


def hex_key(path: str, what: str) -> bytes:
    raw = _read_private(pathlib.Path(path).expanduser(), what)
    return bytes.fromhex(raw.decode("ascii").strip())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--node", required=True, help="node id in the telemetry, e.g. borg-4f7e04")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--telemetry-key-file", default=str(pathlib.Path.home() / ".config/borg/node.key"))
    ap.add_argument("--core-node-id", required=True, help="node id in the core keyring")
    ap.add_argument("--core-key-file", required=True)
    ap.add_argument("--core-url", default="http://127.0.0.1:8740")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--min-interval", type=float, default=3.0,
                    help="seconds between heartbeats; keep min-interval + 4 below the core TTL (default 10)")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this time (0: run)")
    a = ap.parse_args(argv)
    try:
        manifest = json.loads(pathlib.Path(a.manifest).read_text(encoding="utf-8"))
        tkey, ckey = hex_key(a.telemetry_key_file, "telemetry key"), hex_key(a.core_key_file, "core node key")
        if tkey == ckey:
            raise ValueError("telemetry key and core node key must differ")
        rx = Receiver(tkey)
        client = NodeClient(a.core_node_id, ckey, a.core_url)
        bridge = Bridge(client, a.node, manifest, time.monotonic, a.min_interval)
    except (OSError, ValueError, KeyringError, BridgeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("", a.port))
    s.settimeout(1.0)
    end = time.monotonic() + a.seconds if a.seconds else None
    sent = 0
    while end is None or time.monotonic() < end:
        try:
            data, _ = s.recvfrom(MAX_DATAGRAM + 1)
        except socket.timeout:
            continue
        msg = rx.accept(data)
        if msg is None:
            continue
        try:
            if bridge.handle(msg):
                sent += 1
        except (OSError, ValueError) as e:   # core down or no JSON answer: keep receiving, try later
            print(f"{time.strftime('%H:%M:%S')} core unreachable or bad answer: {e}", flush=True)
            continue
        if bridge.log:
            kind, status = bridge.log[-1]
            if status != 200:
                print(f"{time.strftime('%H:%M:%S')} {kind}: HTTP {status}", flush=True)
            bridge.log.clear()
    print(f"heartbeats sent {sent}, telemetry rejected {rx.rejected}")
    return 0 if sent else 1


if __name__ == "__main__":
    sys.exit(main())
