# Spectrum Surveillance: user guide

How to set up the receivers, flash them, run the software, and adjust what it measures. This guide is
for running the system. For the record format see [protocol.md](protocol.md); for design detail see
the READMEs in each folder.

- [1. What the system is](#1-what-the-system-is)
- [2. What you need](#2-what-you-need)
- [3. Install the tools (once per computer)](#3-install-the-tools-once-per-computer)
- [4. Build and flash the boards](#4-build-and-flash-the-boards)
- [5. Install the host software](#5-install-the-host-software)
- [6. First run](#6-first-run)
- [7. Everyday use](#7-everyday-use)
- [8. Easy levers: what you can change without reflashing](#8-easy-levers-what-you-can-change-without-reflashing)
- [9. Harder levers: changes that need a rebuild](#9-harder-levers-changes-that-need-a-rebuild)
- [10. Calibration](#10-calibration)
- [11. Running on the Raspberry Pi](#11-running-on-the-raspberry-pi)
- [12. Troubleshooting](#12-troubleshooting)
- [13. What is not working yet](#13-what-is-not-working-yet)
- [14. Hardware build files](#14-hardware-build-files)

---

## 1. What the system is

Several small ESP32 boards each listen to one kind of radio traffic and stream what they hear over USB
to a computer (a laptop for now, a Raspberry Pi 4B in the finished build). The `sss` program on that
computer reads every board at once, records everything, and shows it as a live terminal table, a
live web dashboard, or an HTML report afterwards.

| Name the software uses | Board | Listens to | Firmware folder |
| --- | --- | --- | --- |
| `wifi` (R1) | Seeed XIAO ESP32-C5 | Wi-Fi, 2.4 and 5 GHz: who is transmitting, on which channel, how loud, how much data | `firmware/rx-wifi` |
| `ble` (R2) | Seeed XIAO ESP32-C5 | Bluetooth Low Energy advertisements: nearby phones, tags, headphones | `firmware/rx-ble154` |
| `cell-hi` (R4, analyzer) | Seeed XIAO ESP32-S3 (or an ESP32-S3-DevKitC-1 on the bench) | Raw band power from about 1.8 to 2.8 GHz: cellular bands and the whole 2.4 GHz band, including Bluetooth Classic | `firmware/dfsweep` |
| `cell-lo` (R3, PCS uplink watcher) | A second XIAO ESP32-S3, same firmware | Only the phone uplink at 1850-1915 MHz, all the time, so a nearby phone is measured about every 40 ms. Runs the call-detection dwell while the analyzer keeps scanning | `firmware/dfsweep` |

You don't need every board. Any mix works; the software uses whatever it finds.

All boards only listen. None of them transmits.

## 2. What you need

**Hardware**

- One or more of the boards above, with antennas. On the bench each board has its own antenna; in the
  final build they share the log-periodic antenna through the LNA and splitter (see section 14).
- A USB-C data cable per board (not a charge-only cable) and, for several boards, a powered USB hub.
  The C5 boards can reset during start-up on weak USB power.
- A computer: Windows 10/11 for building firmware and development, or a Raspberry Pi 4B for the
  finished system.

**Software** (installed in section 3)

| For | Needs |
| --- | --- |
| Running `sss` (every user) | Python 3.11 or newer |
| Flashing the C5 boards (`wifi`, `ble`) | ESP-IDF 5.5 (5.5.6 is what was used) |
| Flashing the S3 boards (`cell-*`) | Zephyr's `west` tool, the Zephyr SDK, and `esptool` |
| Getting the repo | Git with Git LFS (design files are stored with LFS) |

If someone hands you already-flashed boards, you only need Python. Skip to section 5.

## 3. Install the tools (once per computer)

### 3.1 Get the repository

```bash
git lfs install
```

```bash
git clone <repo URL> spectrum-surveillance
```

### 3.2 ESP-IDF (for the C5 boards)

Install ESP-IDF **v5.5.x** with Espressif's Windows installer, or by following Espressif's
"Get Started" guide for your OS. Note where it is installed (for example
`C:\Users\<you>\esp\esp-idf-v5.5.6`).

In every new PowerShell window where you want to build C5 firmware, first run:

```powershell
C:\Users\<you>\esp\esp-idf-v5.5.6\export.ps1
```

`idf.py --version` should then print v5.5.x.

### 3.3 Zephyr workspace (for the S3 boards)

The S3 firmware uses Zephyr and the `esp-sdr` library. Follow Zephyr's "Getting Started" guide to
install its dependencies and the **Zephyr SDK** (it must include the Xtensa ESP32-S3 toolchain). Then,
from the repo root, in a Python virtual environment:

```powershell
pip install west esptool
```

```powershell
west init -l firmware
```

```powershell
west update
```

```powershell
west blobs fetch hal_espressif
```

```powershell
west blobs fetch esp-sdr-zephyr
```

This downloads `esp-sdr-zephyr/`, `modules/` and `bootloader/` into the repo root. Git ignores them.
`west update` takes a while the first time.

If `west` stops with a bare "ninja: build stopped: subcommand failed" right after "Generating files
from ... zephyr.elf", see section 12.

## 4. Build and flash the boards

Find the board's COM port in Device Manager (Windows) under "Ports (COM & LPT)", or with
`sss ports --all-ports` once the host software is installed (section 5). On Linux it is
`/dev/ttyACM0` or similar. Below, replace `COMx` with your port.

### 4.1 Wi-Fi receiver (`wifi`, XIAO ESP32-C5)

```powershell
C:\Users\<you>\esp\esp-idf-v5.5.6\export.ps1
```

```powershell
cd firmware\rx-wifi
```

```powershell
idf.py set-target esp32c5
```

```powershell
idf.py build
```

```powershell
idf.py -p COMx flash
```

`set-target` is needed only the first time in a fresh checkout. The board restarts by itself after
flashing. If flashing can't connect, hold the board's **BOOT** button while plugging it in, then flash
again.

### 4.2 BLE receiver (`ble`, XIAO ESP32-C5)

Same steps in its own folder:

```powershell
cd firmware\rx-ble154
```

```powershell
idf.py set-target esp32c5
```

```powershell
idf.py build
```

```powershell
idf.py -p COMx flash
```

### 4.3 Cellular / 2.4 GHz band receiver (`cell-hi`, `cell-lo`, ESP32-S3)

Build from the repo root (the west workspace from section 3.3). Use `python -m west` rather than plain
`west`: it avoids a broken-launcher problem on Windows.

**XIAO ESP32-S3 (the final board):**

```powershell
python -m west build --pristine -d build-dfsweep -b xiao_esp32s3/esp32s3/procpu firmware/dfsweep
```

Flashing is a little unusual: once this firmware runs, the board's USB port becomes the data port
and the flasher can no longer reset it by itself. Put it into download mode first, either way:

- **Buttons:** hold **BOOT**, tap **RESET**, release BOOT. A new COM port appears. Then:

  ```powershell
  python -m west flash -d build-dfsweep --esp-device COMx
  ```

  and press **RESET** when it finishes.
- **No buttons** (board already running dfsweep and the host software installed): send it the `USJ`
  command. Its data port disappears and a flashable port appears. Then run the same `west flash`.

  ```powershell
  sss send cell-hi USJ
  ```

**ESP32-S3-DevKitC-1 (bench board):** build for its own target, and flash through the connector
labelled **UART** (it resets by itself):

```powershell
python -m west build --pristine -d build-dfsweep-devkitc -b esp32s3_devkitc/esp32s3/procpu firmware/dfsweep
```

```powershell
esptool --chip esp32s3 -p COMx -b 921600 write_flash 0x0 build-dfsweep-devkitc/zephyr/zephyr.bin
```

On the DevKitC, the data comes out of the connector labelled **USB**, not **UART**.

**Without the `librftest.a` blob:** if `west blobs fetch esp-sdr-zephyr` didn't work, add
`-DCONFIG_ESP_SDR_RFTEST=n` to the build command. The board then runs on automatic gain only, and the
gain settings in section 8 have no effect.

**Two S3 boards:** flash both with the same firmware; both start as `cell-hi`. The software gives
them their jobs by itself: the board with the higher USB serial number becomes `cell-lo`, the PCS uplink
watcher, and the other stays `cell-hi`, the analyzer. The same physical board gets the same job every
run. `sss serve` and `sss monitor` send it `ROLE,cell-lo` at each start (the board forgets on reset).
To swap the jobs, `sss send` the other board `ROLE,cell-lo` before starting: a board that already
calls itself `cell-lo` keeps the watcher job.

### 4.4 Check the flash worked

Plug the boards in and run (after section 5):

```bash
sss ports
```

You should see one row per board with its name (`wifi`, `ble`, `cell-hi`), port, firmware version and
MAC address.

## 5. Install the host software

The host software is the Python package in `host/`. It installs one command, `sss`.

**Windows:**

```powershell
cd host
```

```powershell
py -3.12 -m venv .venv
```

```powershell
.venv\Scripts\pip install -e .[dev]
```

Then either activate the environment (`.venv\Scripts\Activate.ps1`) so `sss` works directly, or call
it as `.venv\Scripts\sss`. `python -m sss` also works inside the environment.

**Raspberry Pi / Linux:**

```bash
cd host
```

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -e .[dev]
```

```bash
sudo usermod -aG dialout $USER
```

Log out and back in after the last command, so you're allowed to open the USB serial ports.

**Optional check:** `.venv\Scripts\python -m pytest -q` runs the test suite. All tests should pass.

## 6. First run

### 6.1 Without any hardware

This shows you what the dashboard looks like using made-up boards:

```bash
sss serve --fake
```

Your browser opens <http://127.0.0.1:8765/>. Press **Ctrl-C** in the terminal to stop.

### 6.2 With the boards

1. Plug in the boards.
2. Check they're found:

   ```bash
   sss ports
   ```

3. Start the live dashboard:

   ```bash
   sss serve
   ```

When it starts, `sss`:

1. sends the saved calibration (`calibration/current.json`) to the S3 boards;
2. runs **auto-setup**: the Wi-Fi board listens to 2.4 GHz for about 4.5 seconds to find the loudest
   router, and the S3 board centres one of its 2.4 GHz captures on that router so it doesn't distort
   the rest of the band;
3. sends any options you gave on the command line;
4. starts recording everything to `data/<date>-<time>.sss.zst` in the repo root;
5. opens the dashboard in your browser.

Press **Ctrl-C** in the terminal to stop. The recording is closed and kept.

## 7. Everyday use

### 7.1 The commands

| Command | Use it to |
| --- | --- |
| `sss ports` | List the connected boards |
| `sss serve` | Live dashboard in the browser (the main way to watch) |
| `sss monitor` | Live tables in the terminal (no browser) |
| `sss report <recording>` | Turn a recording into one HTML page you can open anywhere, offline |
| `sss timeline <recording>` | One text line per 10 s of a recording: what was busy, and your marks |
| `sss serve --replay <recording>` | Watch an old recording in the dashboard as if it were live |
| `sss replay <recording>` | Same, in the terminal tables (`--summary` for just the totals) |
| `sss dwell <recording>` | Label a phone channel as voice call / data / idle (needs a `--cell-dwell` recording) |
| `sss send <board> <command>` | Send one command to one board (section 8.2) |
| `sss raw <board>` | Print what a board is sending, line by line (for debugging) |
| `sss calibrate --setup "..."` | Measure the RF set-up and choose gains (section 10) |

Every command has `--help`, for example `sss serve --help`.

### 7.2 Reading the dashboard

- **Boards**: one tile per board. "Streaming" is good; "Check" means it is reporting problems
  (dropped lines, errors) and "Silent" means it has stopped sending.
- **Right now**: the headline numbers: how busy 2.4 GHz is, the busiest Wi-Fi channel, whether
  Bluetooth-like hopping is seen, cellular activity, Wi-Fi transmitters far above their usual level,
  and how many devices were heard. Each one is compared to its "typical" level, the median of the last
  10 minutes. So give it a few minutes after starting before the comparisons mean much.
- **Spectrum now**: how busy each MHz is over the last 5 s versus typical, for each stretch of spectrum
  the S3 measures, plus the eleven 2.4 GHz Wi-Fi channels as bars.
- **Events**: things that changed: a channel surging, a transmitter far above its usual level,
  Bluetooth-like hopping, a cellular band active, a board going silent or restarting, and your marks.
- **Wi-Fi activity by channel**: frames per second on each channel, both bands. Click a channel to
  filter the transmitter table below.
- **Wi-Fi transmitters**: sortable and filterable. The history panel follows the most active
  transmitter until you click a row.
- **RSSI now** (Wi-Fi and BLE tables) and the **signal strength** chart in the history panel update
  about ten times a second, from every record the boards send (a Wi-Fi record is the strongest frame
  in 50 ms), so you can watch a signal rise and fall as you turn an antenna. Park the Wi-Fi board on
  the transmitter's channel (`--wifi-ch N`) for an unbroken trace: while it hops, the line breaks
  each time it leaves the channel. Everything else on the page is a 5 s window and refreshes once a
  second.
- **Waterfall** and **BLE devices** at the bottom.

`/history` (for example <http://127.0.0.1:8765/history>) is the longer page with full waterfalls and
the inventory of everything heard.

### 7.3 Marking events

When you do something you want to find later (start a download, start a call, turn on a Bluetooth
speaker), mark it: press a digit or letter on the dashboard page, click one of the **Mark** buttons,
or press the key in the terminal window running `sss serve` / `sss monitor` (Windows). The mark is
saved in the recording, appears in the Events list, and shows as a numbered chip and dashed line in
`sss report`. `sss timeline` lists it with the time.

A useful habit: pick a meaning for each key before you start (for example `1` = start, `2` = stop).

### 7.4 Recordings

- Saved automatically to `data/` at the repo root, one file per run, named by start time.
- `--no-record` turns recording off; `--data <folder>` (or the `SSS_DATA` environment variable) saves
  somewhere else.
- Recordings stay readable even if the program or computer crashes mid-run.
- They are not committed to Git.

To get a shareable summary of a run:

```bash
sss report data/20261127-203602.sss.zst
```

This writes an `.html` file next to the recording. A 2-hour recording takes about a minute and gives
a file of about 1.5 MB.

## 8. Easy levers: what you can change without reflashing

### 8.1 Start-up options (`sss serve` and `sss monitor`)

These are sent to the boards when the program starts. They are the simplest way to change behaviour.
To change one while running, stop with Ctrl-C and start again with the new option: while `serve` or
`monitor` runs it holds the boards' ports, so `sss send` can't reach them.

**Wi-Fi board: where it listens** (choose at most one of these three)

| Option | What it does | When to use it |
| --- | --- | --- |
| *(nothing)* | Adaptive hopping over every channel: busy channels get more listening time (100 to 1000 ms per visit) | Default; good for a general picture |
| `--wifi-ch 149` | Stay on one channel | You care about one network: you hear every frame on it, so its numbers are much steadier |
| `--hop 200 --channels 1:6:11` | Fixed 200 ms per channel over a list | Even, predictable coverage |
| `--ahop 100:500 --channels 24` | Adaptive hopping with your own minimum and maximum | Tighter or looser than the default |

`--channels` takes `ALL`, `24` (2.4 GHz only), `5` (5 GHz only), or a list like `1:6:11`.

**S3 board: what it measures and how**

| Option | What it does | Notes |
| --- | --- | --- |
| `--cell-scan 1840:2700:40` | Scan from 1840 to 2700 MHz in 40 MHz steps | Default is 2496 to 2690 MHz (US band 41/n41). Usable range is about 1820 to 2780 MHz; the 1800-1840 and 2200-2240 steps can't be tuned. Wider scans refresh each part less often. With two S3s it goes to the analyzer (`cell-hi`) only |
| `--cell-gain 60` | Receiver gain index (or `auto`) | Higher hears weaker signals but can be overloaded ("clipped") by a nearby router. 60 is the tested default; below 60 the cell bands lose sensitivity quickly |
| `--cell-duty auto` or `--cell-duty -42` | How loud a MHz must be to count as "busy" | `auto` (default) is the noise floor + a margin (12 dB from the current calibration). A fixed dBFS value is the alternative if `auto` reads busy when idle |
| `--cell-dwell 1880:20:120` | Stop scanning and watch one channel (1880 MHz, 20 MHz wide) for 120 s | For telling a phone call from data on a phone's uplink channel. Analyse afterwards with `sss dwell <recording>`. With two S3s the watcher dwells and the analyzer keeps scanning |
| `--watch 1850:1915:40` | Two S3s only: the band `cell-lo` watches all the time, 2.4 GHz off on that board | The default is the PCS uplink (US bands 2 and 25). `--watch off` makes both S3s do the same thing, as with one board. With only one S3 this option does nothing: that board does everything |

**Start-up behaviour**

| Option | What it does |
| --- | --- |
| `--no-auto` | Skip auto-setup (the 4.5 s router search). Starts faster |
| `--no-cal` | Don't send the saved calibration |
| `--cal <file>` | Send a different calibration file |
| `--no-record` / `--data <folder>` | Recording off / somewhere else |
| `--duration 600` | Stop by itself after 600 s |

Order matters: the S3 roles are sent first, then calibration, auto-setup and the watcher's band, then
your options, so **your options always win**.

**Display options**

| Option | Command | What it does |
| --- | --- | --- |
| `--port 8765` | serve | Web port (0 = any free one) |
| `--host 0.0.0.0` | serve | Let other computers on the network open the dashboard (no password: trusted networks only) |
| `--no-browser` | serve | Don't open a browser |
| `--window 600` | serve | Seconds of history kept on the page |
| `--bin 2` | serve | Seconds per column of the waterfall |
| `--replay <file> --speed 10` | serve | Replay a recording, 10× faster |
| `--age 60` | monitor | Drop devices not heard for 60 s |
| `--rows 25` | monitor | Rows per table |

**Report options** (`sss report`): `-o out.html` to choose the file name, `--bin 1` for the starting
time resolution in seconds, `--max-rows 800` for the most columns (it coarsens the bins until they
fit).

**Timeline options** (`sss timeline`): `--step 10` seconds per line, `--top 5` transmitters per line.

### 8.2 Commands you send to a board directly

Stop `sss serve` / `sss monitor` first. Then:

```bash
sss send <board> <command>
```

The board answers `ACK` (done) or `ERR` (refused, with a reason). Commas or spaces both work:
`sss send wifi CH,6` and `sss send wifi CH 6` are the same.

Settings sent this way last until the board resets or is unplugged. `sss serve` and `sss monitor`
re-send the calibration and auto-setup each time they start, so those settings replace anything you
sent by hand. For a lasting change, use start-up options or calibration.

**Any board**

| Command | Effect |
| --- | --- |
| `PING` | Answers `ACK,PING`: is it alive? |
| `VER` | Name, board, firmware version, MAC |
| `STAT` | Counters (lines sent, lines dropped, resets...) |

**Wi-Fi board (`wifi`)**

| Command | Effect |
| --- | --- |
| `CH,6` | Stay on channel 6 |
| `HOP,200,ALL` | Hop every channel, 200 ms each (`24`, `5`, or `1:6:11` instead of `ALL`) |
| `AHOP,100,1000,ALL` | Adaptive hopping, 100 to 1000 ms (the power-on default) |

**S3 board (`cell-hi` / `cell-lo`)**

| Command | Effect |
| --- | --- |
| `SCAN,1840,2700,40` | Continuous scan range and step (MHz). `SCAN,off` / `SCAN,on` pause or resume it |
| `SURVEY,1800,2800,10` | One-off scan of any range, then back to normal |
| `ISM,off` / `ISM,on` | Stop or start measuring the 2.4 GHz band |
| `GAIN,60` / `GAIN,auto` | Main receiver gain |
| `GAIN,44,ism` | Gain for the 2.4 GHz captures only (`same` = same as main) |
| `DUTY,auto,12` / `DUTY,-42` | "Busy" threshold: floor + 12 dB, or a fixed dBFS level |
| `DWELL,1880,20,60` / `DWELL,off` | Watch one channel for 60 s / stop |
| `LIST,1962500:65000,2155000:90000` then `SWEEP,on` | Measure the power of specific carriers (kHz centre:kHz width) |
| `ISMPLAN,default` | Put the 2.4 GHz captures back to the built-in plan (auto-setup normally sets this) |
| `ROLE,cell-lo` | Rename the board (until reset) |
| `USJ` | Get ready for flashing (section 4.3) |

Examples:

```bash
sss send cell-hi GAIN,44,ism
```

```bash
sss send wifi STAT
```

```bash
sss raw cell-hi --hide T
```

The full list, with every detail, is in [protocol.md](protocol.md#commands-host--board).

### 8.3 Which lever for which problem

| You want to... | Do this |
| --- | --- |
| Watch one Wi-Fi network closely | `sss serve --wifi-ch <its channel>` |
| See more of the cellular bands | `sss serve --cell-scan 1840:2700:40` |
| Stop a nearby router overloading the S3 | Lower the 2.4 GHz gain: `sss send cell-hi GAIN,44,ism`, or rerun calibration (section 10). Auto-setup already centres a capture on the router |
| Stop quiet bands reading as busy | Raise the margin: `sss send cell-hi DUTY,auto,14`, or use `--cell-duty -42` |
| Start faster | `--no-auto` |
| Look at an old session | `sss serve --replay data/<file>` or `sss report data/<file>` |
| Show the dashboard on another computer | `sss serve --host 0.0.0.0`, then open `http://<this computer's IP>:8765/` |
| Tell if a phone is on a call | `sss serve --cell-dwell <uplink MHz>:20:120`, mark when the call starts, then `sss dwell data/<file>` (rules not yet tested on a real call) |

## 9. Harder levers: changes that need a rebuild

These change the boards' power-on defaults. You rarely need them: almost everything above can be set
from the host at start-up instead.

**S3 board (`dfsweep`)**: pass options on the build command line as
`-DCONFIG_APP_<NAME>=<value>`, then reflash (section 4.3). From `firmware/dfsweep/Kconfig`:

| Option | Default | Meaning |
| --- | --- | --- |
| `APP_RX_GAIN` | 60 | Main gain at power-on |
| `APP_ISM_GAIN` | 48 | 2.4 GHz gain at power-on |
| `APP_DUTY_MARGIN_DB` | 10 | "Busy" margin above the floor |
| `APP_SCAN_START_MHZ` / `APP_SCAN_STOP_MHZ` / `APP_SCAN_STEP_MHZ` | 2496 / 2690 / 40 | Power-on scan range |
| `APP_SCAN_AT_BOOT` / `APP_ISM_AT_BOOT` | y / y | Scan / 2.4 GHz captures on at power-on |
| `APP_ISM_CENTRE1_MHZ` / `APP_ISM_CENTRE2_MHZ` | 2421 / 2462 | Default 2.4 GHz capture centres |
| `APP_ISM_40MSPS` | off (80 MS/s) | Slower 2.4 GHz captures |
| `APP_DWELL_DEFAULT_S` | 60 | Default `DWELL` length |
| `APP_CYCLE_MIN_MS` | 0 | Minimum loop time, to slow the data rate |

Example:

```powershell
python -m west build --pristine -d build-dfsweep -b xiao_esp32s3/esp32s3/procpu firmware/dfsweep -DCONFIG_APP_ISM_GAIN=44
```

**Wi-Fi board (`rx-wifi`)**: the adaptive-hop weighting (`ADAPT_REF_FPS`, 25 frames/s) and the
power-on hop setting are constants in `firmware/rx-wifi/main/main.c`. Change, rebuild, reflash.

**Host software**: the "typical level" windows (15 s windows, 10-minute baseline) are in
`host/sss/activity.py`; the call/data/idle rules in `host/sss/dwell.py`; the calibration rules in
`host/sss/calibrate.py`. These are Python; no reinstall is needed after editing.

## 10. Calibration

Calibration measures your actual RF set-up and picks the S3's main gain, 2.4 GHz gain and "busy"
margin. It takes about 4 minutes. It needs an S3 board to choose anything; the Wi-Fi and BLE boards
are measured too, if connected, but only for the record.

```bash
sss calibrate --setup "bench: DevKitC PCB antenna, indoors"
```

- `--setup` is a free-text description of what's connected. It is saved with the results, so make it
  specific.
- Results go to `calibration/<date>-<time>.json` and `.md` (a readable summary) at the repo root.
- Add `--apply` to also make it the calibration that `serve` and `monitor` send at every start
  (`calibration/current.json`).

The current calibration was made on the bench set-up (DevKitC, small antennas, no LNA): main gain 60,
2.4 GHz gain 44, margin 12 dB. **Redo it once the real antenna, LNA and splitter are connected**; a
stronger antenna will make router overload worse. The step-by-step procedure for the real system
(terminated input first, then on the antenna, then with the motor running) is in
[calibration.md](calibration.md#redo-procedure-real-system).

Things to do before calibrating: power everything as in normal use, turn off the Pi's own Wi-Fi and
Bluetooth, and keep phones near the antenna idle.

`sss calibrate` uses the first S3 board it finds. With two, unplug one and run it once per board.

## 11. Running on the Raspberry Pi

1. Raspberry Pi OS Lite 64-bit with Python 3.11.
2. Clone the repo and install the host software as in section 5 (Linux steps, including the `dialout`
   group).
3. Plug the boards into the Pi's USB ports (or a powered hub).
4. Turn off the Pi's own Wi-Fi and Bluetooth so they don't swamp the receivers next to them. Use
   Ethernet.
5. Start the dashboard so a laptop on the same network can view it:

   ```bash
   .venv/bin/sss serve --host 0.0.0.0 --no-browser
   ```

6. On the laptop, open `http://<Pi's IP address>:8765/`.

The page has no password. Only use `--host 0.0.0.0` on a network you trust.

Build and flash the boards on a PC first (section 4); the firmware steps have only been used on
Windows.

## 12. Troubleshooting

| Problem | Try |
| --- | --- |
| `sss ports` finds nothing | Check the cable carries data. Try `sss ports --all-ports`. Close anything else that has the port open (`idf.py monitor`, a serial terminal, another `sss`). On Linux, check you're in the `dialout` group |
| A board is listed as "silent or busy" | Another program has the port, or the board isn't running the firmware. Reflash it |
| A board shows as `cell-hi@...` | Three or more S3 boards: the first two become `cell-hi` and `cell-lo`, the rest keep their serial number in the name and get the same settings as the analyzer |
| `sss send` says "no board with rx_id" | `sss serve` / `monitor` is still running and holding the port, or the board isn't plugged in |
| A C5 board keeps restarting (`rst=14` in its counters) | Weak USB power. Use a powered hub |
| Can't flash the XIAO S3 | Hold BOOT, tap RESET, release BOOT, then flash; press RESET after (section 4.3) |
| Can't flash a C5 | Hold BOOT while plugging it in, then flash |
| `west build` fails with "ninja: build stopped: subcommand failed" right after "Generating files from ... zephyr.elf" | The `west`/`esptool` launchers point at a moved virtual environment. Run `python -m pip install --force-reinstall --no-deps west esptool` and use `python -m west` |
| Build fails looking for `librftest.a` | Run `west blobs fetch esp-sdr-zephyr`, or build with `-DCONFIG_ESP_SDR_RFTEST=n` |
| Gain commands answer `ERR,GAIN,notsup` | The S3 firmware was built without `librftest.a`. Rebuild with the blob |
| The 2.4 GHz band looks flat-topped or everything reads busy | The router is overloading the S3. Lower the 2.4 GHz gain or recalibrate (section 8.3) |
| Quiet bands read 10-30 % busy | Raise the duty margin or use a fixed threshold (section 8.3) |
| Dashboard won't open / port in use | Another `sss serve` is running, or use `--port 0` for any free port |
| Odd characters in SSIDs or device names | Harmless: emoji in names are replaced when the console can't show them |

To see exactly what a board is sending:

```bash
sss raw wifi --hide T,W
```

## 13. What is not working yet

- **Direction finding** (antenna bearing per signal): the rotating base board and its firmware aren't
  in the repo yet, so nothing is tagged with a direction.
- **Lamp output board**: not in the repo yet.
- **802.15.4 (Zigbee/Thread)** on the BLE board: not implemented. BLE covers legacy advertising only,
  not Bluetooth 5 extended advertising.
- **Absolute power**: the S3 reports dBFS (relative to its own full scale), not dBm. Compare a band
  with itself over time, not one band against another. Wi-Fi/BLE RSSI is at the board's input, not the
  antenna.
- **Cellular coverage**: only about 1.8 to 2.8 GHz (PCS, AWS, WCS, n41). The 600-900 MHz bands are out
  of reach of the ESP32-S3.
- **Call detection** (`sss dwell`): the rules haven't been checked against a real phone call yet.
- **Calibration** was done on the bench only.

## 14. Hardware build files

Each folder under `hardware/` holds manufacturing outputs alongside the design sources:

| Part | Folder | What to send / use |
| --- | --- | --- |
| Log-periodic antenna, 0.8-6 GHz | `hardware/antenna-logper/` | Gerbers zip and BOM under `PROJECT_FILES/ECAD/.../_EXPORTED_*`; case STLs under `PROJECT_FILES/MCAD/.../_STL_EXPORTED/`. ByTechLab design, see its LICENSE.md |
| LNA board (PMA2-63LN+), with and without T/R switches | `hardware/lna-tr-board/` | `PMA2_63LN_LNA*/fab/` Gerbers and drill files, DigiKey BOM `.xlsx`, and `Soldering Guide LNA T R Board.pdf` |
| 1:4 Wilkinson splitter | `hardware/divider-wilkinson-1x4/` | `kicad/*.gbr` Gerbers, `bom.csv` / BOM `.xlsx`, `kicad/schematic.pdf` |
| 2.4 GHz PA (SKY65900) | `hardware/pa-sky65900/` | `kicad/` project, ADS sims and the datasheet PDF |
| Lamp mechanics | `hardware/mechanical/` | `*_print.stl` / `.3mf` for 3D printing, `*.dxf` for laser-cut acrylic panels, `spectrum_lamp_assembly.step` for the full assembly, `preview_*.png` to see it |

These files are stored with Git LFS. If they open as tiny text files, run `git lfs pull`.
