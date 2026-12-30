// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// USB Audio Class host for the radio's sound card (ADR-0019, #23). Uses espressif/usb_host_uac
// (Apache-2.0, components/usb_host_uac). The card runs at 48 kHz, 16 bit, mono or stereo.
// - RX: the card's capture stream (the radio's speaker) is mixed to mono and sent in 10 ms
//   R datagrams to the audio peer of the current host session. No peer: nothing is sent.
// - TX: verified T audio is queued only while PTT is keyed. The card's playback stream is
//   suspended (alt setting 0, driver buffer and endpoint flushed) whenever PTT is not keyed and
//   resumed only at key-up, so no audio reaches the mic of a released radio (VOX).

#include "audio.h"

#if BORG_AUDIO
#include <inttypes.h>
#include <stdarg.h>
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
#define PTT_POLL_MS 5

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
/* BORG diagnostics in components/usb_host_uac/uac_host.c: non-atomic, read without a lock (diagnostics only). */
extern volatile uint32_t borg_uac_rx_xfers, borg_uac_rx_pkts, borg_uac_rx_bad, borg_uac_rx_bytes, borg_uac_rx_ovf,
    borg_uac_rx_err;

/* State lines on the console and as signed Wi-Fi telemetry (#23): up to 0.7.6 they went to the
   console only, so a lost sound card was invisible to the host ("no audio from ..."). */
static void aout(const char *fmt, ...)
{
    char line[160];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    printf("%s\n", line);
    wifi_send(line);
}

/* RX stall recovery (#23, bench 30.12.2026): twice the capture stream stopped after the K1 wiring
   was changed, without a disconnect event, and only a reboot brought it back. When an open RX
   stream delivers no frame for RX_STALL_MS, the stream is closed and opened again from the
   driver event that opened it; at most once per RX_RETRY_MS. Playback is not touched: TX audio
   only plays while keyed, and a reopened TX stream would start suspended anyway. */
#define RX_STALL_MS 3000
#define RX_RETRY_MS 10000
static drv_evt_t s_rx_evt;
static volatile bool s_rx_evt_ok;
static volatile uint32_t s_rx_reopen;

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
        aout("BORG AUDIO state=disconnected");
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
        .buffer_size = rx ? 19200 : 3840, .buffer_threshold = rx ? 0 : 1920,
        .callback = dev_cb,
    };
    uac_host_device_handle_t h = NULL;
    uac_host_dev_alt_param_t p;
    if (uac_host_device_open(&cfg, &h) != ESP_OK) {
        aout("BORG AUDIO state=failed dir=%s step=open", rx ? "rx" : "tx");
        return;
    }
    if (!pick_alt(h, &p)) {
        aout("BORG AUDIO state=failed dir=%s step=format want=48000/16", rx ? "rx" : "tx");
        uac_host_device_close(h);
        return;
    }
    const uac_host_stream_config_t sc = {.channels = p.channels, .bit_resolution = 16, .sample_freq = RATE};
    if (uac_host_device_start(h, &sc) != ESP_OK) {
        aout("BORG AUDIO state=failed dir=%s step=start", rx ? "rx" : "tx");
        uac_host_device_close(h);
        return;
    }
    if (rx) {
        s_rx_ch = p.channels;
        s_rx_evt = *e;                     /* for a reopen after a stall */
        s_rx_evt_ok = true;
        s_rx = h;
    } else {
        s_tx_ch = p.channels;
        uac_host_device_set_mute(h, false);
        uac_host_device_suspend(h);        /* playback only while keyed (tx_task) */
        s_tx = h;
    }
    aout("BORG AUDIO state=streaming dir=%s rate=%d bits=16 ch=%u reopen=%" PRIu32, rx ? "rx" : "tx", RATE,
         p.channels, s_rx_reopen);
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
    uint32_t snonce;
    const int s = netctl_socket();
    if (s < 0 || !netctl_peer(&peer, &snonce)) {
        return;
    }
    static uint8_t pkt[20 + 2 * FRAME + 16];
    pkt[0] = 'B';
    pkt[1] = 'A';
    pkt[2] = 'R';
    pkt[3] = 1;
    put32(pkt + 4, wifi_boot());
    put32(pkt + 8, snonce);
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

static void drain(void)
{
    size_t n;
    void *it;
    while ((it = xRingbufferReceiveUpTo(s_ring, &n, 0, TX_RING)) != NULL) {
        vRingbufferReturnItem(s_ring, it);
    }
}

static void tx_task(void *arg)
{
    (void)arg;
    static int16_t mono[FRAME], out[2 * FRAME];
    bool playing = false, primed = false;
    uac_host_device_handle_t was = NULL;
    for (;;) {
        uac_host_device_handle_t h = s_tx;
        if (h != was) {
            playing = false;               /* a newly opened stream starts suspended */
            was = h;
        }
        if (h == NULL || !ptt_keyed()) {
            if (playing && h != NULL) {
                uac_host_device_suspend(h);   /* flushes driver ring buffer and endpoint */
            }
            playing = primed = false;
            drain();                       /* nothing old plays at the next key-up */
            vTaskDelay(pdMS_TO_TICKS(PTT_POLL_MS));
            continue;
        }
        if (!playing) {
            if (uac_host_device_resume(h) != ESP_OK) {
                vTaskDelay(pdMS_TO_TICKS(PTT_POLL_MS));
                continue;
            }
            playing = true;
        }
        size_t need = sizeof mono, filled = 0;
        UBaseType_t waiting = 0;
        vRingbufferGetInfo(s_ring, NULL, NULL, NULL, NULL, &waiting);
        if (!primed && waiting >= 4 * sizeof mono) {
            primed = true;                 /* 40 ms of jitter buffer before playing */
        }
        while (primed && filled < need) {
            size_t n;
            void *it = xRingbufferReceiveUpTo(s_ring, &n, 0, need - filled);
            if (it == NULL) {
                primed = false;            /* underrun: build the jitter buffer again */
                break;
            }
            memcpy((uint8_t *)mono + filled, it, n);
            vRingbufferReturnItem(s_ring, it);
            filled += n;
        }
        memset((uint8_t *)mono + filled, 0, need - filled);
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

static void rx_reopen(uint32_t frames)
{
    uac_host_device_handle_t h = s_rx;
    if (h == NULL || !s_rx_evt_ok) {
        return;
    }
    s_rx_reopen++;
    aout("BORG AUDIO state=stalled dir=rx ms=%d frames=%" PRIu32 " reopen=%" PRIu32, RX_STALL_MS, frames,
         s_rx_reopen);
    s_rx = NULL;                           /* rx_task leaves its read loop within 50 ms */
    vTaskDelay(pdMS_TO_TICKS(200));
    uac_host_device_close(h);
    drv_evt_t e = s_rx_evt;
    xQueueSend(s_evq, &e, 0);              /* ctl_task opens it again, as at connect */
}

static void stat_task(void *arg)
{
    (void)arg;
    uint32_t last = s_rx_frames, n = 0;
    int64_t moved = esp_timer_get_time() / 1000, retried = 0;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(500));
        const int64_t now = esp_timer_get_time() / 1000;
        const uint32_t f = s_rx_frames;
        if (s_rx == NULL || f != last) {
            last = f;
            moved = now;                   /* frames flow, or no stream to watch */
        } else if (now - moved >= RX_STALL_MS && now - retried >= RX_RETRY_MS) {
            retried = now;
            moved = now;
            rx_reopen(f);
        }
        if (++n % 20 == 0 && (s_rx != NULL || s_tx != NULL)) {     /* every 10 s, console only */
            printf("BORG AUDIO rx_frames=%" PRIu32 " tx_frames=%" PRIu32 " drop=%" PRIu32 "\n", s_rx_frames,
                   s_tx_frames, s_drop);
            printf("BORG UACDIAG xfers=%" PRIu32 " pkts=%" PRIu32 " bad=%" PRIu32 " bytes=%" PRIu32 " ovf=%" PRIu32
                   " err=%" PRIu32 "\n",
                   borg_uac_rx_xfers, borg_uac_rx_pkts, borg_uac_rx_bad, borg_uac_rx_bytes, borg_uac_rx_ovf,
                   borg_uac_rx_err);
        }
    }
}

unsigned audio_streams(void)
{
    return (s_rx != NULL ? 1u : 0u) | (s_tx != NULL ? 2u : 0u);
}

unsigned long audio_rx_frames(void)
{
    return s_rx_frames;
}

unsigned long audio_reopens(void)
{
    return s_rx_reopen;
}

bool audio_start(void)
{
    s_evq = xQueueCreate(4, sizeof(drv_evt_t));
    s_ring = xRingbufferCreate(TX_RING, RINGBUF_TYPE_BYTEBUF);
    if (s_evq == NULL || s_ring == NULL) {
        return false;
    }
    const uac_host_driver_config_t cfg = {
        /* Bench 2026-12-29 (#23, UACDIAG): on core 0 at priority 5, behind Wi-Fi, each ISOC transfer was
           resubmitted too late and missed its frame slot: 140 of 1000 packets/s. Core 1, priority 9
           (still below the keying task, 10). */
        .create_background_task = true, .task_priority = 9, .stack_size = 4096, .core_id = 1,
        .callback = drv_cb,
    };
    return uac_host_install(&cfg) == ESP_OK &&
           xTaskCreate(ctl_task, "uac_ctl", 4096, NULL, 4, NULL) == pdPASS &&
           xTaskCreate(rx_task, "uac_rx", 4096, NULL, 7, NULL) == pdPASS &&
           xTaskCreate(tx_task, "uac_tx", 4096, NULL, 7, NULL) == pdPASS &&
           xTaskCreate(stat_task, "uac_stat", 3072, NULL, 1, NULL) == pdPASS;
}
#endif
