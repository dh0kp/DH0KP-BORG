// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// BORG node firmware skeleton (#22, #23).
//
// What it does: reports chip, flash, app and partition table once on the UART
// console, then prints one heartbeat line every 2 s.
//
// What it never does: it initialises no Wi-Fi and no Bluetooth (no radio
// emission), configures no GPIO as an output (no PTT, no actuator), writes
// no flash, NVS or eFuse, and opens no network. Integers only in the output,
// so a host-side parser needs no float handling.
#include <inttypes.h>
#include <stdio.h>

#include "esp_app_desc.h"
#include "esp_chip_info.h"
#include "esp_flash.h"
#include "esp_partition.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#define HEARTBEAT_MS 2000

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
           " flash=%" PRIu32 " reset=%d radio=off gpio_out=none\n",
           app->version, app->idf_ver, (int)chip.model, (int)chip.revision, (int)chip.cores,
           chip.features, flash_bytes, (int)esp_reset_reason());
    esp_partition_iterator_t it =
        esp_partition_find(ESP_PARTITION_TYPE_ANY, ESP_PARTITION_SUBTYPE_ANY, NULL);
    for (; it != NULL; it = esp_partition_next(it)) {
        const esp_partition_t *p = esp_partition_get(it);
        printf("BORG PART name=%s type=%d subtype=%d offset=0x%" PRIx32 " size=0x%" PRIx32 "\n",
               p->label, (int)p->type, (int)p->subtype, p->address, p->size);
    }
    esp_partition_iterator_release(it);
}

void app_main(void)
{
    report_boot();
    for (uint32_t n = 1;; n++) {
        printf("BORG HB n=%" PRIu32 " up_ms=%" PRId64 " heap=%" PRIu32 "\n", n,
               esp_timer_get_time() / 1000, esp_get_free_heap_size());
        vTaskDelay(pdMS_TO_TICKS(HEARTBEAT_MS));
    }
}
