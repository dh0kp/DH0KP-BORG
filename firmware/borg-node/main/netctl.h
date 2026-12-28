// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "lwip/sockets.h"

/* Signed control channel over Wi-Fi (ADR-0019): sub, ptt_k, ptt_u, ota on UDP 47802.
   Started by wifi.c once the station has an address. */
void netctl_start(void);
/* Wi-Fi lost: drop the host session and the audio peer, release PTT. */
void netctl_link_down(void);
/* The audio peer of the current host session; false if there is none (or it is older than 3 s). */
bool netctl_peer(struct sockaddr_in *peer, uint32_t *hboot);
/* The control socket (also receives T audio datagrams); -1 if not open. */
int netctl_socket(void);
/* An OTA download is running: PTT stays released. */
bool netctl_ota_busy(void);

/* Implemented in main.c: the PTT task takes these from a queue, never blocks the caller.
   'K' key or keep keyed, 'U' release, 'L' release and lock (OTA, link loss). */
void ptt_net(char cmd);
bool ptt_keyed(void);

/* Implemented in audio.c (a no-op without USB audio): verified T audio of the session host,
   48 kHz mono S16LE. Played to the radio's mic only while PTT is keyed. */
void audio_tx_pcm(const int16_t *pcm, int samples);
