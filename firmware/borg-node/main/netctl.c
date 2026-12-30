// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Signed control channel over Wi-Fi (ADR-0019, #23). One UDP socket on port 47802:
// - text lines "BORG/1C node=.. nboot=.. hboot=.. seq=.. cmd=.. mac=.." (HMAC-SHA256, node key);
// - binary "BA" T datagrams (audio to the radio's mic) of the current host session.
// Everything that does not verify is dropped without an answer. PTT goes through the
// same task and pin as the console PTT (main.c), with the same 1 s watchdog and
// PTT_MAX_MS maximum (185 s from 0.6.8, 16 s before). OTA pulls a signed image over TCP from
// the session host into the passive slot.

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "esp_app_format.h"
#include "esp_ota_ops.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mbedtls/md.h"
#include "mbedtls/pk.h"
#include "mbedtls/sha256.h"

#include "netctl.h"
#include "wifi.h"

#define CTL_PORT 47802
#define CTL_MAX 400
#define PEER_MS 3000
#define TRAILER_LEN 118
#define SIG_MAX 72
#define BOARD_LEN 32
#define OTA_CHUNK 1024

extern const char ota_pubkey_start[] asm("_binary_ota_pubkey_pem_start");
extern const char ota_pubkey_end[] asm("_binary_ota_pubkey_pem_end");

static int s_sock = -1;
static volatile uint32_t s_hboot;          /* 0 = no session */
static volatile uint32_t s_snonce;         /* drawn by the node for each new session, never 0 */
static uint32_t s_seq, s_tseq;
static struct sockaddr_in s_peer;
static volatile int64_t s_peer_until;
static volatile bool s_ota;
static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;

static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }

int netctl_socket(void) { return s_sock; }
bool netctl_ota_busy(void) { return s_ota; }

bool netctl_peer(struct sockaddr_in *peer, uint32_t *snonce)
{
    bool ok;
    portENTER_CRITICAL(&s_lock);
    ok = s_hboot != 0 && now_ms() < s_peer_until;
    if (ok) {
        *peer = s_peer;
        *snonce = s_snonce;
    }
    portEXIT_CRITICAL(&s_lock);
    return ok;
}

void netctl_link_down(void)
{
    ptt_net('R');                          /* release; a max or OTA lock stays */
    ptt_net('E');                          /* and end a clone session (#6) */
    portENTER_CRITICAL(&s_lock);
    s_hboot = 0;
    s_snonce = 0;
    s_peer_until = 0;
    portEXIT_CRITICAL(&s_lock);
}

static void hmac(const uint8_t *msg, size_t n, uint8_t out[32])
{
    size_t kl;
    const uint8_t *k = wifi_key(&kl);
    mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), k, kl, msg, n, out);
}

static bool ct_equal(const uint8_t *a, const uint8_t *b, size_t n)
{
    uint8_t d = 0;
    for (size_t i = 0; i < n; i++) {
        d |= a[i] ^ b[i];
    }
    return d == 0;
}

static int hexval(char c)
{
    return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

static bool unhex(const char *s, size_t n, uint8_t *out)
{
    for (size_t i = 0; i < n; i++) {
        int h = hexval(s[2 * i]), l = hexval(s[2 * i + 1]);
        if (h < 0 || l < 0) {
            return false;
        }
        out[i] = (uint8_t)(h << 4 | l);
    }
    return true;
}

/* --- OTA ------------------------------------------------------------------------------- */

typedef struct {
    struct sockaddr_in from;
    uint32_t size;
    uint8_t sha[32];
} ota_job_t;

static ota_job_t s_job;

static bool read_full(int s, uint8_t *buf, size_t n)
{
    size_t got = 0;
    while (got < n) {
        int r = recv(s, buf + got, n - got, 0);
        if (r <= 0) {
            return false;
        }
        got += (size_t)r;
    }
    return true;
}

static const char *ota_run(const ota_job_t *j)
{
    const esp_partition_t *part = esp_ota_get_next_update_partition(NULL);
    if (part == NULL) {
        return "no_slot";
    }
    if (j->size <= TRAILER_LEN + sizeof(esp_image_header_t) || j->size - TRAILER_LEN > part->size) {
        return "size";
    }
    const uint32_t app_len = j->size - TRAILER_LEN;
    int s = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (s < 0) {
        return "socket";
    }
    struct timeval tv = {.tv_sec = 10};
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    if (connect(s, (const struct sockaddr *)&j->from, sizeof j->from) != 0) {
        close(s);
        return "connect";
    }
    esp_ota_handle_t h = 0;
    if (esp_ota_begin(part, OTA_WITH_SEQUENTIAL_WRITES, &h) != ESP_OK) {
        close(s);
        return "begin";
    }
    mbedtls_sha256_context all, sig;
    mbedtls_sha256_init(&all);
    mbedtls_sha256_init(&sig);
    mbedtls_sha256_starts(&all, 0);
    mbedtls_sha256_starts(&sig, 0);
    static uint8_t buf[OTA_CHUNK];
    const char *err = NULL;
    uint32_t done = 0;
    while (done < app_len && err == NULL) {
        size_t n = app_len - done < OTA_CHUNK ? app_len - done : OTA_CHUNK;
        if (!read_full(s, buf, n)) {
            err = "read";
        } else if (esp_ota_write(h, buf, n) != ESP_OK) {
            err = "write";
        } else {
            mbedtls_sha256_update(&all, buf, n);
            mbedtls_sha256_update(&sig, buf, n);
            done += n;
        }
    }
    uint8_t tr[TRAILER_LEN];
    if (err == NULL && !read_full(s, tr, sizeof tr)) {
        err = "read";
    }
    close(s);
    uint8_t total[32], digest[32];
    if (err == NULL) {
        mbedtls_sha256_update(&all, tr, sizeof tr);
        mbedtls_sha256_finish(&all, total);
        mbedtls_sha256_update(&sig, tr + 8, BOARD_LEN + 4);
        mbedtls_sha256_finish(&sig, digest);
        char board[BOARD_LEN + 1] = {0};
        memcpy(board, tr + 8, BOARD_LEN);
        uint32_t len_field = (uint32_t)tr[40] | (uint32_t)tr[41] << 8 | (uint32_t)tr[42] << 16 | (uint32_t)tr[43] << 24;
        uint16_t sig_len = (uint16_t)(tr[44] | tr[45] << 8);
        if (!ct_equal(total, j->sha, 32)) {
            err = "sha";
        } else if (memcmp(tr, "BORGSIG1", 8) != 0) {
            err = "trailer";
        } else if (strncmp(board, CONFIG_BORG_BOARD_PROFILE, BOARD_LEN) != 0 ||
                   strlen(CONFIG_BORG_BOARD_PROFILE) >= BOARD_LEN) {
            err = "board";
        } else if (len_field != app_len || sig_len == 0 || sig_len > SIG_MAX) {
            err = "trailer";
        } else {
            mbedtls_pk_context pk;
            mbedtls_pk_init(&pk);
            int r = mbedtls_pk_parse_public_key(&pk, (const unsigned char *)ota_pubkey_start,
                                                (size_t)(ota_pubkey_end - ota_pubkey_start));
            if (r != 0 || mbedtls_pk_verify(&pk, MBEDTLS_MD_SHA256, digest, sizeof digest, tr + 46, sig_len) != 0) {
                err = "signature";
            }
            mbedtls_pk_free(&pk);
        }
    }
    mbedtls_sha256_free(&all);
    mbedtls_sha256_free(&sig);
    if (err != NULL) {
        esp_ota_abort(h);
        return err;
    }
    if (esp_ota_end(h) != ESP_OK) {        /* validates the app image (header, segments, hash) */
        return "image";
    }
    if (esp_ota_set_boot_partition(part) != ESP_OK) {
        return "boot";
    }
    return NULL;
}

static void ota_task(void *arg)
{
    (void)arg;
    printf("BORG OTA state=downloading size=%" PRIu32 "\n", s_job.size);
    const char *err = ota_run(&s_job);
    if (err == NULL) {
        printf("BORG OTA state=done restart=1\n");
        vTaskDelay(pdMS_TO_TICKS(500));
        esp_restart();
    }
    printf("BORG OTA state=failed reason=%s\n", err);
    s_ota = false;
    ptt_net('U');                          /* unlock; PTT stays released */
    vTaskDelete(NULL);
}

/* --- control lines --------------------------------------------------------------------- */

static uint32_t s_xseq;

/* Clone mode (#6): bytes from the radio's TXD go signed to the session host:
   "BORG/1X node= nboot= hboot= snonce= seq= hex= mac=". */
void netctl_clone_rx(const uint8_t *b, int n)
{
    struct sockaddr_in peer;
    uint32_t sn;
    uint32_t hb;
    portENTER_CRITICAL(&s_lock);               /* peer, hboot and snonce of one and the same session */
    bool ok = s_hboot != 0 && now_ms() < s_peer_until;
    peer = s_peer;
    sn = s_snonce;
    hb = s_hboot;
    portEXIT_CRITICAL(&s_lock);
    if (n < 1 || n > 64 || s_sock < 0 || !ok) {
        return;
    }
    char line[300];
    int rn = snprintf(line, sizeof line, "BORG/1X node=%s nboot=%08lx hboot=%08lx snonce=%08lx seq=%lu hex=",
                      wifi_node(), (unsigned long)wifi_boot(), (unsigned long)hb, (unsigned long)sn,
                      (unsigned long)++s_xseq);
    for (int i = 0; i < n; i++) {
        rn += snprintf(line + rn, sizeof line - rn, "%02x", b[i]);
    }
    uint8_t m[32];
    hmac((const uint8_t *)line, (size_t)rn, m);
    rn += snprintf(line + rn, sizeof line - rn, " mac=");
    for (int i = 0; i < 32; i++) {
        rn += snprintf(line + rn, sizeof line - rn, "%02x", m[i]);
    }
    sendto(s_sock, line, (size_t)rn, 0, (const struct sockaddr *)&peer, sizeof peer);
}

/* "BORG/1S node= nboot= hboot= snonce= mac=": the answer to an opening sub, and the signed ack
   of every sub in the session (ADR-0019), so a host notices at once when the session is gone. */
static void session_reply(const struct sockaddr_in *to, uint32_t hboot, uint32_t nonce)
{
    char reply[200];
    int rn = snprintf(reply, sizeof reply, "BORG/1S node=%s nboot=%08lx hboot=%08lx snonce=%08lx", wifi_node(),
                      (unsigned long)wifi_boot(), (unsigned long)hboot, (unsigned long)nonce);
    uint8_t rm[32];
    hmac((const uint8_t *)reply, (size_t)rn, rm);
    rn += snprintf(reply + rn, sizeof reply - rn, " mac=");
    for (int i = 0; i < 32; i++) {
        rn += snprintf(reply + rn, sizeof reply - rn, "%02x", rm[i]);
    }
    sendto(s_sock, reply, (size_t)rn, 0, (const struct sockaddr *)to, sizeof *to);
}

static void control(char *line, int n, const struct sockaddr_in *from)
{
    /* "<body> mac=<64 hex>" */
    if (n < 70 || strncmp(line + n - 69, " mac=", 5) != 0) {
        return;
    }
    const int body_len = n - 69;
    uint8_t mac[32], good[32];
    if (!unhex(line + n - 64, 32, mac)) {
        return;
    }
    hmac((const uint8_t *)line, (size_t)body_len, good);
    if (!ct_equal(mac, good, 32)) {
        return;
    }
    line[body_len] = 0;
    char node[16] = {0}, cmd[8] = {0};
    unsigned long nboot, hboot, snonce, seq;
    int used = 0;
    if (sscanf(line, "BORG/1C node=%15s nboot=%8lx hboot=%8lx snonce=%8lx seq=%10lu cmd=%7s%n", node, &nboot,
               &hboot, &snonce, &seq, cmd, &used) != 6) {
        return;
    }
    /* canonical form only: the same fields printed again must give the same prefix */
    char canon[112];
    int cn = snprintf(canon, sizeof canon, "BORG/1C node=%s nboot=%08lx hboot=%08lx snonce=%08lx seq=%lu cmd=%s",
                      node, nboot, hboot, snonce, seq, cmd);
    if (cn != used || strncmp(canon, line, (size_t)used) != 0 || strcmp(node, wifi_node()) != 0 ||
        (uint32_t)nboot != wifi_boot() || hboot == 0 || seq == 0) {
        return;
    }
    const char *args = line + used;
    /* Session opening (ADR-0019): "sub" with snonce=0. The node draws a fresh session nonce and
       answers it signed to the sender; every other line and every T datagram must carry it. A
       recorded session is worthless later: its nonce is never drawn again (2^-32), so a replay can
       at most open a session that the replayer cannot use (no key). */
    if (snonce == 0) {
        if (strcmp(cmd, "sub") != 0 || *args != 0 || ptt_keyed() || s_ota) {
            return;                        /* only sub opens; never while keyed or updating */
        }
        uint32_t nonce;
        do {
            nonce = esp_random();
        } while (nonce == 0);
        portENTER_CRITICAL(&s_lock);
        s_hboot = (uint32_t)hboot;
        s_snonce = nonce;
        s_seq = 0;
        s_tseq = 0;
        s_peer = *from;
        s_peer_until = now_ms() + PEER_MS;
        portEXIT_CRITICAL(&s_lock);
        session_reply(from, (uint32_t)hboot, nonce);
        printf("BORG NET session=new\n");
        return;
    }
    if ((uint32_t)snonce != s_snonce || (uint32_t)hboot != s_hboot || (uint32_t)seq <= s_seq) {
        return;                            /* other session, replay or out of order */
    }
    s_seq = (uint32_t)seq;
    if (strcmp(cmd, "sub") == 0 && *args == 0) {
        session_reply(from, (uint32_t)hboot, s_snonce);   /* signed ack: the host sees the session is alive */
        portENTER_CRITICAL(&s_lock);
        bool was = now_ms() < s_peer_until;
        s_peer = *from;
        s_peer_until = now_ms() + PEER_MS;
        portEXIT_CRITICAL(&s_lock);
        if (!was) {
            printf("BORG NET audio_peer=on\n");
        }
    } else if (strcmp(cmd, "ptt_k") == 0 && *args == 0) {
        if (!s_ota) {
            ptt_net('K');
        }
    } else if (strcmp(cmd, "ptt_u") == 0 && *args == 0) {
        ptt_net('U');
    } else if (strcmp(cmd, "cl_on") == 0 && *args == 0) {
        /* clone mode (#6): only while released and without OTA; PTT stays locked meanwhile */
        if (!s_ota && !ptt_keyed()) {
            ptt_net('C');
        }
    } else if (strcmp(cmd, "cl_off") == 0 && *args == 0) {
        ptt_net('E');
    } else if (strcmp(cmd, "cl_tx") == 0) {
        unsigned gap;
        char hx[129] = {0};
        int au = 0;
        if (sscanf(args, " gap=%2u hex=%128[0-9a-f]%n", &gap, hx, &au) != 2 || args[au] != 0 || gap > 50 ||
            strlen(hx) % 2 != 0) {
            return;
        }
        uint8_t b[64];
        const int nb = (int)strlen(hx) / 2;
        if (unhex(hx, (size_t)nb, b)) {
            ptt_clone_tx(b, nb, (int)gap);
        }
    } else if (strcmp(cmd, "ota") == 0) {
        unsigned port, size;
        char sha[65] = {0};
        int au = 0;
        if (sscanf(args, " port=%5u size=%8u sha=%64[0-9a-f]%n", &port, &size, sha, &au) != 3 || args[au] != 0 ||
            strlen(sha) != 64 || port == 0 || port > 65535) {
            printf("BORG OTA state=refused reason=args\n");
            return;
        }
        if (s_ota || ptt_keyed() || ptt_clone_active()) {
            printf("BORG OTA state=refused reason=busy\n");
            return;
        }
        s_ota = true;
        ptt_net('L');
        s_job.from = *from;
        s_job.from.sin_port = htons((uint16_t)port);
        s_job.size = size;
        unhex(sha, 32, s_job.sha);
        if (xTaskCreate(ota_task, "ota", 8192, NULL, 3, NULL) != pdPASS) {
            s_ota = false;
            ptt_net('U');
            printf("BORG OTA state=failed reason=task\n");
        }
    }
}

/* --- T audio ---------------------------------------------------------------------------- */

static uint32_t rd32(const uint8_t *p) { return (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

static void audio_in(const uint8_t *b, int n)
{
    if (n < 20 + 2 + 16 || b[2] != 'T' || b[3] != 1) {
        return;
    }
    uint16_t samples = (uint16_t)(b[18] | b[19] << 8);
    if (samples == 0 || samples > 480 || n != 20 + 2 * samples + 16) {
        return;
    }
    uint8_t good[32];
    hmac(b, (size_t)(n - 16), good);
    uint32_t sn = rd32(b + 8), seq = rd32(b + 12);
    if (!ct_equal(good, b + n - 16, 16) || rd32(b + 4) != wifi_boot() || sn == 0 || sn != s_snonce ||
        seq <= s_tseq || (b[16] | b[17] << 8) != 48000) {
        return;
    }
    s_tseq = seq;
    if (!ptt_audio_from_net()) {
        return;                            /* keyed over USB frames: one path per keying (#23) */
    }
    const int16_t *pcm = (const int16_t *)(b + 20);
    for (int i = 0; i < samples; i++) {
        if (pcm[i] >= SIGNAL_MIN || pcm[i] <= -SIGNAL_MIN) {
            ptt_signal();                  /* a signal in this datagram (operator 2026-12-29, #23) */
            break;
        }
    }
    audio_tx_pcm(pcm, samples);
}

static void rx_task(void *arg)
{
    (void)arg;
    static uint8_t buf[1100];
    for (;;) {
        struct sockaddr_in from;
        socklen_t fl = sizeof from;
        int n = recvfrom(s_sock, buf, sizeof buf - 1, 0, (struct sockaddr *)&from, &fl);
        if (n <= 0 || fl != sizeof from) {
            vTaskDelay(pdMS_TO_TICKS(10));
            continue;
        }
        if (n >= 2 && buf[0] == 'B' && buf[1] == 'A') {
            audio_in(buf, n);
        } else if (n <= CTL_MAX) {
            buf[n] = 0;
            if (strlen((char *)buf) == (size_t)n) {     /* no NUL inside */
                control((char *)buf, n, &from);
            }
        }
    }
}

void netctl_start(void)
{
    if (s_sock >= 0) {
        return;
    }
    int s = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(CTL_PORT), .sin_addr.s_addr = htonl(INADDR_ANY)};
    if (s < 0 || bind(s, (struct sockaddr *)&a, sizeof a) != 0) {
        if (s >= 0) {
            close(s);
        }
        printf("BORG NET state=failed step=socket\n");
        return;
    }
    s_sock = s;
    bool ok = xTaskCreate(rx_task, "netctl", 6144, NULL, 6, NULL) == pdPASS;
    printf("BORG NET state=%s udp=%d\n", ok ? "listening" : "failed", CTL_PORT);
}
