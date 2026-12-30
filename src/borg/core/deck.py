# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK module manifest (#49): GET /v0/deck/modules.

Contract ``borg.deck-modules`` version 1. One entry per workspace of the
roadmap in docs/COMMAND_DECK.md; a test keeps both in step.

Every ``route``, ``health`` and ``sources`` value is a relative URL reference
against the *core root*, i.e. the URL a reverse proxy maps its prefix to (the
manifest itself is ``v0/deck/modules`` below that root). No value contains a
scheme, host or leading slash, so the manifest stays valid under any prefix.

``state``:
  * ``available``: a read-only view exists in this build.
  * ``planned``: on the roadmap only; nothing of it is implemented.
  * ``offline``: implemented, but its data source cannot be read right now.
``role`` is the identity role (#51) a module needs. The deck has no login yet
and docs/IDENTITY.md maps no role to a deck module, so it is null everywhere.
"""
from __future__ import annotations

CONTRACT = "borg.deck-modules"
VERSION = 1
STATES = ("available", "planned", "offline")

# (id, title, depends on issues, route, sources). Built from the roadmap table in
# docs/COMMAND_DECK.md; only rows marked "done" there have a route.
_MODULES = (
    ("nodes-system", "NODES / SYSTEM", (2, 4, 22, 23, 24), "ui/#nodes", ("v0/snapshot",)),
    ("release-gates", "RELEASE GATES", (5, 17), "ui/#gates", ("v0/gates",)),
    ("assimilation", "ASSIMILATION", (46,), "ui/#assimilation", ("v0/upstream",)),
    ("radio", "RADIO", (6, 7, 10, 11), None, ()),
    ("spectrum-dsp", "SPECTRUM / DSP", (9, 11, 15, 46), None, ()),
    ("antenna", "ANTENNA", (5, 8, 14), None, ()),
    ("digital", "DIGITAL", (9, 19, 20, 46), None, ()),
    ("lab", "LAB", (15, 39), None, ()),
    ("world", "WORLD", (46,), None, ()),
    ("log", "LOG", (31, 18), None, ()),
    ("intelligence", "INTELLIGENCE", (19, 20), None, ()),
    ("shell", "Shell", (46,), None, ()),
)
# Version of an available view = version of the read-only view contract it shows.
_VIEW_VERSION = "0.1"


def manifest(offline: frozenset | set = frozenset()) -> dict:
    """The manifest; ids in ``offline`` are reported as offline (only
    implemented modules can be offline)."""
    modules = []
    for mid, title, issues, route, sources in _MODULES:
        implemented = route is not None
        state = ("offline" if mid in offline else "available") if implemented else "planned"
        modules.append({
            "id": mid, "title": title, "state": state, "route": route,
            "version": _VIEW_VERSION if implemented else None,
            "health": "health" if implemented else None,
            "sources": list(sources), "issues": list(issues), "role": None,
        })
    # read_only: nothing in this build of the deck can trigger an action.
    return {"contract": CONTRACT, "version": VERSION, "relative_to": "core-root",
            "read_only": True, "modules": modules}
