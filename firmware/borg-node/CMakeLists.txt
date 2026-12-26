# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# BORG node firmware skeleton (#22): boot report and UART heartbeat only.
cmake_minimum_required(VERSION 3.16)
# Build only main and what it requires: Wi-Fi, Bluetooth and the rest are not built.
set(COMPONENTS main)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
set(PROJECT_VER "0.3.0")
project(borg-node)
