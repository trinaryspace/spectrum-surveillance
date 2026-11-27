# rx-ble154 (R2)

Passive BLE advertising receiver for the XIAO ESP32-C5 (NimBLE observer, duplicate filtering off,
scan window = interval). Streams one `B` record per advertisement, see `docs/protocol.md`.
The 802.15.4 (Zigbee/Thread) mode is not implemented yet.

Legacy advertising only for now; BLE 5 extended advertising needs `CONFIG_BT_NIMBLE_EXT_ADV` and
`ble_gap_ext_disc`.

## Build and flash (Windows, ESP-IDF 5.5.6)

```
C:\Users\afpim\esp\esp-idf-v5.5.6\export.ps1
cd firmware\rx-ble154
idf.py set-target esp32c5
idf.py build
idf.py -p COMx flash
```
