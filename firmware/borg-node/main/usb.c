// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// USB host enumeration on the native USB port of the ESP32-S3 (#23, stage A software).
//
// What it does: installs the ESP-IDF USB Host Library and one client. When a device is
// enumerated it opens it, prints its device descriptor and the interfaces and endpoints
// of the active configuration as BORG USB lines on the console, and closes it again.
// That is all: no interface is claimed, no transfer is submitted, no audio is streamed,
// no class driver runs. Serial number strings are never printed (they identify a unit).
//
// Power: the S3 does not switch VBUS. Whether the sound card gets 5 V depends on the
// board's solder bridges and the supply, which stay the operator's hardware gate (#23);
// "root port power" in the host library is the port state, not a supply switch.
#include "usb.h"

#include "sdkconfig.h"

#if CONFIG_BORG_USB_HOST
#include <inttypes.h>
#include <stdio.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "usb/usb_host.h"

#define USB_DESC_INTERFACE 0x04
#define USB_DESC_ENDPOINT 0x05

static usb_host_client_handle_t s_client;
static volatile uint8_t s_new_addr;        // 0 = none pending (address 0 is never assigned)

static void client_cb(const usb_host_client_event_msg_t *msg, void *arg)
{
    (void)arg;
    if (msg->event == USB_HOST_CLIENT_EVENT_NEW_DEV) {
        s_new_addr = msg->new_dev.address;
    } else if (msg->event == USB_HOST_CLIENT_EVENT_DEV_GONE) {
        printf("BORG USB gone\n");
    }
}

static void report(uint8_t addr)
{
    usb_device_handle_t dev;
    if (usb_host_device_open(s_client, addr, &dev) != ESP_OK) {
        printf("BORG USB dev addr=%d state=open_failed\n", addr);
        return;
    }
    usb_device_info_t info;
    const usb_device_desc_t *d = NULL;
    const usb_config_desc_t *c = NULL;
    if (usb_host_device_info(dev, &info) == ESP_OK &&
        usb_host_get_device_descriptor(dev, &d) == ESP_OK && d != NULL) {
        printf("BORG USB dev addr=%d speed=%d vid=0x%04x pid=0x%04x bcd=0x%04x class=%d "
               "configs=%d mps0=%d\n", addr, (int)info.speed, d->idVendor, d->idProduct,
               d->bcdUSB, d->bDeviceClass, d->bNumConfigurations, info.bMaxPacketSize0);
    }
    if (usb_host_get_active_config_descriptor(dev, &c) == ESP_OK && c != NULL) {
        printf("BORG USB cfg value=%d interfaces=%d attr=0x%02x max_ma=%d total=%d\n",
               c->bConfigurationValue, c->bNumInterfaces, c->bmAttributes,
               2 * c->bMaxPower, c->wTotalLength);
        // Walk the raw configuration descriptor: interfaces (with alternate settings) and
        // their endpoints. Bounded by wTotalLength; a zero length stops the walk.
        const uint8_t *p = (const uint8_t *)c;
        int off = c->bLength, iface = -1;
        while (off + 2 <= c->wTotalLength && p[off] >= 2 && off + p[off] <= c->wTotalLength) {
            const uint8_t *x = p + off;
            if (x[1] == USB_DESC_INTERFACE && x[0] >= 9) {
                iface = x[2];
                printf("BORG USB if num=%d alt=%d class=%d sub=%d proto=%d eps=%d\n",
                       x[2], x[3], x[5], x[6], x[7], x[4]);
            } else if (x[1] == USB_DESC_ENDPOINT && x[0] >= 7) {
                printf("BORG USB ep if=%d addr=0x%02x attr=0x%02x mps=%d interval=%d\n",
                       iface, x[2], x[3], x[4] | (x[5] << 8), x[6]);
            }
            off += x[0];
        }
    }
    usb_host_device_close(s_client, dev);
}

static void lib_task(void *arg)
{
    (void)arg;
    for (;;) {
        uint32_t flags = 0;
        usb_host_lib_handle_events(portMAX_DELAY, &flags);
        if (flags & USB_HOST_LIB_EVENT_FLAGS_NO_CLIENTS) {
            usb_host_device_free_all();
        }
    }
}

static void client_task(void *arg)
{
    (void)arg;
    for (;;) {
        usb_host_client_handle_events(s_client, pdMS_TO_TICKS(500));
        uint8_t a = s_new_addr;
        if (a != 0) {
            s_new_addr = 0;
            report(a);
        }
    }
}

bool usb_enum_start(void)
{
    const usb_host_config_t host = {.skip_phy_setup = false, .intr_flags = ESP_INTR_FLAG_LEVEL1};
    if (usb_host_install(&host) != ESP_OK) {
        return false;
    }
    const usb_host_client_config_t cfg = {
        .is_synchronous = false, .max_num_event_msg = 5,
        .async = {.client_event_callback = client_cb, .callback_arg = NULL},
    };
    if (usb_host_client_register(&cfg, &s_client) != ESP_OK) {
        return false;
    }
    /* USB host library on core 1 with the UAC driver, away from Wi-Fi on core 0 (#23, see audio.c) */
    return xTaskCreatePinnedToCore(lib_task, "usb_lib", 4096, NULL, 9, NULL, 1) == pdPASS &&
           xTaskCreate(client_task, "usb_enum", 4096, NULL, 5, NULL) == pdPASS;
}
#else
bool usb_enum_start(void)
{
    return false;
}
#endif
