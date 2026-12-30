// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
/* Console reader for text lines and USB audio frames (ADR-0019 amendment 3, #23).
   Pure C, no ESP-IDF: tests compile it on the host. It follows the Python reference
   src/borg/node/usbframe.py (FrameParser, SeqGate) state by state. */
#include <stdbool.h>
#include <stdint.h>

#define CF_MAX_SAMPLES 320
#define CF_LINE_MAX 300
#define CF_IDLE_MS 20

enum cf_state { CF_LINE, CF_TEXT, CF_FRAME, CF_HUNT };
typedef struct cf_reader cf_reader;
/* Called for every text line (type 0, line set) and every good frame (type 'T', 'K' or 'U';
   seq, samples, pcm set). pcm points into the reader and is valid during the call only. */
typedef void (*cf_handler)(void *ctx, const cf_reader *r);

struct cf_reader {
    cf_handler on;
    void *ctx;
    enum cf_state state;
    uint8_t buf[8 + 2 * CF_MAX_SAMPLES + 4];   /* a whole frame, or a text line (CF_LINE_MAX) */
    int len;
    bool too_long;                             /* line too long or not printable ASCII: dropped at '\n' */
    bool hunt_a5;                              /* HUNT: the last byte was 0xA5 */
    uint8_t pend[2 * (8 + 2 * CF_MAX_SAMPLES + 4)];   /* bytes to read again after a bad frame */
    int pend_len, pend_pos;
    int64_t last_ms;
    bool any;
    uint32_t crc_err, bad_frame, cut_frame, cut_line;
    /* the event being handed to on() */
    char line[CF_LINE_MAX + 1];
    char type;
    uint16_t seq;
    uint16_t samples;
    const int16_t *pcm;
};

typedef struct {
    bool have;
    uint16_t last;
    uint32_t dups, late;
} cf_seqgate;

void cf_init(cf_reader *r, cf_handler on, void *ctx);
/* Call when a poll finds no byte: ends HUNT, cuts a partial frame or line once CF_IDLE_MS
   passed since the last byte. A late poll that does find bytes is no gap (the UART buffered them). */
void cf_idle(cf_reader *r, int64_t now_ms);
/* Bytes read at now_ms. Events go to on(), also several per call: a frame whose header was
   damaged can swallow good frames behind it, and the hunt after its CRC error finds them. */
void cf_feed(cf_reader *r, const uint8_t *b, int n, int64_t now_ms);

void cf_seq_reset(cf_seqgate *g);
bool cf_seq_accept(cf_seqgate *g, uint16_t seq);

uint32_t cf_crc32(const uint8_t *p, int n);
/* 16 kHz -> 48 kHz by linear interpolation; *prev holds the last input sample across calls
   (reset it to 0 with the seq gate). out must hold 3 * n samples. */
void cf_upsample3(const int16_t *in, int n, int16_t *prev, int16_t *out);
