# rx-wifi (R1)

Passive Wi-Fi receiver for the XIAO ESP32-C5. Promiscuous mode only: the radio never transmits.
Streams `W` (per-transmitter RSSI, 50 ms aggregates), `S` (SSIDs) and `K` (channel changes) records,
see `docs/protocol.md`.

At boot it surveys every US channel (2.4 GHz 1–11, 5 GHz 36–165) for 200 ms each. Commands:

- `CH,<n>` park on one channel
- `HOP,<dwell_ms>,ALL|24|5|<ch:ch:...>` hop over a list
- `PING`, `VER`, `STAT`

## Build and flash (Windows, ESP-IDF 5.5.6)

```
C:\Users\afpim\esp\esp-idf-v5.5.6\export.ps1        # once per PowerShell session
cd firmware\rx-wifi
idf.py set-target esp32c5                          # first time only
idf.py build
idf.py -p COMx flash
```

Use `sss raw wifi` or `sss monitor` (see `host/README.md`) to view the output. `idf.py monitor` also works,
but it resets the board and shows raw lines.
