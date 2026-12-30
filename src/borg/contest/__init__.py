# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Contest engine (#18), shadow mode first. See docs/CONTEST.md.

Shadow evaluations are hypothetical: they never transmit, never confirm a
contact and must never be submitted as real contacts.
"""
from .locator import LocatorError, distance_km, to_latlon, validate_locator  # noqa: F401
from .profiles import PROFILES, Profile, get_profile  # noqa: F401
from .engine import ContestResult, ScoredContact, Status, evaluate, metrics  # noqa: F401
from .edi import EdiError, SubmissionRefused, export_edi, edi_filename, parse_edi  # noqa: F401
