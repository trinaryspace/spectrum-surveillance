# Host pipeline

Python package `sss`: finds the receiver boards on USB, reads their record lines
(`docs/protocol.md`), aligns each board's clock to the host, records everything raw, and shows a
live table of what is being picked up (Wi-Fi APs and clients, BLE devices) with channel,
frequency and signal strength.

Runs on Windows for development and on the target Raspberry Pi 4B (1 GB RAM, Raspberry Pi OS Lite
64-bit, Python 3.11). Dependencies are kept lean: pyserial, numpy, zstandard, rich (pytest for dev).

## Install

Windows:

```
cd host
py -3.12 -m venv .venv
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m pytest -q
```

Raspberry Pi:

```
cd host
python3 -m venv .venv
.venv/bin/pip install -e .[dev]
```

On Linux the user needs access to the serial devices (`sudo usermod -aG dialout $USER`, then log in again).

The `sss` command is then at `.venv\Scripts\sss` (or `.venv/bin/sss`); `python -m sss` works too.

## Commands

### `sss ports`

Probes every USB serial port with an Espressif (0x303A, e.g. the C5's USB-Serial-JTAG 303A:1001) or
Zephyr (0x2FE3) vendor ID: opens it, sends `VER`, and waits up to 2.5 s for the `H` hello. Prints
rx_id, port, USB serial number, board, firmware version and MAC. Boards are always identified by
rx_id, never by COM port number. `--all-ports` probes every serial port; `--probe-timeout S` changes
the wait. When nothing answers, the silent or busy ports are listed.

Opening a port never resets the board: RTS (which resets an ESP over USB-Serial-JTAG) is kept low.

### `sss monitor`

```
sss monitor [--record/--no-record] [--data DIR] [--hop MS [--channels ALL|24|5|1:6:11] | --wifi-ch N]
            [--cell-scan LO:HI[:STEP]] [--watch LO:HI[:STEP]|off] [--cell-gain N|auto]
            [--cell-duty DBFS|auto] [--age S] [--rows N] [--duration S]
```

Opens every detected board (one reader thread per port) and shows, refreshed twice a second:

- a panel per board: lines/s, the board's counters (`odrop`, `qdrop`, ...), current Wi-Fi channel
  (from `K`), clock drift in ppm and fit residual, log/malformed line counts, last ACK/ERR;
- Activity (last 15 s): the busiest Wi-Fi transmitters by data bytes per second *of listening* on
  their channel (the receiver hops, so raw rates would be diluted ~36x), with frames/s, data
  frames/s, kB/s, PHY formats seen (`b` 11b, `g` 11a/g, `n` HT, `a` VHT, `x` HE) and `x base`, the
  ratio to the transmitter's own 10-minute baseline (median of 15 s windows). Below it, one ISM row
  (busy % per Wi-Fi channel 1-11 from the cell board's duty, and the "BT gap": duty in the quiet
  1 MHz bins outside the strong Wi-Fi channels, where Classic Bluetooth hopping shows) and one n41
  row (duty, mean power and peak vs baseline; a nearby phone's uplink raises these);
- Wi-Fi access points (sent beacons or probe responses), strongest first: SSID, BSSID, channel,
  MHz, RSSI last/max, frames, age. `(r)` marks a randomized (locally administered) MAC. A `*` after
  the channel means the AP was also heard while the radio listened on other channels (2.4 GHz
  adjacent-channel leakage); the channel shown is the one with the strongest signal;
- Wi-Fi clients: address, randomized?, the SSID (or BSSID) they talk to or `(probing)`, channels;
- BLE devices: address, random?, label (name, else company, plus service hints such as Google
  Fast Pair / Exposure Notification / Tile), RSSI last/max/average, adverts/s, age.

Emitters not heard for `--age` seconds (default 60) disappear. `--rows` caps each table (default 25).

`--wifi-ch 149` parks the wifi board on one channel (`CH,149`): every frame on that channel is
heard, which makes the activity rates of one network much less noisy.
With two S3 boards, discovery names them `cell-hi` (the analyzer: n41 survey, 2.4 GHz band,
`--cell-scan`) and `cell-lo` (the PCS uplink watcher; the higher USB serial number, unless one already
reports `cell-lo`), and start-up sends the watcher `ROLE,cell-lo`, `ISM,off`, `SWEEP,off` and
`SCAN,1850,1915,40` (`--watch LO:HI[:STEP]` changes the band, `--watch off` treats both alike).
`--cell-dwell` then goes to the watcher only, so the analyzer keeps scanning (`sss/startup.py`).
`--cell-gain 40` (or `auto`) sends `GAIN,40` to the cell boards at start, e.g. to stop a strong
nearby AP from clipping the ADC. Measured on the DevKitC: below 60 the cell bands lose SNR quickly
(AWS +6 dB at 60, +4 at 50, +1 at 40), so keep 60 unless clipping matters more than sensitivity.
`--cell-duty -42` sends `DUTY,-42`: a fixed duty threshold in dBFS per 1 MHz bin. The automatic
threshold follows the lowest noise floor of the whole scan, which is too low where the receiver's
response is higher (n41 idle duty 11-28 % with `auto`, about 1 % at -42).

Marks: while the monitor runs in a Windows console, press a digit or letter to mark an event
(say `1` when a download starts, `2` when it stops). The mark is written into the recording as
`# mark <key> <HH:MM:SS>` and the last few are shown under the tables; `sss timeline` lists them.

`--hop 200 --channels ALL` sends `HOP,200,ALL` to the wifi board at start (`24`, `5`, or `1:6:11`
also work). Without `--hop` the board keeps whatever it was doing.

Recording is on by default: every raw line goes to `data/<YYYYmmdd-HHMMSS>.sss.zst` at the repo root
(`--data DIR` or `$SSS_DATA` to change, `--no-record` to disable). Ctrl-C exits and closes the file.

Without hardware: `sss monitor --fake` runs two synthetic boards (wifi + ble) through the same
pipeline (not recorded unless `--record` is given). `--duration 10` exits after 10 s.

### `sss send <rx_id> <command...>`

Sends one command and prints the replies for 1 s (`--wait S`), hiding the high-rate T/W/B lines
(`--all` shows them):

```
sss send wifi HOP 200 ALL
sss send wifi CH,6
sss send ble STAT
```

### `sss replay <file> [--speed X | --summary]`

Feeds a recording through the same pipeline. `--speed 1` (default) is real time, `--speed 10` ten
times faster, `--speed 0` as fast as possible. `--summary` prints record counts per type and board
and the final emitter tables without the live view (no aging there unless `--age` is given).

### `sss timeline <file> [--step S] [--top N]`

Replays a recording as fast as possible and prints one line per `--step` seconds (default 10):
wall-clock time, marks in that step, ISM busy % on channels 1/6/11, BT-gap duty and its ratio to
baseline, n41 duty, ratio and peak dBFS, then the `--top` (default 5) busiest Wi-Fi transmitters
(label, last two address octets, tuned channel, kB/s, or frames/s for recordings made before the
firmware sent byte counts, and `x` vs baseline). The baseline is the median of the previous
10 minutes of steps. Example:

```
18:03:08 [1] ISM1/6/11 48/50/49%  BT 46.8% x1.0  n41 36.7% x0.9 pk -11  | NETGEAR01(18:32) ch8 120.4kB/s x31; ...
```

A 2-hour recording takes about 1.5 minutes. Pipe it to a file or `| findstr "\["` to see only
the marked steps.

### `sss report <file> [-o out.html] [--bin S] [--max-rows N]`

Writes one self-contained HTML file (no network needed to open it) next to the recording, or to
`-o`. Top to bottom:

- **Header**: start and end time, boards and firmware, commands sent, the key marks.
- **Spectrum waterfalls** from the S3's E records, one per scanned stretch of spectrum, with the
  US bands named on the side. Time runs left to right and frequency upward, so every section shares
  one time axis. Colour: busy % (square-root scale), mean power in dBFS, or dB against that MHz's
  own median ("vs typical", which makes short events stand out). Below them, a band table with the
  same data in numbers.
- **Wi-Fi lanes**: the 15 most active transmitters, one row each, coloured by frames/s, data kB/s,
  control frames/s, or RSSI. All rates are per second of *listening* on the transmitter's channel.
  Hatched means the board was not on that channel.
- **BLE lanes**: the 10 most heard addresses, shown as adverts/s or RSSI.
- **Boards**: lines/s per board, and a health table (gaps > 1 s, reboots, reset reason, counter
  changes).
- **Inventory**: access points, clients, BLE devices and makers. Click a column to sort.

Marks show as numbered chips on the time axes and dashed lines through every plot. Hovering any cell
shows its time, frequency or device, and value. Theme follows the OS; the buttons override it, and
`report.html#dark` opens in dark mode. Bins start at `--bin` seconds (default 1) and double until
there are at most `--max-rows` of them (default 800). A 7-minute recording gives 1 s bins and
0.5 MB in ~6 s. The 2-hour recording gives 16 s bins and 1.4 MB in ~70 s.

### `sss serve [--port 8765] [--host 127.0.0.1] [--window 600] [--bin 2] [--replay FILE [--speed X]]`

A live dashboard of every board. It reads the boards like `monitor`, records unless `--no-record`,
serves <http://127.0.0.1:8765/> and opens it in the default browser (`--no-browser` to skip). It
takes the same start-up options as `monitor`: `--wifi-ch`, `--hop`/`--ahop` with `--channels`,
`--cell-scan`, `--cell-gain`, `--cell-duty`, `--cell-dwell`. The dashboard refreshes every second:

- **Boards**: one tile per board: streaming / silent / check, lines/s with a 2-minute sparkline,
  firmware, port, what it is sending per second, key counters, last command reply.
- **Right now**: 2.4 GHz busy, busiest Wi-Fi channel, Bluetooth-like hopping (or why it is not
  judged), scanned cellular uplinks, Wi-Fi transmitters well above their usual level, how many
  devices were heard, active events. Each against its typical level (median of the last 10 min).
- **Spectrum now**: busy share per MHz over the last 5 s against typical, for each stretch the S3
  measures (buttons), and the eleven 2.4 GHz Wi-Fi channels as bars.
- **Events** (`sss/live.py`), checked once a second: a 2.4 GHz channel surging in the S3's view
  (with the Wi-Fi board's busiest transmitter on that channel, and a note when the whole band
  rose), a Wi-Fi transmitter far above its usual level, Bluetooth-like hopping, an active cellular
  band, a board going silent, dropping lines, restarting or answering ERR, and marks.
- **Wi-Fi activity by channel**: from the Wi-Fi board, both bands side by side (5 GHz grouped by
  UNII band): control and data frames per second it listened on each channel over the last 30 s,
  stacked, with the channel's typical level, quiet and not-listened channels marked. Click a
  channel to filter the transmitter table. The only 5 GHz view: the S3 can't tune there.
- **Wi-Fi transmitters**: sortable, filterable by band (2.4 / 5 GHz), kind and channel; the history panel follows the most active one
  until you click a row (click it again to go back to following).
- **Waterfall** of the server's history window, and the **BLE devices** heard in the last minute.

Press a digit or letter on the page, click a Mark button, or press it in the terminal to mark an
event; it goes into the recording. `/history` is the older long page (full-window waterfalls,
lanes, inventory). `--replay FILE` plays a recording through the dashboard instead of the boards,
at its recorded pace or `--speed` times faster; marks in the recording show up as events. `--fake`
shows synthetic boards. The page has no authentication, so give `--host 0.0.0.0` only on a network
you trust. That is how a Pi inside the rotating head would serve it to a laptop over Ethernet.

### `sss raw <rx_id>`

Prints the raw lines of one board, for debugging. `--hide T,W` drops record types,
`--port COM12` skips discovery (useful when a board does not answer `VER`).

## Recording format

zstandard-compressed text, one line per received line: `host_ns<TAB>rx_id<TAB>line`, where
`host_ns` is `time.monotonic_ns()` at arrival. Lines with rx_id `#` are metadata (start wall-clock
time, board identities, commands sent). The file is block-flushed every ~2 s, so it stays readable
after a crash. Decompress by hand with `zstd -dc file.sss.zst`.

## Layout

| Module | Contents |
| --- | --- |
| `sss/proto.py` | Line -> typed record (`parse`, `parse_strict`), `format_command` |
| `sss/ports.py` | Port discovery (`discover`), `SerialLink` line I/O |
| `sss/clock.py` | `ClockFit`: board `t_us` -> host ns from `T` heartbeats (min latency per 1 s, 30 s least squares) |
| `sss/record.py` | `Recorder`, `read_recording` |
| `sss/emitters.py` | `EmitterTable`: Wi-Fi / BLE detections, labels, aging, size cap |
| `sss/activity.py` | `Activity`: per-transmitter rates per second of listening, ISM / n41 duty, baselines |
| `sss/timeline.py` | `timeline()`: per-step rows of a recording (`sss timeline`) |
| `sss/report.py` | `Binner`: time-binned spectrum / Wi-Fi / BLE / board data; `sss report` |
| `sss/serve.py` | `LiveServer`, `ReplayFeed`, `send_startup`: `sss serve` |
| `sss/live.py` | `LiveState`: the dashboard's now.json (boards, spectrum now vs typical, transmitters) and event log |
| `sss/web/dashboard.html` | the live dashboard (inline CSS + JS; polls now.json and data.json) |
| `sss/web/page.html` | the report page, also served live at `/history` (inline CSS + JS; data embedded or polled) |
| `sss/pipeline.py` | `Pipeline.feed(host_ns, rx_id, line)`: per-board state and emitter updates |
| `sss/view.py` | rich renderables |
| `sss/fake.py` | `FakeBoard`, `fake_session`: synthetic data for tests and `--fake` |
| `sss/cli.py` | the `sss` command |

Direction finding is not built yet. Its seam is in `sss/pipeline.py`: an `AngleSource` (fed by the
base board's `A` encoder records) and `Pipeline.detection_sinks`, which receive every detection with
its host time and the bearing at that time.

## Calibration

`sss calibrate --setup "<what is connected>" [--apply]` sweeps the S3's main gain, ISM gain and duty
margin, lists receiver spurs, checks the dwell rate and summarises the Wi-Fi/BLE boards. It takes about
4 minutes. Results go to `calibration/<id>.json` and `.md` at the repo root. `--apply` also writes
`calibration/current.json`, which `monitor` and `serve` send to the boards at start (`--no-cal` to
skip, `--cal FILE` for another). The procedure for redoing it on the real RF chain, and the log of every
bench measurement, are in [docs/calibration.md](../docs/calibration.md).
