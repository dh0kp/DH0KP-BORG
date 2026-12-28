// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Wi-Fi station and signed UDP telemetry (#22, stage 1). Credentials only from the USB console. */
void wifi_start(void);
/* "PROV <ssid_hex> <psk_hex> <key_hex>" or "PROV CLEAR"; true if the line was a PROV line. */
bool wifi_console_line(const char *line);
/* Queue one telemetry line for the wifi_tx task (signed UDP broadcast). Never blocks;
   does nothing while offline, drops the line if the queue is full. */
void wifi_send(const char *line);
/* Lines dropped because the queue was full. */
uint32_t wifi_dropped(void);
bool wifi_provisioned(void);
/* True only if the station was started (esp_wifi_init/set_config/start all returned ESP_OK). */
bool wifi_radio_on(void);
/* For the control channel (ADR-0019): node id, boot id, provisioned key (32 bytes). */
const char *wifi_node(void);
uint32_t wifi_boot(void);
const uint8_t *wifi_key(size_t *len);
bool wifi_up(void);
