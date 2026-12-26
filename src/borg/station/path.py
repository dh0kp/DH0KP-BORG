# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Path categories of a reception or contact (#30, CROSS BORDER).

The logbook already stores the path (`borg.logbook.Path`: direct, repeater,
network-linked, unknown). This module does not add a second store; it names
the three categories the mission distinguishes and maps them 1:1 onto the
logbook values. Rule R4: an internet-linked path never counts as direct RF
reach, and neither does a repeater path.
"""
from __future__ import annotations

from enum import Enum

from borg.logbook import Path


class PathCategory(str, Enum):
    DIRECT = "direct"                    # direct RF, no repeater, no network
    REPEATER = "repeater"                # conventional RF repeater
    INTERNET_LINKED = "internet-linked"  # any internet/network link in the chain


_TO_LOGBOOK = {PathCategory.DIRECT: Path.DIRECT, PathCategory.REPEATER: Path.REPEATER,
               PathCategory.INTERNET_LINKED: Path.NETWORK_LINKED}
_FROM_LOGBOOK = {v: k for k, v in _TO_LOGBOOK.items()}


def to_logbook(cat) -> Path:
    return _TO_LOGBOOK[PathCategory(cat)]


def from_logbook(path) -> PathCategory | None:
    """None for `Path.UNKNOWN`: an unknown path is not guessed into a category."""
    return _FROM_LOGBOOK.get(Path(path))


def _category(path) -> PathCategory | None:
    if isinstance(path, Path):
        return from_logbook(path)
    try:
        return PathCategory(path)
    except ValueError:
        return from_logbook(path)   # logbook spelling, e.g. "network-linked"


def counts_as_direct_rf(path) -> bool:
    return _category(path) is PathCategory.DIRECT


def direct_rf_distance_km(path, distance_km) -> float | None:
    """The distance as direct RF reach, only for a direct path. For a repeater,
    internet-linked or unknown path the answer is None: the distance between
    the stations says nothing about our RF reach."""
    if not counts_as_direct_rf(path) or distance_km is None:
        return None
    if isinstance(distance_km, bool) or not isinstance(distance_km, (int, float)) \
            or not 0 <= distance_km < float("inf"):
        raise ValueError("distance_km must be a finite number >= 0")
    return float(distance_km)
