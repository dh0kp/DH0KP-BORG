# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Executable reference model of the ESP32 common base (#22). Standard library only.

This is the specification that later node firmware must satisfy, not firmware.
No hardware, no network, no RF: time is injected and the Wi-Fi link is a
callable. Passing these tests is simulation evidence only (docs/NODE.md).
"""
from .agent import USB, Node, NodeConfig, NodeState, backoff_delay  # noqa: F401
from .config import ConfigError, ConfigStore  # noqa: F401
from .ota import (OtaError, OtaManager, SlotState, build_image, image_board,  # noqa: F401
                  slot_limit)
from .profiles import PROFILES, check_manifest, guard_manifest, manifest_for  # noqa: F401
