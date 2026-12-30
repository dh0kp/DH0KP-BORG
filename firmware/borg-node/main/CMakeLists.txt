# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# Only what the node uses: no bt. esp_wifi etc. for the Wi-Fi agent (#22). esp_driver_uart for the receive-only UART1 on GPIO35.
# app_update for OTA (ADR-0019); ota_pubkey.pem is the public OTA key (the private key never is in the repo).
# usb (USB Host Library) only for targets with a USB OTG controller (ESP32-S3, #23).
idf_build_get_property(target IDF_TARGET)
set(extra "")
if(target STREQUAL "esp32s3")
    set(extra usb usb_host_uac)
endif()
idf_component_register(SRCS "main.c" "wifi.c" "usb.c" "netctl.c" "audio.c" "conframe.c"
                       EMBED_TXTFILES "ota_pubkey.pem"
                       PRIV_REQUIRES esp_partition spi_flash esp_app_format esp_timer esp_driver_uart esp_driver_gpio
                                    esp_wifi esp_netif esp_event nvs_flash lwip mbedtls app_update esp_ringbuf ${extra})
