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
// output (PTT_GPIO open-drain only, for PTT as above; UART1 gets no TX pin,
// so RXD_GPIO is never driven), writes no flash or eFuse. NVS is written by a PROV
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
#define PTT_TICK_MS 20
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
   routed to the PTT pin as open drain; otherwise nothing calls uart_write_bytes. */
static bool rxd_start(void)
{
    const uart_config_t cfg = {
        .baud_rate = RXD_BAUD, .data_bits = UART_DATA_8_BITS, .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1, .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    return uart_driver_install(RXD_UART, 1024, 0, 0, NULL, 0) == ESP_OK &&
           uart_param_config(RXD_UART, &cfg) == ESP_OK &&
           uart_set_pin(RXD_UART, UART_PIN_NO_CHANGE, RXD_GPIO, UART_PIN_NO_CHANGE,
                        UART_PIN_NO_CHANGE) == ESP_OK;
}

static volatile bool s_keyed;               /* mirror of keyed in ptt_task, for other tasks */
static QueueHandle_t s_netq;                 /* 'K', 'U', 'L' from the Wi-Fi control channel */

/* Clone mode (#6): the radio's data input shares BLAU with PTT. For a clone handshake the PTT
   task hands the pin to UART1 TX as open drain (idle released, the radio's pull-up holds it high;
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
    gpio_set_level(PTT_GPIO, 1);
    gpio_set_direction(PTT_GPIO, GPIO_MODE_OUTPUT_OD);   /* open drain before UART TX takes the pin */
    uart_set_pin(RXD_UART, PTT_GPIO, RXD_GPIO, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    /* not gpio_set_direction here: its gpio_output_enable routes the plain GPIO back to the pin
       (IDF v5.5 gpio.c), and UART TX would never reach BLAU. The OD bit set above survives
       esp_rom_gpio_connect_out_signal; gpio_od_enable asserts it once more. */
    gpio_od_enable(PTT_GPIO);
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

static void clone_detach(const char *why)
{
    uart_wait_tx_done(RXD_UART, pdMS_TO_TICKS(200));
    esp_rom_gpio_connect_out_signal(PTT_GPIO, SIG_GPIO_OUT_IDX, false, false);
    gpio_set_level(PTT_GPIO, 1);
    gpio_config(&s_ptt_io);
    gpio_set_level(PTT_GPIO, 1);
    gpio_pullup_dis(RXD_GPIO);
    s_clone = false;
    clone_tx_t m;
    while (xQueueReceive(s_cloneq, &m, 0) == pdTRUE) {
    }
    out("BORG CLONE state=off reason=%s tx_bytes=%" PRIu32 " rx_bytes=%" PRIu32, why, s_clone_tx, s_clone_rx);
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

static void ptt_task(void *arg)
{
    bool by_net = false;               /* the running transmission was keyed over Wi-Fi */
    int64_t clone_last = 0;
    (void)arg;
    bool keyed = false, locked = false;
    int64_t last_k = 0, since = 0;
    char line[300];
    size_t len = 0;
    for (;;) {
        uint8_t c;
        while (uart_read_bytes(CON_UART, &c, 1, 0) == 1) {
            if (c != '\n' && c != '\r') {
                if (len < sizeof line - 1) {
                    line[len++] = (char)c;
                } else {
                    len = sizeof line;            /* too long: discard until newline */
                }
                continue;
            }
            if (len >= sizeof line) {
                len = 0;
                continue;
            }
            line[len] = 0;
            len = 0;
            int64_t now = esp_timer_get_time() / 1000;
            if (strcmp(line, "PTT K") == 0) {
                if (!keyed) {
                    by_net = false;            /* serial PTT: the host plays its own audio */
                }
                ptt_key(&keyed, locked, now, &since, &last_k, "usb");
            } else if (strcmp(line, "PTT U") == 0) {
                ptt_release("host", &keyed);
                locked = false;
            } else if (strncmp(line, "PROV ", 5) == 0) {
                /* PROV writes or erases NVS and restarts: release first and stay locked,
                   so a slow flash erase never holds a keyed PTT past the watchdog (#130). */
                ptt_release("prov", &keyed);
                locked = true;
                wifi_console_line(line);   /* USB console only (N5); answered there */
            }
        }
        char nc;
        while (xQueueReceive(s_netq, &nc, 0) == pdTRUE) {
            int64_t t = esp_timer_get_time() / 1000;
            if (nc == 'K') {
                if (!keyed) {
                    by_net = true;
                    s_signal_ms = (uint32_t)t; /* the pause counts from keying */
                }
                ptt_key(&keyed, locked, t, &since, &last_k, "net");
            } else if (nc == 'U') {
                ptt_release("net", &keyed);
                locked = false;
            } else if (nc == 'R') {
                ptt_release("link", &keyed);
            } else if (nc == 'L') {
                ptt_release("lock", &keyed);
                locked = true;
            } else if (nc == 'C' && !s_clone) {
                ptt_release("clone", &keyed);
                s_clone_tx = s_clone_rx = 0;
                clone_attach();
                clone_last = t;
                out("BORG CLONE state=on idle_ms=%d rxd_level=%d", CLONE_IDLE_MS, gpio_get_level(RXD_GPIO));
            } else if (nc == 'E' && s_clone) {
                clone_detach("host");
            }
        }
        clone_tx_t cm;
        while (s_clone && xQueueReceive(s_cloneq, &cm, 0) == pdTRUE) {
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
                    vTaskDelay(pdMS_TO_TICKS(cm.gap_ms));
                }
            }
            uart_wait_tx_done(RXD_UART, pdMS_TO_TICKS(200));
            clone_last = esp_timer_get_time() / 1000;
        }
        if (s_clone && esp_timer_get_time() / 1000 - clone_last > CLONE_IDLE_MS) {
            clone_detach("idle");
        }
        int64_t now = esp_timer_get_time() / 1000;
        if (keyed && now - last_k > PTT_WATCHDOG_MS) {
            /* latched like max/nosignal (#23): a K arriving after a network gap must not key
               again; only U over the net or PTT U on USB unlocks it */
            ptt_release("watchdog", &keyed);
            locked = true;
        } else if (keyed && now - since > PTT_MAX_MS) {
            ptt_release("max", &keyed);
            locked = true;
        } else if (keyed && by_net && (uint32_t)now - s_signal_ms > PTT_NOSIGNAL_MS) {
            ptt_release("nosignal", &keyed);
            locked = true;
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
    return s_netq != NULL && s_cloneq != NULL && gpio_config(&s_ptt_io) == ESP_OK && gpio_set_level(PTT_GPIO, 1) == ESP_OK &&
           uart_driver_install(CON_UART, 256, 0, 0, NULL, 0) == ESP_OK &&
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
            out("BORG HB n=%" PRIu32 " up_ms=%" PRId64 " heap=%" PRIu32 " rxd_bytes=%" PRIu32,
                n++, now, esp_get_free_heap_size(), total);
            next_hb += HEARTBEAT_MS;
            continue;
        }
        int got = 0;
        if (rxd) {
            got = uart_read_bytes(RXD_UART, buf, sizeof buf, pdMS_TO_TICKS(next_hb - now));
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
