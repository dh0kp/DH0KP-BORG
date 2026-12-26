# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audio over IP with a simulated radio (#9). Standard library only.

Simulation only: no sound card, no I2S/codec hardware, no RF. The audio path
holds no PTT logic; keying requests go through `control.ControlSession` to a
`borg.guard.TxGuard` (docs/AUDIO.md).
"""
from .packet import Codec, Packet, PacketError, seq_diff  # noqa: F401
from .jitter import JitterBuffer, JitterStats  # noqa: F401
