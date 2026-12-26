# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# Only what the skeleton uses: no esp_wifi, no bt. esp_driver_uart for the receive-only UART1 on GPIO35.
idf_component_register(SRCS "main.c"
                       PRIV_REQUIRES esp_partition spi_flash esp_app_format esp_timer esp_driver_uart esp_driver_gpio)
