# Firmware

| Directory | Board | Stack | Role |
| --- | --- | --- | --- |
| `rx-wifi/` | XIAO ESP32-C5 | ESP-IDF 5.5 | R1: Wi-Fi promiscuous RSSI per transmitter |
| `rx-ble154/` | XIAO ESP32-C5 | ESP-IDF 5.5 | R2: BLE advertising + 802.15.4 RSSI |
| `dfsweep/` | XIAO ESP32-S3 | Zephyr + esp-sdr | R4 `cell-hi`: analyzer (cell bands, 2.4 GHz); R3 `cell-lo`: PCS uplink watcher (same image, role set by the host). Can also transmit, 2.4 GHz ISM band only, on command (`TX`, 0.3+) |
| `base-angle/` | base ESP32 | ESP-IDF | Encoder + index -> angle UART |
| `output-s3/` | ESP32-S3 | ESP-IDF | Emitter table UART -> lamp outputs |
| `common/proto/` | all | C | Record formatting shared by every receiver |
| `bench/` | various | ESP-IDF | Test tools: ref-beacon, edge-timer, tr-probe |

The record format is defined in `../docs/protocol.md`.
Zephyr workspace setup is at the top of `west.yml`.
