# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the read-only core API with simulated nodes, in the foreground:

    PYTHONPATH=src python3 -m borg.core --manifests contracts/examples [--port 8740]

Loopback only. Stops with Ctrl-C. Not a system service (see #24).
"""
from __future__ import annotations

import argparse
import threading
import time

from .http import CoreServer
from .registry import Registry
from .sim import SimulatedNodes, load_manifests


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="borg.core", description=__doc__.splitlines()[0])
    ap.add_argument("--manifests", required=True, help="directory with *.json manifests (simulated)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0, help="0 = pick a free port")
    ap.add_argument("--ttl", type=float, default=10.0)
    ap.add_argument("--beat", type=float, default=2.0, help="simulated heartbeat period (s)")
    args = ap.parse_args(argv)
    lock = threading.Lock()
    reg = Registry(heartbeat_ttl_s=args.ttl)
    sim = SimulatedNodes(reg, load_manifests(args.manifests), time.monotonic, lock).run(args.beat)
    srv = CoreServer(reg, args.host, args.port, lock=lock).start()
    host, port = srv.address
    print(f"borg.core read-only API on http://{host}:{port}/health (simulated nodes: {len(sim.ids)})",
          flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()
        sim.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
