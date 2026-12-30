// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
/* Host harness for firmware/borg-node/main/conframe.c (tests/test_conframe_c.py).
   stdin: records of u32 time_ms, u16 n, n bytes. stdout: one line per event, then counters. */
#include <stdio.h>
#include "conframe.h"

static void on(void *ctx, const cf_reader *r)
{
    (void)ctx;
    if (r->type == 0) {
        printf("L ");                       /* hex: lines may hold any byte but newline */
        for (const char *p = r->line; *p; p++) {
            printf("%02x", (unsigned char)*p);
        }
        printf("\n");
    } else {
        uint32_t c = cf_crc32((const uint8_t *)r->pcm, 2 * r->samples);
        printf("F %c %u %u %08x\n", r->type, r->seq, r->samples, c);
    }
}

int main(void)
{
    static cf_reader r;
    cf_init(&r, on, NULL);
    unsigned char h[6];
    static unsigned char buf[65536];
    while (fread(h, 1, 6, stdin) == 6) {
        unsigned t = h[0] | h[1] << 8 | h[2] << 16 | (unsigned)h[3] << 24, n = h[4] | h[5] << 8;
        if (fread(buf, 1, n, stdin) != n) {
            return 2;
        }
        cf_feed(&r, buf, (int)n, (int64_t)t);
        if (n == 0) {
            cf_idle(&r, (int64_t)t);
        }
    }
    printf("C %u %u %u %u\n", r.crc_err, r.bad_frame, r.cut_frame, r.cut_line);
    cf_seqgate g = {0};
    unsigned seqs[] = {0, 0, 2, 1, 65535, 3};
    for (unsigned i = 0; i < sizeof seqs / sizeof *seqs; i++) {
        printf("S %u %d\n", seqs[i], cf_seq_accept(&g, (uint16_t)seqs[i]));
    }
    int16_t in[3] = {300, -300, 900}, out[9], prev = 0;
    cf_upsample3(in, 3, &prev, out);
    printf("U");
    for (int i = 0; i < 9; i++) {
        printf(" %d", out[i]);
    }
    printf("\n");
    return 0;
}
