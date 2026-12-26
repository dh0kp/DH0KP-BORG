# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG core (#2): capability registry, discovery and health. Never commands hardware."""
from .registry import Health, Registry, RegistryError  # noqa: F401
