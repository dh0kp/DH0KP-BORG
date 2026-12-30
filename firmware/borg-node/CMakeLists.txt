# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# BORG node firmware (#22): boot report, heartbeat, PTT (K1 V1.1), RXD sniffer, Wi-Fi telemetry after provisioning.
cmake_minimum_required(VERSION 3.16)
# Build only main and what it requires (Wi-Fi via main's REQUIRES); Bluetooth and the rest are not built.
set(COMPONENTS main)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
set(PROJECT_VER "0.6.13")
project(borg-node)
