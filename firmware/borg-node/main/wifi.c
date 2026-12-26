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
// - Broadcast to UDP port BORG_UDP_PORT, so no host address is configured.
// - Nothing received from the network is acted on: no socket is read.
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
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mbedtls/md.h"
#include "nvs.h"
#include "nvs_flash.h"

#define BORG_UDP_PORT 47801
#define KEY_MAX 64

static bool s_up, s_prov;
static int s_sock = -1;
static uint8_t s_key[KEY_MAX];
static size_t s_key_len;
static uint32_t s_boot, s_seq;
static char s_node[16];
static int s_attempt;
static esp_timer_handle_t s_retry;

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
        int delay_s = 1 << (s_attempt < 5 ? s_attempt : 5);      /* 1, 2, 4 … 32 s */
        s_attempt++;
        printf("BORG WIFI state=down retry_s=%d\n", delay_s);
        esp_timer_stop(s_retry);                       /* never block the event loop */
        esp_timer_start_once(s_retry, (uint64_t)delay_s * 1000000);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        s_up = true;
        s_attempt = 0;
        printf("BORG WIFI state=up udp=%d\n", BORG_UDP_PORT);  /* no address in the log */
    }
}

bool wifi_provisioned(void) { return s_prov; }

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
    s_prov = e == ESP_OK && nvs_open("borg", NVS_READONLY, &h) == ESP_OK &&
             nvs_get_str(h, "ssid", ssid, &ls) == ESP_OK && nvs_get_str(h, "psk", psk, &lp) == ESP_OK &&
             nvs_get_blob(h, "key", s_key, &s_key_len) == ESP_OK && s_key_len >= 16;
    if (e == ESP_OK) {
        nvs_close(h);
    }
    printf("BORG WIFI state=%s node=%s\n", s_prov ? "starting" : "unprovisioned", s_node);
    if (!s_prov) {
        return;
    }
    const esp_timer_create_args_t ta = {.callback = retry, .name = "wifi_retry"};
    esp_timer_create(&ta, &s_retry);
    esp_netif_init();
    esp_event_loop_create_default();
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_wifi_init(&cfg);
    esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL);
    wifi_config_t wc = {0};
    memcpy(wc.sta.ssid, ssid, strlen(ssid));
    memcpy(wc.sta.password, psk, strlen(psk));
    wc.sta.threshold.authmode = psk[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    memset(psk, 0, sizeof psk);
    esp_wifi_set_mode(WIFI_MODE_STA);
    esp_wifi_set_config(WIFI_IF_STA, &wc);
    memset(&wc, 0, sizeof wc);
    esp_wifi_start();
    s_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    int yes = 1;
    setsockopt(s_sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof yes);
}

bool wifi_console_line(const char *line)
{
    if (strncmp(line, "PROV ", 5) != 0) {
        return false;
    }
    nvs_handle_t h;
    if (nvs_open("borg", NVS_READWRITE, &h) != ESP_OK) {
        printf("BORG PROV result=failed reason=nvs\n");
        return true;
    }
    if (strcmp(line + 5, "CLEAR") == 0) {
        nvs_erase_all(h);
        nvs_commit(h);
        nvs_close(h);
        printf("BORG PROV result=cleared restart=yes\n");
        vTaskDelay(pdMS_TO_TICKS(100));
        esp_restart();
    }
    const char *a = line + 5, *b = strchr(a, ' '), *c = b ? strchr(b + 1, ' ') : NULL;
    uint8_t ssid[33] = {0}, psk[65] = {0}, key[KEY_MAX];
    int ls = b ? unhex(a, (size_t)(b - a), ssid, 32) : -1;
    int lp = c ? unhex(b + 1, (size_t)(c - b - 1), psk, 64) : -1;
    int lk = c ? unhex(c + 1, strlen(c + 1), key, KEY_MAX) : -1;
    bool ok = ls > 0 && lp >= 0 && (lp == 0 || lp >= 8) && lk >= 16 &&
              memchr(ssid, 0, (size_t)ls) == NULL && memchr(psk, 0, (size_t)lp) == NULL &&
              nvs_set_str(h, "ssid", (char *)ssid) == ESP_OK && nvs_set_str(h, "psk", (char *)psk) == ESP_OK &&
              nvs_set_blob(h, "key", key, (size_t)lk) == ESP_OK && nvs_commit(h) == ESP_OK;
    nvs_close(h);
    memset(psk, 0, sizeof psk);
    memset(key, 0, sizeof key);
    printf("BORG PROV result=%s ssid_len=%d key_len=%d%s\n", ok ? "ok" : "rejected", ls, lk,
           ok ? " restart=yes" : "");
    if (ok) {
        vTaskDelay(pdMS_TO_TICKS(100));
        esp_restart();
    }
    return true;
}

void wifi_send(const char *payload)
{
    if (!s_up || s_sock < 0) {
        return;
    }
    char msg[320];
    int n = snprintf(msg, sizeof msg, "BORG/1 node=%s boot=%08lx seq=%lu %s", s_node,
                     (unsigned long)s_boot, (unsigned long)++s_seq, payload);
    if (n <= 0 || n >= (int)sizeof msg - 70) {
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
