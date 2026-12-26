# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated adapter for the core (#2): pretends to be nodes that register and
send heartbeats. No hardware, no network, no RF. Used by tests and demos."""
from __future__ import annotations

import json
import pathlib
import threading

from .registry import Registry


def load_manifests(directory) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(pathlib.Path(directory).glob("*.json"))]


class SimulatedNodes:
    """Registers manifests and heartbeats them on demand (`beat`) or from a
    background thread. Individual modules can be silenced to simulate a dead
    node or a dead guard."""

    def __init__(self, registry: Registry, manifests, clock, lock: threading.Lock | None = None):
        self.registry, self.clock = registry, clock
        self.lock = lock or threading.Lock()
        self.silenced: set[str] = set()
        with self.lock:
            self.ids = [registry.register(m, clock()) for m in manifests]
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def silence(self, module_id: str) -> None:
        self.silenced.add(module_id)

    def beat(self) -> None:
        now = self.clock()
        with self.lock:
            for mid in self.ids:
                if mid not in self.silenced:
                    self.registry.heartbeat(mid, now)

    def run(self, period_s: float) -> "SimulatedNodes":
        def loop():
            while not self._stop.wait(period_s):
                self.beat()
        self._thread = threading.Thread(target=loop, name="borg-sim-nodes", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
