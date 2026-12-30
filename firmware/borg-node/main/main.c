// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// BORG node firmware (#22, #23).
//
// What it does: reports chip, flash, app and partition table once on the UART
// console, then prints one heartbeat line every 2 s. It also listens, receive
// only, on RXD_GPIO (UART1 RX, 9600 8N1: the radio's TXD on the K1 adapter,
// #6/#23) and prints every received byte as hex in BORG RXD lines.
//
// Pins come from the build profile (Kconfig BORG_PTT_GPIO / BORG_RXD_GPIO): classic
// ESP32 PTT GPIO27, RXD GPIO35; ESP32-S3 (#23) PTT GPIO17, RXD GPIO18.
//
// PTT (#30, operator decision 2026-12-26, "every press = GO"): PTT_GPIO is
// open-drain and only ever pulled LOW (keyed) or released (high-impedance).
// The host keys by sending "PTT K" lines on the console UART at least every
// PTT_WATCHDOG_MS; without one the firmware releases (host crash, cable
// pulled, process killed). "PTT U" releases at once. A key-up lasts at most
// PTT_MAX_MS; after that the PTT stays released until the host sends "PTT U".
// Boot, reset and every restart leave PTT_GPIO released.
//
// Wi-Fi (#22, stage 1, wifi.c): only when provisioned on the USB console;
// station mode, signed UDP telemetry out, nothing controlled over the network.
//
// What it never does: it initialises no Bluetooth, no Wi-Fi unless
// provisioned, reads no network socket, configures no GPIO as a push-pull
// output outside clone mode (PTT_GPIO open-drain for PTT as above; only while
// clone mode runs it is UART1 TX push-pull, from 0.7.5, ADR-0019 amendment 4;
// RXD_GPIO is never driven), writes no flash or eFuse. NVS is written by a PROV
// line on the USB console, and erased (whole partition) by PROV CLEAR or at
// boot when nvs_flash_init reports a full or newer-format partition. Integers only in the output, so a host-side
// parser needs no float handling.
#include <inttypes.h>
#include <stdio.h>

#include "esp_app_desc.h"
#include "esp_chip_info.h"
#include "esp_flash.h"
#include "esp_partition.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "driver/gpio.h"
#include "esp_rom_gpio.h"
#include "esp_private/gpio.h"   /* gpio_od_enable (#6) */
#include "soc/gpio_sig_map.h"
#include "driver/uart.h"
#include <stdarg.h>
#include <string.h>

#include "usb.h"
#include "wifi.h"
#include "netctl.h"
#include "conframe.h"
#include "audio.h"
#include "esp_ota_ops.h"
#include "freertos/queue.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#define HEARTBEAT_MS 2000
#define RXD_UART UART_NUM_1
#define RXD_GPIO CONFIG_BORG_RXD_GPIO  /* 35 classic (input-only), 18 on the S3: UART1 gets no TX pin */
#define RXD_BAUD 9600
#define RXD_CHUNK 32
#define PTT_GPIO CONFIG_BORG_PTT_GPIO  /* 27 classic, 17 on the S3 (#23) */
#define PTT_WATCHDOG_MS 1000
#define PTT_NOSIGNAL_MS 25000   /* net keying without signal; the host ends after 20 s first (#23) */
#define PTT_MAX_MS 185000      /* operator 2026-12-29 (#23): speak at least 1 min; host ends at 180 s */
#define PTT_TICK_MS 10          /* one FreeRTOS tick (100 Hz); the console poll for USB frames */
#define CON_UART UART_NUM_0

/* One BORG line: on the console and, when Wi-Fi is up, as signed UDP telemetry (#22). */
static void out(const char *fmt, ...)
{
    char line[300];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    printf("%s\n", line);
    wifi_send(line);
}

static void report_boot(void)
{
    esp_chip_info_t chip;
    esp_chip_info(&chip);
    uint32_t flash_bytes = 0;
    if (esp_flash_get_size(NULL, &flash_bytes) != ESP_OK) {
        flash_bytes = 0;
    }
    const esp_app_desc_t *app = esp_app_get_description();
    printf("BORG BOOT fw=%s idf=%s model=%d rev=%d cores=%d features=0x%08" PRIx32
           " flash=%" PRIu32 " reset=%d radio=%s gpio_out=ptt_od:%d rxd=%d@%d\n",
           app->version, app->idf_ver, (int)chip.model, (int)chip.revision, (int)chip.cores,
           chip.features, flash_bytes, (int)esp_reset_reason(), wifi_radio_on() ? "wifi" : "off", PTT_GPIO, RXD_GPIO, RXD_BAUD);
    esp_partition_iterator_t it =
        esp_partition_find(ESP_PARTITION_TYPE_ANY, ESP_PARTITION_SUBTYPE_ANY, NULL);
    for (; it != NULL; it = esp_partition_next(it)) {
        const esp_partition_t *p = esp_partition_get(it);
        printf("BORG PART name=%s type=%d subtype=%d offset=0x%" PRIx32 " size=0x%" PRIx32 "\n",
               p->label, (int)p->type, (int)p->subtype, p->address, p->size);
    }
    esp_partition_iterator_release(it);
}

/* Receive on RXD_GPIO. A TX pin exists only in clone mode (#6, clone_attach): then UART1 TX is
   routed to the PTT pin (push-pull from 0.7.5, ADR-0019 amendment 4); otherwise nothing calls
   uart_write_bytes. */
static QueueHandle_t s_rxdq;                /* UART driver events: only errors are counted (#6) */
static bool rxd_start(void)
{
    const uart_config_t cfg = {
        .baud_rate = RXD_BAUD, .data_bits = UART_DATA_8_BITS, .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1, .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    return uart_driver_install(RXD_UART, 1024, 0, 16, &s_rxdq, 0) == ESP_OK &&
           uart_param_config(RXD_UART, &cfg) == ESP_OK &&
           uart_set_pin(RXD_UART, UART_PIN_NO_CHANGE, RXD_GPIO, UART_PIN_NO_CHANGE,
                        UART_PIN_NO_CHANGE) == ESP_OK;
}

static volatile bool s_keyed;               /* mirror of keyed in ptt_task, for other tasks */
/* Which path keyed the running transmission (ADR-0019 amendment 3): one path per keying. */
enum { PATH_TEXT, PATH_NET, PATH_USB };
static volatile int s_path = PATH_TEXT;
bool ptt_audio_from_net(void) { return s_keyed && s_path == PATH_NET; }
static QueueHandle_t s_netq;                 /* 'K', 'U', 'L' from the Wi-Fi control channel */

/* Clone mode (#6): the radio's data input shares BLAU with PTT. For a clone handshake the PTT
   task hands the pin to UART1 TX, push-pull from 0.7.5 (driven high between bits, see clone_attach;
   every start bit pulls it low, see hardware/adapters/borg-k1-adapter-v1.1.md). While it runs, PTT
   is locked; after CLONE_IDLE_MS without a clone command, on cl_off or on link loss the pin goes
   back to the released PTT output. */
#define CLONE_IDLE_MS 10000
typedef struct {
    uint8_t len, gap_ms;
    uint8_t b[64];
} clone_tx_t;
static QueueHandle_t s_cloneq;
static volatile bool s_clone;
static const gpio_config_t s_ptt_io = {
    .pin_bit_mask = 1ULL << PTT_GPIO, .mode = GPIO_MODE_OUTPUT_OD,
    .pull_up_en = GPIO_PULLUP_DISABLE, .pull_down_en = GPIO_PULLDOWN_DISABLE,
    .intr_type = GPIO_INTR_DISABLE,
};

bool ptt_keyed(void) { return s_keyed; }
bool ptt_clone_active(void) { return s_clone; }

bool ptt_clone_tx(const uint8_t *b, int n, int gap_ms)
{
    if (!s_clone || s_cloneq == NULL || n < 1 || n > 64 || gap_ms < 0 || gap_ms > 50) {
        return false;
    }
    clone_tx_t m = {.len = (uint8_t)n, .gap_ms = (uint8_t)gap_ms};
    memcpy(m.b, b, (size_t)n);
    return xQueueSend(s_cloneq, &m, 0) == pdTRUE;
}

static void clone_attach(void)
{
    /* Push-pull while in clone mode (#6, 0.7.5, operator GO 2026-12-30): a USB-UART cable drives
       the radio's data input actively; open drain left the high level to the radio's pull-up
       alone. The bench line picture (0.7.4) showed clean edges, but not the voltage of the high
       level, so this is the A/B test. Allowed because BLAU idles at no more than 3.3 V (operator,
       adapter checklist step 2); high is the released state, so driving it never keys. Outside
       clone mode BLAU stays open drain and released (s_ptt_io, restored in clone_detach). */
    gpio_set_level(PTT_GPIO, 1);
    gpio_set_direction(PTT_GPIO, GPIO_MODE_OUTPUT);      /* level high first, then the UART */
    uart_set_pin(RXD_UART, PTT_GPIO, RXD_GPIO, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    /* not gpio_set_direction here: its gpio_output_enable routes the plain GPIO back to the pin
       (IDF v5.5 gpio.c), and UART TX would never reach BLAU. gpio_od_disable clears the OD bit
       once more after esp_rom_gpio_connect_out_signal. */
    gpio_od_disable(PTT_GPIO);
    gpio_input_enable(PTT_GPIO);   /* only so the edge trace can read the pad (#246); no output change */
    /* RX pull-up only in clone mode (#6, 0.6.13): uart_set_pin enables none while awake (IDF v5.5
       uart.c), and with BLAU bridged to BRAUN for a loop test nothing else holds the line high.
       With the radio attached its TXD drives BRAUN; the weak pull-up changes nothing there. */
    gpio_pullup_en(RXD_GPIO);
    uart_flush_input(RXD_UART);
    s_clone = true;
}

/* Bytes of the current clone session (#6): tx = accepted by the UART driver (not proof they reached
   the pin), rx = received; one writer each, 32-bit; reported when clone mode ends. */
static volatile uint32_t s_clone_tx, s_clone_rx;
/* UART receive errors of the current clone session (#6, 0.7.3): frame = framing errors, brk =
   breaks (line low longer than a frame), ovf = FIFO or buffer overflow. Written by the main loop. */
static volatile uint32_t s_clone_frame, s_clone_brk, s_clone_ovf;

/* Edge trace of a clone handshake (#246, 0.7.6; replaces the 0.7.4 line picture, whose busy wait
   saw only 1.25 ms of the first byte). From the first cl_tx burst of a clone session, a GPIO
   interrupt on either edge of BLAU (PTT_GPIO, the UART TX pad) and BRAUN (RXD_GPIO) stores the time
   in microseconds and the new level, for EDGE_WINDOW_US: all seven request bytes with their gaps
   and the one-second answer window. Nothing is printed while it records; afterwards one start line
   and the edges in lines of up to EDGE_PER_LINE:
     BORG CLONE edges n=<edges> ovf=<0|1> window_us=<us> blau0=<level> braun0=<level>
     BORG CLONE edges part=<i>/<parts> d=<c><dt>,...
   with c = B/b (BLAU to 1/0) or R/r (BRAUN to 1/0) and dt the microseconds since the previous edge
   (the first since the start). tools/clone_trace.py decodes it as UART 8N1. The pads are only read:
   no pull, no output change; the interrupt is off outside the window. */
#define EDGE_MAX 1024
#define EDGE_WINDOW_US 1500000
#define EDGE_PER_LINE 32
static uint32_t s_edge_t[EDGE_MAX];
static uint8_t s_edge_v[EDGE_MAX];          /* bit 1: BRAUN (else BLAU), bit 0: level after the edge */
static volatile int s_edge_n;
static volatile bool s_edge_on, s_edge_ovf, s_edge_done;
static int64_t s_edge_t0;
static int s_edge_b0, s_edge_r0;
static bool s_isr_ok;

static void edge_isr(void *arg)
{
    if (!s_edge_on) {
        return;
    }
    const int n = s_edge_n;
    if (n >= EDGE_MAX) {
        s_edge_ovf = true;
        return;
    }
    const gpio_num_t pin = (gpio_num_t)(intptr_t)arg;
    s_edge_t[n] = (uint32_t)(esp_timer_get_time() - s_edge_t0);
    s_edge_v[n] = (uint8_t)((pin == RXD_GPIO ? 2 : 0) | (gpio_get_level(pin) & 1));
    s_edge_n = n + 1;
}

static void edge_arm(void)
{
    if (!s_isr_ok || s_edge_on || s_edge_done) {
        return;                               /* one trace per clone session */
    }
    s_edge_n = 0;
    s_edge_ovf = false;
    s_edge_b0 = gpio_get_level(PTT_GPIO);
    s_edge_r0 = gpio_get_level(RXD_GPIO);
    s_edge_t0 = esp_timer_get_time();
    gpio_set_intr_type(PTT_GPIO, GPIO_INTR_ANYEDGE);
    gpio_set_intr_type(RXD_GPIO, GPIO_INTR_ANYEDGE);
    gpio_isr_handler_add(PTT_GPIO, edge_isr, (void *)(intptr_t)PTT_GPIO);
    gpio_isr_handler_add(RXD_GPIO, edge_isr, (void *)(intptr_t)RXD_GPIO);
    s_edge_on = true;
    gpio_intr_enable(PTT_GPIO);
    gpio_intr_enable(RXD_GPIO);
}

static void edge_dump(void)
{
    if (!s_edge_on) {
        return;
    }
    gpio_intr_disable(PTT_GPIO);
    gpio_intr_disable(RXD_GPIO);
    s_edge_on = false;
    gpio_isr_handler_remove(PTT_GPIO);
    gpio_isr_handler_remove(RXD_GPIO);
    gpio_set_intr_type(PTT_GPIO, GPIO_INTR_DISABLE);
    gpio_set_intr_type(RXD_GPIO, GPIO_INTR_DISABLE);
    s_edge_done = true;
    const int n = s_edge_n;
    const int parts = (n + EDGE_PER_LINE - 1) / EDGE_PER_LINE;
    out("BORG CLONE edges n=%d ovf=%d window_us=%d blau0=%d braun0=%d", n, s_edge_ovf ? 1 : 0,
        EDGE_WINDOW_US, s_edge_b0, s_edge_r0);
    uint32_t prev = 0;
    for (int p = 0; p < parts; p++) {
        char line[280];
        int k = snprintf(line, sizeof line, "BORG CLONE edges part=%d/%d d=", p + 1, parts);
        for (int i = p * EDGE_PER_LINE; i < n && i < (p + 1) * EDGE_PER_LINE && k < (int)sizeof line - 16; i++) {
            const char c = (s_edge_v[i] & 2) ? ((s_edge_v[i] & 1) ? 'R' : 'r') : ((s_edge_v[i] & 1) ? 'B' : 'b');
            k += snprintf(line + k, sizeof line - (size_t)k, "%s%c%" PRIu32, i % EDGE_PER_LINE ? "," : "", c,
                          s_edge_t[i] - prev);
            prev = s_edge_t[i];
        }
        out("%s", line);
        vTaskDelay(pdMS_TO_TICKS(5));         /* do not flood the Wi-Fi telemetry queue */
    }
}

static void clone_detach(const char *why)
{
    uart_wait_tx_done(RXD_UART, pdMS_TO_TICKS(200));
    edge_dump();                              /* a trace cut short by the end of clone mode */
    esp_rom_gpio_connect_out_signal(PTT_GPIO, SIG_GPIO_OUT_IDX, false, false);
    gpio_set_level(PTT_GPIO, 1);
    gpio_config(&s_ptt_io);
    gpio_set_level(PTT_GPIO, 1);
    gpio_pullup_dis(RXD_GPIO);
    s_clone = false;
    clone_tx_t m;
    while (xQueueReceive(s_cloneq, &m, 0) == pdTRUE) {
    }
    out("BORG CLONE state=off reason=%s tx_bytes=%" PRIu32 " rx_bytes=%" PRIu32 " frame_err=%" PRIu32
        " brk=%" PRIu32 " ovf=%" PRIu32, why, s_clone_tx, s_clone_rx, s_clone_frame, s_clone_brk, s_clone_ovf);
}

/* Last T audio with a signal, written by the netctl task, read by the PTT task: 32-bit, so the
   access is atomic on Xtensa; compared by unsigned difference (wraps after 49 days). */
static volatile uint32_t s_signal_ms;
void ptt_signal(void) { s_signal_ms = (uint32_t)(esp_timer_get_time() / 1000); }

void ptt_net(char cmd)
{
    if (s_netq != NULL) {
        /* keying never waits (a lost K only lets the watchdog release); a release waits briefly */
        xQueueSend(s_netq, &cmd, cmd == 'K' ? 0 : pdMS_TO_TICKS(20));
    }
}

static void ptt_release(const char *why, bool *keyed)
{
    gpio_set_level(PTT_GPIO, 1);              /* open-drain high = high-impedance */
    if (*keyed) {
        out("BORG PTT off reason=%s up_ms=%" PRId64, why, esp_timer_get_time() / 1000);
    }
    *keyed = false;
    s_keyed = false;
}

static void ptt_key(bool *keyed, bool locked, int64_t now, int64_t *since, int64_t *last_k, const char *src)
{
    if (!*keyed && !locked && !s_clone) {
        gpio_set_level(PTT_GPIO, 0);
        *keyed = true;
        s_keyed = true;
        *since = now;
        out("BORG PTT on up_ms=%" PRId64 " src=%s", now, src);
    }
    *last_k = now;
}

/* State of the PTT task that the console reader's handler works on (same task, no lock). */
typedef struct {
    bool keyed, locked;
    int64_t last_k, since;
    cf_seqgate gate;
    int16_t prev;                      /* last 16 kHz sample, for the upsampler */
    uint32_t usb_samples, usb_frames;
    bool usb_tx;                       /* a transmission keyed over USB frames is running or just ended */
    uint32_t k_crc, k_bad, k_cutf, k_dups, k_late;   /* counters at its keying, for the report */
} ptt_state;

/* One line after each transmission keyed over USB frames (bench evidence for #23): what reached
   the sound card and what the reader and the seq rule dropped during it. */
static void usb_report(ptt_state *p, const cf_reader *r)
{
    out("BORG USBA frames=%" PRIu32 " samples=%" PRIu32 " crc_err=%" PRIu32 " bad=%" PRIu32
        " cut=%" PRIu32 " dups=%" PRIu32 " late=%" PRIu32,
        p->usb_frames, p->usb_samples, r->crc_err - p->k_crc, r->bad_frame - p->k_bad,
        r->cut_frame - p->k_cutf, p->gate.dups - p->k_dups, p->gate.late - p->k_late);
    p->usb_tx = false;
    p->usb_frames = p->usb_samples = 0;
}

static void con_line(ptt_state *p, const char *line, int64_t now)
{
    if (strcmp(line, "PTT K") == 0) {
        if (p->keyed && s_path != PATH_TEXT) {
            return;                        /* keyed over Wi-Fi or USB frames: one path per keying */
        }
        if (!p->keyed) {
            s_path = PATH_TEXT;            /* serial PTT: the host plays its own audio */
        }
        ptt_key(&p->keyed, p->locked, now, &p->since, &p->last_k, "usb");
    } else if (strcmp(line, "PTT U") == 0) {
        ptt_release("host", &p->keyed);
        p->locked = false;
        cf_seq_reset(&p->gate);
    } else if (strncmp(line, "PROV ", 5) == 0) {
        /* PROV writes or erases NVS and restarts: release first and stay locked,
           so a slow flash erase never holds a keyed PTT past the watchdog (#130). */
        ptt_release("prov", &p->keyed);
        p->locked = true;
        wifi_console_line(line);   /* USB console only (N5); answered there */
    }
}

/* Every text line and good frame from the console (ADR-0019 amendment 3). */
static void con_event(void *ctx, const cf_reader *r)
{
    /* a K frame that keys snapshots the reader's counters (see usb_report) */
    ptt_state *p = ctx;
    int64_t now = esp_timer_get_time() / 1000;
    if (r->type == 0) {
        con_line(p, r->line, now);
        return;
    }
    if (r->type == 'U') {                  /* a release works on every path, whatever its seq */
        ptt_release("host", &p->keyed);
        p->locked = false;
        cf_seq_reset(&p->gate);
        p->prev = 0;
        return;
    }
    if (!cf_seq_accept(&p->gate, r->seq)) {
        return;                            /* duplicate or late, counted in the gate */
    }
    if (r->type == 'K') {
        if (p->keyed && s_path != PATH_USB) {
            return;                        /* keyed over another path: one path per keying */
        }
        bool was = p->keyed;
        if (!p->keyed) {
            s_path = PATH_USB;
            s_signal_ms = (uint32_t)now;   /* the pause counts from keying */
        }
        ptt_key(&p->keyed, p->locked, now, &p->since, &p->last_k, "usbf");
        if (!was && p->keyed) {
            p->usb_tx = true;
            p->usb_frames = p->usb_samples = 0;
            p->k_crc = r->crc_err;
            p->k_bad = r->bad_frame;
            p->k_cutf = r->cut_frame;
            p->k_dups = p->gate.dups;
            p->k_late = p->gate.late;
        }
    } else if (r->type == 'T' && p->keyed && s_path == PATH_USB) {
        static int16_t up[3 * CF_MAX_SAMPLES];
        for (int i = 0; i < r->samples; i++) {
            if (r->pcm[i] >= SIGNAL_MIN || r->pcm[i] <= -SIGNAL_MIN) {
                ptt_signal();
                break;
            }
        }
        cf_upsample3(r->pcm, r->samples, &p->prev, up);
        audio_tx_pcm(up, 3 * r->samples);  /* plays only while keyed (audio.c) */
        p->usb_samples += r->samples;
        p->usb_frames++;
    }
}

static void ptt_task(void *arg)
{
    int64_t clone_last = 0;
    (void)arg;
    static ptt_state st;
    static cf_reader rd;
    cf_init(&rd, con_event, &st);
    for (;;) {
        static uint8_t rb[512];
        int got, polled = 0;
        while ((got = uart_read_bytes(CON_UART, rb, sizeof rb, 0)) > 0) {
            cf_feed(&rd, rb, got, esp_timer_get_time() / 1000);
            polled += got;
        }
        if (polled == 0) {
            cf_idle(&rd, esp_timer_get_time() / 1000);   /* a quiet poll: cut a broken frame */
        }
        char nc;
        while (xQueueReceive(s_netq, &nc, 0) == pdTRUE) {
            int64_t t = esp_timer_get_time() / 1000;
            if (nc == 'K') {
                if (st.keyed && s_path == PATH_USB) {
                    continue;                  /* keyed over USB frames: one path per keying */
                }
                if (!st.keyed) {
                    s_path = PATH_NET;
                    s_signal_ms = (uint32_t)t; /* the pause counts from keying */
                }
                ptt_key(&st.keyed, st.locked, t, &st.since, &st.last_k, "net");
            } else if (nc == 'U') {
                ptt_release("net", &st.keyed);
                st.locked = false;
            } else if (nc == 'R') {
                ptt_release("link", &st.keyed);
            } else if (nc == 'L') {
                ptt_release("lock", &st.keyed);
                st.locked = true;
            } else if (nc == 'C' && !s_clone) {
                ptt_release("clone", &st.keyed);
                s_clone_tx = s_clone_rx = 0;
                s_clone_frame = s_clone_brk = s_clone_ovf = 0;
                s_edge_done = false;
                clone_attach();
                clone_last = t;
                uint32_t baud = 0;
                uart_get_baudrate(RXD_UART, &baud);
                out("BORG CLONE state=on idle_ms=%d rxd_level=%d baud=%" PRIu32, CLONE_IDLE_MS,
                    gpio_get_level(RXD_GPIO), baud);
            } else if (nc == 'E' && s_clone) {
                clone_detach("host");
            }
        }
        clone_tx_t cm;
        while (s_clone && xQueueReceive(s_cloneq, &cm, 0) == pdTRUE) {
            edge_arm();                       /* from the first burst of the session on */
            if (cm.gap_ms == 0) {
                int w = uart_write_bytes(RXD_UART, cm.b, cm.len);
                if (w > 0) {
                    s_clone_tx += (uint32_t)w;
                }
            } else {
                for (int i = 0; i < cm.len; i++) {
                    if (uart_write_bytes(RXD_UART, &cm.b[i], 1) == 1) {
                        s_clone_tx++;
                    }
                    uart_wait_tx_done(RXD_UART, pdMS_TO_TICKS(20));
                    /* at least gap_ms like CHIRP's time.sleep(0.01) (#246): one tick of a 100 Hz
                       FreeRTOS waits only until the next tick, 0-10 ms; one tick more makes it
                       gap_ms to gap_ms + one tick */
                    vTaskDelay(pdMS_TO_TICKS(cm.gap_ms) + 1);
                }
            }
            uart_wait_tx_done(RXD_UART, pdMS_TO_TICKS(200));
            clone_last = esp_timer_get_time() / 1000;
        }
        if (s_edge_on && esp_timer_get_time() - s_edge_t0 > EDGE_WINDOW_US) {
            edge_dump();
        }
        if (s_clone && esp_timer_get_time() / 1000 - clone_last > CLONE_IDLE_MS) {
            clone_detach("idle");
        }
        int64_t now = esp_timer_get_time() / 1000;
        if (st.keyed && now - st.last_k > PTT_WATCHDOG_MS) {
            /* latched like max/nosignal (#23): a K arriving after a network gap must not key
               again; only U over the net or PTT U on USB unlocks it */
            ptt_release("watchdog", &st.keyed);
            st.locked = true;
        } else if (st.keyed && now - st.since > PTT_MAX_MS) {
            ptt_release("max", &st.keyed);
            st.locked = true;
        } else if (st.keyed && s_path != PATH_TEXT && (uint32_t)now - s_signal_ms > PTT_NOSIGNAL_MS) {
            ptt_release("nosignal", &st.keyed);
            st.locked = true;
        }
        if (!st.keyed) {
            if (st.usb_tx) {
                usb_report(&st, &rd);          /* after any release: U, watchdog, max, nosignal, link */
            }
            cf_seq_reset(&st.gate);            /* every release is a reset point for seq */
            st.prev = 0;
        }
        vTaskDelay(pdMS_TO_TICKS(PTT_TICK_MS));
    }
}

static bool ptt_start(void)
{
    /* Level first, then the mode: the PTT pin never drives, it is released from the start. */
    gpio_set_level(PTT_GPIO, 1);
    s_netq = xQueueCreate(16, 1);
    s_cloneq = xQueueCreate(4, sizeof(clone_tx_t));
    /* GPIO interrupt service for the clone edge trace (#246); no handler is added before a trace.
       Another component may have installed it already. */
    const esp_err_t isr = gpio_install_isr_service(0);
    s_isr_ok = isr == ESP_OK || isr == ESP_ERR_INVALID_STATE;
    return s_netq != NULL && s_cloneq != NULL && gpio_config(&s_ptt_io) == ESP_OK && gpio_set_level(PTT_GPIO, 1) == ESP_OK &&
           uart_driver_install(CON_UART, 8192, 0, 0, NULL, 0) == ESP_OK &&   /* about 85 ms of frames */
           xTaskCreate(ptt_task, "ptt", 6144, NULL, 10, NULL) == pdPASS;
}

void app_main(void)
{
    wifi_start();
    report_boot();
    printf("BORG PTT state=%s watchdog_ms=%d max_ms=%d\n", ptt_start() ? "released" : "failed",
           PTT_WATCHDOG_MS, PTT_MAX_MS);
    const bool rxd = rxd_start();
    printf("BORG RXD state=%s\n", rxd ? "listening" : "failed");
#if CONFIG_BORG_USB_HOST
    const bool usb = usb_enum_start();
    printf("BORG USB state=%s mode=%s\n", usb ? "host" : "failed", BORG_AUDIO ? "uac" : "enumerate_only");
    if (usb && BORG_AUDIO) {
        printf("BORG AUDIO state=%s\n", audio_start() ? "waiting" : "failed");
    }
#else
    printf("BORG USB state=off\n");
#endif
    uint8_t buf[RXD_CHUNK];
    uint32_t total = 0;
    int64_t next_hb = esp_timer_get_time() / 1000;
    bool checked = false;
    int64_t up_since = -1;
    for (uint32_t n = 1;;) {
        int64_t now = esp_timer_get_time() / 1000;
        if (!wifi_up() || netctl_socket() < 0) {
            up_since = -1;
        } else if (up_since < 0) {
            up_since = now;
        }
        if (!checked && up_since >= 0 && now - up_since > 30000) {
            /* OTA rollback (ADR-0019): a new image counts only after 30 s without a break with
               Wi-Fi up and the control channel listening; a reset before that boots the old image. */
            checked = true;
            esp_ota_img_states_t st;
            if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK &&
                st == ESP_OTA_IMG_PENDING_VERIFY) {
                esp_ota_mark_app_valid_cancel_rollback();
                out("BORG OTA state=valid");
            }
        }
        if (now >= next_hb) {
            /* aud: sound-card streams (r capture, t playback, - none), afr RX frames, are stall
               reopens (#23). The connect line comes before Wi-Fi is up and is lost to the host;
               the heartbeat shows the state every 2 s. */
            const unsigned as = audio_streams();
            out("BORG HB n=%" PRIu32 " up_ms=%" PRId64 " heap=%" PRIu32 " rxd_bytes=%" PRIu32 " aud=%s%s%s afr=%lu are=%lu",
                n++, now, esp_get_free_heap_size(), total, (as & 1) ? "r" : "", (as & 2) ? "t" : "",
                as ? "" : "-", audio_rx_frames(), audio_reopens());
            next_hb += HEARTBEAT_MS;
            continue;
        }
        int got = 0;
        if (rxd) {
            /* Wait for the first byte only, then take what is buffered (#6, 0.7.3): a read of
               sizeof buf waits for 32 bytes or the heartbeat, which held a one-byte clone ACK back
               for up to HEARTBEAT_MS, longer than the host waits for it. */
            const int64_t wait_ms = ptt_clone_active() ? 20 : next_hb - now;
            got = uart_read_bytes(RXD_UART, buf, 1, pdMS_TO_TICKS(wait_ms));
            size_t avail = 0;
            if (got == 1 && uart_get_buffered_data_len(RXD_UART, &avail) == ESP_OK && avail > 0) {
                if (avail > sizeof buf - 1) {
                    avail = sizeof buf - 1;
                }
                int more = uart_read_bytes(RXD_UART, buf + 1, avail, 0);
                if (more > 0) {
                    got += more;
                }
            }
            uart_event_t ev;
            while (s_rxdq != NULL && xQueueReceive(s_rxdq, &ev, 0) == pdTRUE) {
                if (!ptt_clone_active()) {
                    continue;
                }
                if (ev.type == UART_FRAME_ERR) {
                    s_clone_frame++;
                } else if (ev.type == UART_BREAK) {
                    s_clone_brk++;
                } else if (ev.type == UART_FIFO_OVF || ev.type == UART_BUFFER_FULL) {
                    s_clone_ovf++;
                }
            }
        } else {
            vTaskDelay(pdMS_TO_TICKS(next_hb - now));
        }
        if (got > 0) {
            total += (uint32_t)got;
            /* One printf per line, so a PTT line from the other task cannot land inside it. */
            char hex[2 * RXD_CHUNK + 1];
            for (int i = 0; i < got; i++) {
                snprintf(hex + 2 * i, 3, "%02x", buf[i]);
            }
            hex[2 * got] = 0;
            if (ptt_clone_active()) {
                s_clone_rx += (uint32_t)got;
                netctl_clone_rx(buf, got);         /* unicast to the session host, signed (#6) */
            } else {
                out("BORG RXD up_ms=%" PRId64 " len=%d hex=%s", esp_timer_get_time() / 1000, got, hex);
            }
        }
    }
}

#if !BORG_AUDIO
void audio_tx_pcm(const int16_t *pcm, int samples)
{
    (void)pcm;
    (void)samples;                     /* no USB audio in this build: T audio is dropped */
}
#endif
