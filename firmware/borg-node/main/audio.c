// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// USB Audio Class host for the radio's sound card (ADR-0019, #23). Uses espressif/usb_host_uac
// (Apache-2.0, components/usb_host_uac). The card runs at 48 kHz, 16 bit, mono or stereo.
// - RX: the card's capture stream (the radio's speaker) is mixed to mono and sent in 10 ms
//   R datagrams to the audio peer of the current host session. No peer: nothing is sent.
// - TX: verified T audio is queued only while PTT is keyed, and the card's playback stream
//   gets silence otherwise, so a radio with VOX is never keyed by audio alone.

#include "audio.h"

#if BORG_AUDIO
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/ringbuf.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mbedtls/md.h"
#include "usb/uac_host.h"

#include "netctl.h"
#include "wifi.h"

#define RATE 48000
#define FRAME 480                       /* 10 ms */
#define TX_RING (RATE * 2 / 5)          /* 200 ms mono S16 */

typedef struct {
    uint8_t addr, iface;
    uac_host_driver_event_t ev;
} drv_evt_t;

static QueueHandle_t s_evq;
static volatile uac_host_device_handle_t s_rx, s_tx;
static uint8_t s_rx_ch = 1, s_tx_ch = 1;
static RingbufHandle_t s_ring;
static uint32_t s_rseq;
static volatile uint32_t s_rx_frames, s_tx_frames, s_drop;

static void dev_cb(uac_host_device_handle_t h, const uac_host_device_event_t ev, void *arg)
{
    (void)arg;
    if (ev == UAC_HOST_DRIVER_EVENT_DISCONNECTED) {
        if (h == s_rx) {
            s_rx = NULL;
        }
        if (h == s_tx) {
            s_tx = NULL;
        }
        uac_host_device_close(h);
        printf("BORG AUDIO state=disconnected\n");
    }
}

static void drv_cb(uint8_t addr, uint8_t iface, const uac_host_driver_event_t ev, void *arg)
{
    (void)arg;
    drv_evt_t e = {.addr = addr, .iface = iface, .ev = ev};
    xQueueSend(s_evq, &e, 0);
}

static bool pick_alt(uac_host_device_handle_t h, uac_host_dev_alt_param_t *out)
{
    uac_host_dev_info_t info;
    if (uac_host_get_device_info(h, &info) != ESP_OK) {
        return false;
    }
    for (uint8_t alt = 1; alt <= info.iface_alt_num; alt++) {
        uac_host_dev_alt_param_t p;
        if (uac_host_get_device_alt_param(h, alt, &p) != ESP_OK || p.bit_resolution != 16 || p.channels < 1 ||
            p.channels > 2) {
            continue;
        }
        bool ok = false;
        if (p.sample_freq_type == 0) {
            ok = p.sample_freq_lower <= RATE && RATE <= p.sample_freq_upper;
        } else {
            for (int i = 0; i < p.sample_freq_type && i < UAC_FREQ_NUM_MAX; i++) {
                ok = ok || p.sample_freq[i] == RATE;
            }
        }
        if (ok) {
            *out = p;
            return true;
        }
    }
    return false;
}

static void open_stream(const drv_evt_t *e)
{
    const bool rx = e->ev == UAC_HOST_DRIVER_EVENT_RX_CONNECTED;
    const uac_host_device_config_t cfg = {
        .addr = e->addr, .iface_num = e->iface,
        .buffer_size = rx ? 19200 : 9600, .buffer_threshold = rx ? 0 : 4800,
        .callback = dev_cb,
    };
    uac_host_device_handle_t h = NULL;
    uac_host_dev_alt_param_t p;
    if (uac_host_device_open(&cfg, &h) != ESP_OK) {
        printf("BORG AUDIO state=failed dir=%s step=open\n", rx ? "rx" : "tx");
        return;
    }
    if (!pick_alt(h, &p)) {
        printf("BORG AUDIO state=failed dir=%s step=format want=48000/16\n", rx ? "rx" : "tx");
        uac_host_device_close(h);
        return;
    }
    const uac_host_stream_config_t sc = {.channels = p.channels, .bit_resolution = 16, .sample_freq = RATE};
    if (uac_host_device_start(h, &sc) != ESP_OK) {
        printf("BORG AUDIO state=failed dir=%s step=start\n", rx ? "rx" : "tx");
        uac_host_device_close(h);
        return;
    }
    if (rx) {
        s_rx_ch = p.channels;
        s_rx = h;
    } else {
        s_tx_ch = p.channels;
        uac_host_device_set_mute(h, false);
        s_tx = h;
    }
    printf("BORG AUDIO state=streaming dir=%s rate=%d bits=16 ch=%u\n", rx ? "rx" : "tx", RATE, p.channels);
}

static void ctl_task(void *arg)
{
    (void)arg;
    drv_evt_t e;
    for (;;) {
        if (xQueueReceive(s_evq, &e, portMAX_DELAY) == pdTRUE) {
            open_stream(&e);
        }
    }
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static void send_r(const int16_t *mono)
{
    struct sockaddr_in peer;
    uint32_t hboot;
    const int s = netctl_socket();
    if (s < 0 || !netctl_peer(&peer, &hboot)) {
        return;
    }
    static uint8_t pkt[20 + 2 * FRAME + 16];
    pkt[0] = 'B';
    pkt[1] = 'A';
    pkt[2] = 'R';
    pkt[3] = 1;
    put32(pkt + 4, wifi_boot());
    put32(pkt + 8, hboot);
    put32(pkt + 12, ++s_rseq);
    pkt[16] = (uint8_t)(RATE & 0xff);
    pkt[17] = (uint8_t)(RATE >> 8);
    pkt[18] = (uint8_t)(FRAME & 0xff);
    pkt[19] = (uint8_t)(FRAME >> 8);
    memcpy(pkt + 20, mono, 2 * FRAME);
    uint8_t mac[32];
    size_t kl;
    const uint8_t *k = wifi_key(&kl);
    mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), k, kl, pkt, 20 + 2 * FRAME, mac);
    memcpy(pkt + 20 + 2 * FRAME, mac, 16);
    if (sendto(s, pkt, sizeof pkt, 0, (struct sockaddr *)&peer, sizeof peer) < 0) {
        s_drop++;
    }
}

static void rx_task(void *arg)
{
    (void)arg;
    static int16_t raw[2 * FRAME], mono[FRAME];
    for (;;) {
        uac_host_device_handle_t h = s_rx;
        if (h == NULL) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        const uint32_t want = (uint32_t)FRAME * 2 * s_rx_ch;
        uint32_t got = 0, have = 0;
        while (have < want && s_rx == h) {
            if (uac_host_device_read(h, (uint8_t *)raw + have, want - have, &got, pdMS_TO_TICKS(50)) != ESP_OK) {
                got = 0;
            }
            have += got;
        }
        if (have < want) {
            continue;
        }
        for (int i = 0; i < FRAME; i++) {
            mono[i] = s_rx_ch == 2 ? (int16_t)(((int32_t)raw[2 * i] + raw[2 * i + 1]) / 2) : raw[i];
        }
        s_rx_frames++;
        send_r(mono);
    }
}

void audio_tx_pcm(const int16_t *pcm, int samples)
{
    if (s_ring == NULL || s_tx == NULL || !ptt_keyed()) {
        return;                            /* not keyed: never into the mic path */
    }
    if (xRingbufferSend(s_ring, pcm, (size_t)samples * 2, 0) != pdTRUE) {
        s_drop++;
    }
}

static void tx_task(void *arg)
{
    (void)arg;
    static int16_t mono[FRAME], out[2 * FRAME];
    bool primed = false;
    for (;;) {
        uac_host_device_handle_t h = s_tx;
        if (h == NULL) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        size_t need = sizeof mono, filled = 0;
        UBaseType_t waiting = 0;
        vRingbufferGetInfo(s_ring, NULL, NULL, NULL, NULL, &waiting);
        if (!ptt_keyed()) {
            primed = false;                /* drain: nothing old plays at the next key-up */
            size_t n;
            void *it;
            while ((it = xRingbufferReceiveUpTo(s_ring, &n, 0, need)) != NULL) {
                vRingbufferReturnItem(s_ring, it);
            }
        } else if (!primed && waiting >= 4 * sizeof mono) {
            primed = true;                 /* 40 ms of jitter buffer before playing */
        }
        if (primed) {
            while (filled < need) {
                size_t n;
                void *it = xRingbufferReceiveUpTo(s_ring, &n, 0, need - filled);
                if (it == NULL) {
                    break;
                }
                memcpy((uint8_t *)mono + filled, it, n);
                vRingbufferReturnItem(s_ring, it);
                filled += n;
            }
        }
        memset((uint8_t *)mono + filled, 0, need - filled);
        if (filled < need) {
            primed = primed && filled > 0;
        }
        const int16_t *buf = mono;
        uint32_t bytes = sizeof mono;
        if (s_tx_ch == 2) {
            for (int i = 0; i < FRAME; i++) {
                out[2 * i] = out[2 * i + 1] = mono[i];
            }
            buf = out;
            bytes = sizeof out;
        }
        /* blocks while the driver buffer is full: paces this loop at the card's 48 kHz */
        if (uac_host_device_write(h, (uint8_t *)buf, bytes, pdMS_TO_TICKS(100)) != ESP_OK) {
            vTaskDelay(pdMS_TO_TICKS(10));
        }
        s_tx_frames++;
    }
}

static void stat_task(void *arg)
{
    (void)arg;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(10000));
        if (s_rx != NULL || s_tx != NULL) {
            printf("BORG AUDIO rx_frames=%" PRIu32 " tx_frames=%" PRIu32 " drop=%" PRIu32 "\n", s_rx_frames,
                   s_tx_frames, s_drop);
        }
    }
}

bool audio_start(void)
{
    s_evq = xQueueCreate(4, sizeof(drv_evt_t));
    s_ring = xRingbufferCreate(TX_RING, RINGBUF_TYPE_BYTEBUF);
    if (s_evq == NULL || s_ring == NULL) {
        return false;
    }
    const uac_host_driver_config_t cfg = {
        .create_background_task = true, .task_priority = 5, .stack_size = 4096, .core_id = 0,
        .callback = drv_cb,
    };
    return uac_host_install(&cfg) == ESP_OK &&
           xTaskCreate(ctl_task, "uac_ctl", 4096, NULL, 4, NULL) == pdPASS &&
           xTaskCreate(rx_task, "uac_rx", 4096, NULL, 7, NULL) == pdPASS &&
           xTaskCreate(tx_task, "uac_tx", 4096, NULL, 7, NULL) == pdPASS &&
           xTaskCreate(stat_task, "uac_stat", 3072, NULL, 1, NULL) == pdPASS;
}
#endif
