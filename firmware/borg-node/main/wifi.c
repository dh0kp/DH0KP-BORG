// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Wi-Fi agent, stage 1 (#22): station mode and signed UDP telemetry, nothing
// is controlled over the network.
//
// - Provisioning only on the USB console (rule N5: provision is local-only).
//   SSID, PSK and the telemetry key go into NVS namespace "borg". The PSK and
//   the key are never printed.
// - Every telemetry datagram is one text line
//     BORG/1 node=<id> boot=<random> seq=<n> <payload> mac=<hmac>
//   where mac is HMAC-SHA256 (hex) over everything before " mac=". The host
//   checks it (tools/node_listen.py) and drops replays by boot and seq.
// - Sending runs in its own task ("wifi_tx"): wifi_send only copies the line
//   into a queue and never waits, so the keying task of main.c is never held by lwIP; if the
//   queue is full the line is dropped (the console line is always printed).
//   One sender also keeps seq strictly increasing in send order.
// - Re-provisioning needs "PROV CLEAR" first (rule N6: provisioning only in
//   UNPROVISIONED; PROV CLEAR on the USB console is the local factory reset).
// - WPA2 with an 8 to 63 byte passphrase, or an open network only when asked
//   for explicitly ("-" in place of the passphrase, node_provision.py --open;
//   ADR-0015). NVS is not encrypted, so SSID, PSK and key lie in clear text in
//   the flash of the node (ADR-0015).
// - Only namespace "borg" holds them: the Wi-Fi driver keeps its copy in RAM
//   (esp_wifi_set_storage(WIFI_STORAGE_RAM), CONFIG_ESP_WIFI_NVS_ENABLED=n) and
//   the PHY calibration is not stored. "PROV CLEAR" erases the whole NVS
//   partition, so remains of older images (nvs.net80211, phy) go too.
// - Broadcast to UDP port BORG_UDP_PORT, so no host address is configured.
// - Received: only the signed control channel of netctl.c (ADR-0019, replaces the
//   "no socket is read" rule of ADR-0015).
#include "wifi.h"

#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mbedtls/md.h"
#include "netctl.h"
#include "nvs.h"
#include "nvs_flash.h"

#define BORG_UDP_PORT 47801
#define KEY_LEN 32
#define TLM_LINE_MAX 260
#define QUEUE_LEN 8

static volatile bool s_up, s_prov, s_on;     /* set by callbacks, read by other tasks */
static int s_sock = -1;
static uint8_t s_key[KEY_LEN];
static size_t s_key_len;
static uint32_t s_boot, s_seq;
static char s_node[16];
static int s_attempt;
static esp_timer_handle_t s_retry;
static QueueHandle_t s_q;
static uint32_t s_dropped;

static void tx_task(void *arg);

static void retry(void *arg)
{
    (void)arg;
    esp_wifi_connect();
}

static int hexval(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* Decode hex into out (max cap bytes); returns the length or -1. */
static int unhex(const char *s, size_t n, uint8_t *out, size_t cap)
{
    if (n % 2 || n / 2 > cap) return -1;
    for (size_t i = 0; i < n / 2; i++) {
        int a = hexval(s[2 * i]), b = hexval(s[2 * i + 1]);
        if (a < 0 || b < 0) return -1;
        out[i] = (uint8_t)(a << 4 | b);
    }
    return (int)(n / 2);
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg; (void)data;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        s_up = false;
        netctl_link_down();                            /* PTT released, audio peer dropped */
        int delay_s = 1 << (s_attempt < 5 ? s_attempt : 5);      /* 1, 2, 4 … 32 s */
        s_attempt++;
        printf("BORG WIFI state=down retry_s=%d\n", delay_s);
        esp_timer_stop(s_retry);                       /* never block the event loop */
        esp_timer_start_once(s_retry, (uint64_t)delay_s * 1000000);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        s_up = true;
        s_attempt = 0;
        printf("BORG WIFI state=up udp=%d\n", BORG_UDP_PORT);  /* no address in the log */
        netctl_start();                                /* signed control channel (ADR-0019) */
    }
}

bool wifi_provisioned(void) { return s_prov; }
bool wifi_up(void) { return s_up; }
const char *wifi_node(void) { return s_node; }
uint32_t wifi_boot(void) { return s_boot; }
const uint8_t *wifi_key(size_t *len)
{
    *len = s_key_len;
    return s_key;
}
bool wifi_radio_on(void) { return s_on; }

void wifi_start(void)
{
    esp_err_t e = nvs_flash_init();
    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        e = nvs_flash_init();
    }
    uint8_t mac[6] = {0};
    esp_efuse_mac_get_default(mac);
    snprintf(s_node, sizeof s_node, "borg-%02x%02x%02x", mac[3], mac[4], mac[5]);
    s_boot = esp_random();
    char ssid[33] = {0}, psk[65] = {0};
    size_t ls = sizeof ssid, lp = sizeof psk;
    s_key_len = sizeof s_key;
    nvs_handle_t h;
    bool opened = e == ESP_OK && nvs_open("borg", NVS_READONLY, &h) == ESP_OK;
    s_prov = opened &&
             nvs_get_str(h, "ssid", ssid, &ls) == ESP_OK && nvs_get_str(h, "psk", psk, &lp) == ESP_OK &&
             nvs_get_blob(h, "key", s_key, &s_key_len) == ESP_OK && s_key_len == KEY_LEN &&
             (strlen(psk) == 0 || strlen(psk) >= 8);      /* "" only from an explicit open PROV */
    bool open_net = s_prov && strlen(psk) == 0;
    if (opened) {
        nvs_close(h);                 /* only a handle that nvs_open returned */
    }
    printf("BORG WIFI state=%s node=%s%s\n", s_prov ? "starting" : "unprovisioned", s_node,
           s_prov ? (open_net ? " auth=open" : " auth=wpa2") : "");
    if (!s_prov) {
        return;
    }
    const esp_timer_create_args_t ta = {.callback = retry, .name = "wifi_retry"};
    esp_timer_create(&ta, &s_retry);
    esp_netif_init();
    esp_event_loop_create_default();
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    bool ok = esp_wifi_init(&cfg) == ESP_OK &&
              esp_wifi_set_storage(WIFI_STORAGE_RAM) == ESP_OK;  /* the driver never writes SSID/PSK to NVS */
    esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL);
    wifi_config_t wc = {0};
    memcpy(wc.sta.ssid, ssid, strlen(ssid));
    memcpy(wc.sta.password, psk, strlen(psk));
    /* WPA2 at least, unless provisioned explicitly as open */
    wc.sta.threshold.authmode = open_net ? WIFI_AUTH_OPEN : WIFI_AUTH_WPA2_PSK;
    memset(psk, 0, sizeof psk);
    ok = ok && esp_wifi_set_mode(WIFI_MODE_STA) == ESP_OK &&
         esp_wifi_set_config(WIFI_IF_STA, &wc) == ESP_OK;
    memset(&wc, 0, sizeof wc);
    s_on = ok && esp_wifi_start() == ESP_OK;
    if (s_on) {
        /* Bench 2026-12-29 (#23), unconfirmed: with modem sleep (the default) about half of the
           100 audio datagrams/s seemed lost at RSSI -77 dBm, but that run was skewed by competing
           host sessions, so the 50 % is no measurement. The node runs on USB power: no power save. */
        esp_err_t ps = esp_wifi_set_ps(WIFI_PS_NONE);
        if (ps != ESP_OK) {
            printf("BORG WIFI ps=failed err=0x%x\n", (unsigned)ps);   /* Wi-Fi keeps running with modem sleep */
        }
    }
    if (!s_on) {
        printf("BORG WIFI state=failed step=init\n");
        return;
    }
    s_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    if (s_sock < 0) {
        printf("BORG WIFI state=failed step=socket\n");      /* station runs, no telemetry */
        return;
    }
    int yes = 1;
    setsockopt(s_sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof yes);
    s_q = xQueueCreate(QUEUE_LEN, TLM_LINE_MAX);
    if (s_q != NULL) {
        xTaskCreate(tx_task, "wifi_tx", 4096, NULL, 2, NULL);   /* below the keying task of main.c (10) */
    }
}

bool wifi_console_line(const char *line)
{
    if (strncmp(line, "PROV ", 5) != 0) {
        return false;
    }
    if (strcmp(line + 5, "CLEAR") == 0) {
        /* No nvs_open here: the factory reset must work even when NVS cannot be opened. */
        if (s_on) {
            esp_wifi_stop();
        }
        bool ok = nvs_flash_erase() == ESP_OK;       /* whole NVS partition: the factory reset of N6 */
        printf("BORG PROV result=%s restart=yes\n", ok ? "cleared" : "failed reason=erase");
        vTaskDelay(pdMS_TO_TICKS(100));
        esp_restart();
    }
    if (s_prov) {
        printf("BORG PROV result=rejected reason=provisioned need=clear\n");
        return true;
    }
    nvs_handle_t h;
    if (nvs_open("borg", NVS_READWRITE, &h) != ESP_OK) {
        printf("BORG PROV result=failed reason=nvs\n");
        return true;
    }
    const char *a = line + 5, *b = strchr(a, ' '), *c = b ? strchr(b + 1, ' ') : NULL;
    uint8_t ssid[33] = {0}, psk[65] = {0}, key[KEY_LEN];
    int ls = b ? unhex(a, (size_t)(b - a), ssid, 32) : -1;
    bool open_req = c && c - b - 1 == 1 && b[1] == '-';      /* explicit open network */
    int lp = open_req ? 0 : c ? unhex(b + 1, (size_t)(c - b - 1), psk, 63) : -1;
    int lk = c ? unhex(c + 1, strlen(c + 1), key, KEY_LEN) : -1;
    bool ok = ls > 0 && (lp >= 8 || (open_req && lp == 0)) && lk == KEY_LEN &&
              memchr(ssid, 0, (size_t)ls) == NULL && memchr(psk, 0, (size_t)lp) == NULL &&
              nvs_set_str(h, "ssid", (char *)ssid) == ESP_OK && nvs_set_str(h, "psk", (char *)psk) == ESP_OK &&
              nvs_set_blob(h, "key", key, (size_t)lk) == ESP_OK && nvs_commit(h) == ESP_OK;
    nvs_close(h);
    memset(psk, 0, sizeof psk);
    memset(key, 0, sizeof key);
    printf("BORG PROV result=%s ssid_len=%d key_len=%d auth=%s%s\n", ok ? "ok" : "rejected", ls, lk,
           open_req ? "open" : "wpa2",
           ok ? " restart=yes" : "");
    if (ok) {
        vTaskDelay(pdMS_TO_TICKS(100));
        esp_restart();
    }
    return true;
}

void wifi_send(const char *payload)
{
    if (s_q == NULL || !s_up) {
        return;
    }
    char item[TLM_LINE_MAX];
    strlcpy(item, payload, sizeof item);
    if (xQueueSend(s_q, item, 0) != pdTRUE) {      /* never wait: the keying task of main.c calls this */
        s_dropped++;
    }
}

uint32_t wifi_dropped(void) { return s_dropped; }

static void send_one(const char *payload)
{
    char msg[TLM_LINE_MAX + 140];
    int n = snprintf(msg, sizeof msg, "BORG/1 node=%s boot=%08lx seq=%lu %s", s_node,
                     (unsigned long)s_boot, (unsigned long)++s_seq, payload);
    if (n <= 0 || n >= (int)sizeof msg - 70) {          /* room for " mac=" and 64 hex */
        return;
    }
    uint8_t mac[32];
    mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), s_key, s_key_len,
                    (const unsigned char *)msg, (size_t)n, mac);
    n += snprintf(msg + n, sizeof msg - n, " mac=");
    for (int i = 0; i < 32; i++) {
        n += snprintf(msg + n, sizeof msg - n, "%02x", mac[i]);
    }
    struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons(BORG_UDP_PORT),
                             .sin_addr.s_addr = htonl(INADDR_BROADCAST)};
    sendto(s_sock, msg, (size_t)n, 0, (struct sockaddr *)&to, sizeof to);
}

static void tx_task(void *arg)
{
    (void)arg;
    char item[TLM_LINE_MAX];
    for (;;) {
        if (xQueueReceive(s_q, item, portMAX_DELAY) == pdTRUE && s_up && s_sock >= 0) {
            send_one(item);
        }
    }
}
