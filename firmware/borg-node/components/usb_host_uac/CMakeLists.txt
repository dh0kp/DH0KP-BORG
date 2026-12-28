# Vendored espressif/usb_host_uac 1.5.1 (Apache-2.0, LICENSE in this folder; see README.BORG.md).
# Changed from upstream: only this file. The upstream version macros come from cmake_utilities
# (package_manager), which the offline build does not have; they are set here instead.
idf_build_get_property(target IDF_TARGET)
if(NOT target STREQUAL "esp32s3")
    idf_component_register()          # only the S3 build has a USB OTG host here
    return()
endif()
idf_component_register(SRCS "uac_descriptors.c" "uac_host.c"
                       INCLUDE_DIRS "include"
                       PRIV_REQUIRES esp_ringbuf
                       REQUIRES usb)
target_compile_definitions(${COMPONENT_LIB} PUBLIC USB_HOST_UAC_VER_MAJOR=1 USB_HOST_UAC_VER_MINOR=5 USB_HOST_UAC_VER_PATCH=1)
