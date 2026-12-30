// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "lwip/sockets.h"

/* Signed control channel over Wi-Fi (ADR-0019): sub, ptt_k, ptt_u, ota, cl_on/cl_tx/cl_off on UDP 47802.
   Started by wifi.c once the station has an address. */
void netctl_start(void);
/* Wi-Fi lost: drop the host session and the audio peer, release PTT. */
void netctl_link_down(void);
/* The audio peer and session nonce of the current host session; false if there is none
   (or the last sub is older than 3 s). */
bool netctl_peer(struct sockaddr_in *peer, uint32_t *snonce);
/* The control socket (also receives T audio datagrams); -1 if not open. */
int netctl_socket(void);
/* An OTA download is running: PTT stays released. */
bool netctl_ota_busy(void);

/* Implemented in main.c: the PTT task takes these from a queue, never blocks the caller.
   'K' key or keep keyed; 'U' release and unlock (explicit ptt_u, failed OTA); 'R' release, keep
   any lock (link loss); 'L' release and lock (OTA). Release commands wait up to 20 ms for room. */
void ptt_net(char cmd);
bool ptt_keyed(void);
/* Second stage of the operator's no-signal rule (#23, 2026-12-29): T audio with a sample of at
   least SIGNAL_MIN (about -66 dBFS, not measured against a real microphone) counts as signal. A
   transmission keyed over Wi-Fi is released and locked after PTT_NOSIGNAL_MS without one. */
#define SIGNAL_MIN 16
void ptt_signal(void);
/* Clone mode (#6): 'C' hands the PTT pin to UART1 TX (push-pull from 0.7.5, PTT locked), 'E' gives it back.
   ptt_clone_tx queues 1..64 bytes (gap_ms 0..50 between bytes); false if not in clone mode. */
bool ptt_clone_active(void);
bool ptt_clone_tx(const uint8_t *b, int n, int gap_ms);
/* Implemented in netctl.c: radio bytes in clone mode, signed to the session host (BORG/1X). */
void netctl_clone_rx(const uint8_t *b, int n);

/* Implemented in audio.c (a no-op without USB audio): verified T audio of the session host,
   48 kHz mono S16LE. Played to the radio's mic only while PTT is keyed. */
void audio_tx_pcm(const int16_t *pcm, int samples);
/* True while PTT is keyed by a Wi-Fi ptt_k (not over the USB console): T datagrams play only then. */
bool ptt_audio_from_net(void);
