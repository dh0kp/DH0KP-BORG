// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
#include "conframe.h"
#include <string.h>

uint32_t cf_crc32(const uint8_t *p, int n)
{
    uint32_t c = 0xFFFFFFFFu;
    for (int i = 0; i < n; i++) {
        c ^= p[i];
        for (int k = 0; k < 8; k++) {
            c = (c >> 1) ^ (0xEDB88320u & (uint32_t)-(int32_t)(c & 1));
        }
    }
    return ~c;
}

void cf_init(cf_reader *r, cf_handler on, void *ctx)
{
    memset(r, 0, sizeof *r);
    r->state = CF_LINE;
    r->on = on;
    r->ctx = ctx;
}

void cf_idle(cf_reader *r, int64_t now_ms)
{
    if (!r->any || now_ms - r->last_ms < CF_IDLE_MS) {
        return;
    }
    if (r->state == CF_FRAME) {
        r->cut_frame++;
    } else if (r->state == CF_TEXT) {
        r->cut_line++;
    }
    if (r->state != CF_LINE) {
        r->pend_len = r->pend_pos = 0;
        r->state = CF_LINE;
        r->len = 0;
        r->too_long = false;
        r->hunt_a5 = false;
    }
}

static uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
static uint32_t rd32(const uint8_t *p) { return (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

/* Drop the frame in buf and read it again from byte `from` in HUNT, ahead of the bytes still
   pending: frames found in it are handed on (a damaged header with a larger n swallows the
   frames behind it). Iterative, never recursive: the PTT task has a small stack. */
static void requeue(cf_reader *r, int from)
{
    int n = r->len - from, left = r->pend_len - r->pend_pos;
    if (n + left > (int)sizeof r->pend) {          /* cannot happen (one frame plus one frame) */
        r->pend_len = r->pend_pos = 0;
        left = 0;
        n = n > (int)sizeof r->pend ? (int)sizeof r->pend : n;
    }
    memmove(r->pend + n, r->pend + r->pend_pos, (size_t)left);
    memcpy(r->pend, r->buf + from, (size_t)n);
    r->pend_len = n + left;
    r->pend_pos = 0;
    r->state = CF_HUNT;
    r->len = 0;
    r->hunt_a5 = false;
}

static bool header_ok(const uint8_t *h)
{
    char t = (char)h[3];
    uint16_t n = rd16(h + 6);
    if (h[2] != 1) {
        return false;
    }
    if (t == 'T') {
        return n >= 1 && n <= CF_MAX_SAMPLES;
    }
    return (t == 'K' || t == 'U') && n == 0;
}

static void feed(cf_reader *r, uint8_t b)
{
    switch (r->state) {
    case CF_LINE:
        if (b == 0xA5) {
            r->state = CF_FRAME;
            r->buf[0] = b;
            r->len = 1;
        } else if (b != '\n') {
            r->state = CF_TEXT;
            r->len = 0;
            r->too_long = b < 0x20 || b > 0x7E;
            if (b != '\r' && !r->too_long) {
                r->buf[r->len++] = b;
            }
            if (b == '\r') {
                r->too_long = false;
            }
        }
        return;
    case CF_TEXT:
        if (b == '\n') {
            bool ok = !r->too_long;
            if (ok) {
                memcpy(r->line, r->buf, (size_t)r->len);
                r->line[r->len] = 0;
            }
            r->state = CF_LINE;
            r->len = 0;
            if (ok) {
                r->type = 0;
                r->on(r->ctx, r);
            }
            return;
        }
        if (b == '\r') {
            return;
        }
        if (b < 0x20 || b > 0x7E) {
            r->too_long = true;                /* not printable ASCII (a NUL would cut strcmp): drop */
        } else if (r->len < CF_LINE_MAX) {
            r->buf[r->len++] = b;
        } else {
            r->too_long = true;
        }
        return;
    case CF_HUNT:
        if (!r->hunt_a5) {
            r->hunt_a5 = b == 0xA5;
        } else if (b == 0x5A) {
            r->state = CF_FRAME;
            r->buf[0] = 0xA5;
            r->buf[1] = 0x5A;
            r->len = 2;
            r->hunt_a5 = false;
        } else {
            r->hunt_a5 = b == 0xA5;
        }
        return;
    case CF_FRAME:
    default:
        r->buf[r->len++] = b;
        if (r->len == 2 && b != 0x5A) {
            r->bad_frame++;
            requeue(r, 1);
            return;
        }
        if (r->len == 8 && !header_ok(r->buf)) {
            r->bad_frame++;
            requeue(r, 1);
            return;
        }
        if (r->len >= 8) {
            int n = rd16(r->buf + 6);
            if (r->len == 8 + 2 * n + 4) {
                if (rd32(r->buf + 8 + 2 * n) != cf_crc32(r->buf + 2, 6 + 2 * n)) {
                    r->crc_err++;
                    requeue(r, 1);
                    return;
                }
                r->type = (char)r->buf[3];
                r->seq = rd16(r->buf + 4);
                r->samples = (uint16_t)n;
                r->pcm = (const int16_t *)(const void *)(r->buf + 8);
                r->on(r->ctx, r);
                r->state = CF_LINE;
                r->len = 0;
            }
        }
        return;
    }
}

void cf_feed(cf_reader *r, const uint8_t *b, int n, int64_t now_ms)
{
    if (n <= 0) {
        return;
    }
    for (int i = 0; i < n; i++) {
        feed(r, b[i]);
        while (r->pend_pos < r->pend_len) {
            feed(r, r->pend[r->pend_pos++]);
        }
    }
    r->any = true;
    r->last_ms = now_ms;
}

void cf_seq_reset(cf_seqgate *g) { g->have = false; }

bool cf_seq_accept(cf_seqgate *g, uint16_t seq)
{
    if (!g->have) {
        g->have = true;
        g->last = seq;
        return true;
    }
    uint16_t d = (uint16_t)(seq - g->last);
    if (d == 0) {
        g->dups++;
        return false;
    }
    if (d >= 0x8000) {
        g->late++;
        return false;
    }
    g->last = seq;
    return true;
}

void cf_upsample3(const int16_t *in, int n, int16_t *prev, int16_t *out)
{
    int32_t p = *prev;
    for (int i = 0; i < n; i++) {
        int32_t c = in[i];
        out[3 * i] = (int16_t)(p + (c - p) / 3);
        out[3 * i + 1] = (int16_t)(p + 2 * (c - p) / 3);
        out[3 * i + 2] = (int16_t)c;
        p = c;
    }
    *prev = (int16_t)p;
}
