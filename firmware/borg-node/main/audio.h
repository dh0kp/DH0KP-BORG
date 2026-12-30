// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>
#include "sdkconfig.h"

#if CONFIG_BORG_USB_AUDIO
#define BORG_AUDIO 1
/* USB Audio Class host (ADR-0019, #23): radio audio from the card's capture stream as R
   datagrams to the audio peer; T audio to the card's playback stream only while PTT is keyed. */
bool audio_start(void);
/* For the heartbeat (#23): bit 0 capture stream open, bit 1 playback stream open; RX frames
   since boot; stall reopens since boot. */
unsigned audio_streams(void);
unsigned long audio_rx_frames(void);
unsigned long audio_reopens(void);
#else
#define BORG_AUDIO 0
static inline bool audio_start(void) { return false; }
static inline unsigned audio_streams(void) { return 0; }
static inline unsigned long audio_rx_frames(void) { return 0; }
static inline unsigned long audio_reopens(void) { return 0; }
#endif
