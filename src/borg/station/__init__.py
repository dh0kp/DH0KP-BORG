# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Station profiles, path categories and the RX chain for FIRST CONTACT (#30).

Receive only, simulation first. Nothing here transmits, keys PTT, sends an
access tone or opens a repeater (docs/FIRST_CONTACT_RX.md).
"""
from .profiles import (RADIO_PROFILES, Plan, ProfileError, Purpose, RadioProfile,  # noqa: F401
                       RepeaterProfile, Status, load_repeaters, plan)
from .path import PathCategory, counts_as_direct_rf, direct_rf_distance_km  # noqa: F401
from .rx import ActiveChannel, ActivityDetector, DetectorConfig, RxCapture, Segment  # noqa: F401
from .packet_rx import PacketCapture, PacketCaptureStats  # noqa: F401,E402
