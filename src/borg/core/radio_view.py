# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RADIO workspace data for the COMMAND DECK (#275): GET /v0/radio.

Contract ``borg.core.radio-view`` 0.1. Stage A (ADR-0016): read-only.

The view shows what a rig backend *reports* (frequency, mode, passband, PTT
state) and the ``hf-tx`` gates of the release-gate register (#17). It gives
no authority: ``tx_authority`` is always false and every action in
``actions`` is disabled with its reason. The deck has no TX, PTT, tune or
clone-write path.

Fail safe: no backend, a backend error, a timeout or a PTT state the rig
cannot report all give ``display_state`` ``UNKNOWN/RX``: the deck does not
know the state and shows the station default (RX). It never means
"released" and never means that TX is allowed.

The only backend is ``RigReader``: a fresh read-only ``RigctldClient``
(loopback, ``allow_tune=False``) per read, which sends only ``f``, ``m`` and
``t``. ``k1_image`` is the read-only list of saved K1 clone images
(``borg.core.k1_images``, ``--radio-images DIR``; #6, #207, #252): names,
sizes, times and sha256 values, never image bytes. Without a directory it
reports ``available: false``. It does not change ``backend``, ``rig`` or
``display_state``.
"""
from __future__ import annotations

from borg.adapters.hamlib import RigctldClient

from . import k1_images

CONTRACT = "borg.core.radio-view"
VERSION = "0.1"
UNKNOWN_RX = "UNKNOWN/RX"
DISPLAY_STATES = ("RX", "TX (reported)", UNKNOWN_RX)
DECK_REASON = ("COMMAND DECK is read-only (stage A, #275): no TX, PTT, tune or write path; "
               "keying only through the local guard (#5) with its own GO (#30)")
# (id, label, kind). kind "tx" actions also name the hf-tx gate state.
ACTIONS = (
    ("ptt", "PTT / key transmitter", "tx"),
    ("tune", "Set frequency / mode", "tune"),
    ("clone-write", "Write K1 clone image", "write"),
)
_KIND_REASON = {
    "tx": "",
    "tune": "tune needs a command envelope and lease (ADR-0008), not offered here",
    "write": "K1 configuration write is not implemented (#6, #207)",
}


class RigReader:
    """Read-only rigctld backend: f, m, t over loopback, nothing else.

    A new client per read, so a broken stream is never reused; each command
    has ``timeout`` seconds, so one read takes at most 3 * timeout."""

    kind = "rigctld"

    def __init__(self, port: int, host: str = "127.0.0.1", timeout: float = 0.5):
        RigctldClient(host, port, timeout)  # validates host (loopback) and port now
        self.host, self.port, self.timeout = host, port, timeout

    def read(self) -> dict:
        with RigctldClient(self.host, self.port, self.timeout, allow_tune=False) as c:
            freq = c.get_frequency()
            mode = c.get_mode()
            ptt = c.get_ptt()
        return {"frequency_hz": freq, "mode": mode.mode, "passband_hz": mode.passband_hz,
                "ptt": ptt}


def _gate_summary(gates: list) -> str:
    opened = [f"{g['mode']}/hf-tx" for g in gates if g["open"]]
    closed = len(gates) - len(opened)
    if not opened:
        return f"hf-tx gates: all {closed} closed"
    return (f"hf-tx gates: {', '.join(opened)} open, {closed} closed; "
            "an open gate is only a precondition, not a permission")


def view(reader, gates_view: dict, images=None) -> dict:
    """Build the radio view. ``reader`` is None or has ``kind`` and ``read()``;
    ``gates_view`` is the borg.core.gates-view dict (fail closed when invalid);
    ``images`` is None or a ``k1_images.ImageDir`` (read-only)."""
    rig = {"frequency_hz": None, "mode": None, "passband_hz": None, "ptt": "unknown"}
    if reader is None:
        backend = {"kind": "none", "status": "none", "error": "no rig backend configured"}
    else:
        backend = {"kind": str(getattr(reader, "kind", "unknown")), "status": "ok", "error": None}
        try:
            r = reader.read()
            ptt = r["ptt"]
            rig = {"frequency_hz": int(r["frequency_hz"]), "mode": str(r["mode"]),
                   "passband_hz": int(r["passband_hz"]),
                   "ptt": "tx" if ptt is True else "rx" if ptt is False else "unknown"}
        except Exception as e:  # any failure: unknown, never old or guessed values
            rig = {"frequency_hz": None, "mode": None, "passband_hz": None, "ptt": "unknown"}
            backend.update(status="error", error=type(e).__name__)
    display = {"rx": "RX", "tx": "TX (reported)"}.get(rig["ptt"], UNKNOWN_RX)
    valid = gates_view.get("register_valid") is True
    gates = [{"mode": g["mode"], "purpose": g["purpose"], "open": valid and g["open"] is True,
              "reason": g["reason"] if valid else "register missing or invalid"}
             for g in gates_view.get("gates", []) if g.get("purpose") == "hf-tx"]
    summary = _gate_summary(gates)
    actions = []
    for aid, label, kind in ACTIONS:
        extra = summary if kind == "tx" else _KIND_REASON[kind]
        actions.append({"id": aid, "label": label, "kind": kind, "enabled": False,
                        "reason": f"{DECK_REASON}; {extra}"})
    return {"contract": CONTRACT, "version": VERSION, "stage": "A", "read_only": True,
            "tx_authority": False, "backend": backend, "rig": rig, "display_state": display,
            "gates": gates, "gate_summary": summary,
            "k1_image": k1_images.view(images),
            "actions": actions}
