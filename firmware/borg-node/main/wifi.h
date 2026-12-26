// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>

/* Wi-Fi station and signed UDP telemetry (#22, stage 1). Credentials only from the USB console. */
void wifi_start(void);
/* "PROV <ssid_hex> <psk_hex> <key_hex>" or "PROV CLEAR"; true if the line was a PROV line. */
bool wifi_console_line(const char *line);
/* Send one telemetry line, signed, as UDP broadcast; does nothing while offline. */
void wifi_send(const char *line);
bool wifi_provisioned(void);
