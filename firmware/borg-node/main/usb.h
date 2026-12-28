// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>

// USB host enumeration only (#23): reports descriptors, claims nothing, streams nothing.
// Returns false when the host could not start, or when this build has no USB host.
bool usb_enum_start(void);
