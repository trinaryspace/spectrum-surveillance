# SPDX-License-Identifier: GPL-3.0-or-later
#
# dfsweep: cell downlink and 2.4 GHz ISM band power on a XIAO ESP32-S3 with
# esp-sdr, as text records (docs/protocol.md) over USB CDC-ACM.

cmake_minimum_required(VERSION 3.20.0)

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(dfsweep)

# USB device start (CDC-ACM), system thread pinning and crash records from
# the esp-sdr apps (esp-sdr-zephyr/apps/common).
if(NOT DEFINED ZEPHYR_ESP_SDR_ZEPHYR_MODULE_DIR)
  message(FATAL_ERROR "dfsweep needs the esp-sdr-zephyr module in the west workspace")
endif()
include(${ZEPHYR_ESP_SDR_ZEPHYR_MODULE_DIR}/apps/common/common.cmake)
# Without MCUboot (simple boot, no DFU) app_usb.c leaves its reboot work item unused.
set_source_files_properties(${ZEPHYR_ESP_SDR_ZEPHYR_MODULE_DIR}/apps/common/src/app_usb.c
  PROPERTIES COMPILE_OPTIONS "-Wno-unused-variable")

target_sources(app PRIVATE
  src/main.c
  src/dsp.c
  src/proto.c)
target_sources_ifdef(CONFIG_APP_TX app PRIVATE src/tx.c)
# The spectrum code is the hot path: contraction on, as apps/osmosdr does for its DSP.
set_source_files_properties(src/dsp.c PROPERTIES COMPILE_OPTIONS "-O3;-ffp-contract=fast")
