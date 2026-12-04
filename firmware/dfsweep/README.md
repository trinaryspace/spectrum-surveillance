# dfsweep (R3/R4: `cell-lo` / `cell-hi`)

Zephyr application for a **XIAO ESP32-S3** that uses the
[esp-sdr](https://github.com/cyber-murmel/esp-sdr-zephyr) library to measure the RF power of
cellular downlink carriers and of the 2.4 GHz ISM band, and streams it as text records
(`../../docs/protocol.md`) over the board's USB port, a USB CDC-ACM serial port.

With no commands from the host it streams, over and over:

- a **survey of 2496 to 2690 MHz** (US B41/n41 TDD) in 40 MHz steps at 80 MS/s, as `E` records
  (1 MHz bins: mean, peak, duty);
- the **2.4 GHz ISM band**, 2400 to 2484 MHz, as two 40 MS/s captures centred on 2421 and
  2462 MHz, as `E` records;
- `T` every 100 ms, `N` every 5 s, `H` every 10 s and whenever a host opens the port.

`SWEEP,on` adds `C` records (power of each carrier in a list; by default the whole US PCS, AWS
and B41/n41 downlink bands), and `SURVEY` runs a one-off survey of any range.

Since 0.2.0:

- **Per-step duty floor.** `DUTY,auto` compares each step against its own noise floor, not one floor
  for the whole scan, so a quiet band reads ~0 % busy wherever the receiver's response sits.
- **ISM gain.** The two ISM steps run at their own gain (index 48 by default, `GAIN,<n>,ism`), so a
  nearby access point does not clip the ADC while the cell bands keep gain 60.
- **`DWELL,<f_mhz>,<bw_mhz>[,<s>]`** suspends the loop and captures one frequency back to back
  (default 60 s), one `P` record per capture: power in 16 time slices and the occupied 1 MHz bins.
  It is for telling a phone's voice call (a narrow burst every 20 or 40 ms) from data (wide,
  irregular) on its uplink channel; `sss dwell <recording>` does the analysis. `DWELL,off` ends it.

The receiver is the S3's Wi-Fi radio: no calibration in dBm, only **dBFS** (relative to the
10-bit ADC's full scale) at a fixed gain index. Compare levels between frequencies, over time and
between boards with the same gain; do not read them as absolute power.

## Build

From the esp-sdr west workspace (`esp32-sdr-zephyr/` here, or the repo root after
`west init -l firmware`; blobs: `west blobs fetch hal_espressif` and
`west blobs fetch esp-sdr-zephyr`):

```
west build --pristine -d build-dfsweep -b xiao_esp32s3/esp32s3/procpu <repo>/firmware/dfsweep
```

No sysbuild: like `apps/capture` this is a simple-boot image (no MCUboot, no USB DFU), so a
single `west flash` writes everything. The binary is `build-dfsweep/zephyr/zephyr.bin`
(simple boot, flashed at offset 0x0; `zephyr.elf` for debugging).

The build calls `esptool` from `PATH` (Zephyr's ESP32 post-link step). In a virtualenv that
was moved after it was created, the `west.exe` / `esptool.exe` launchers still point at the old
location and fail silently ("ninja: build stopped: subcommand failed" right after "Generating
files from ... zephyr.elf"). Run west as `python -m west`, and either reinstall the launchers
(`python -m pip install --force-reinstall --no-deps west esptool`) or put a directory first on
`PATH` with an `esptool.cmd` containing `@"<venv>\Scripts\python.exe" -m esptool %*`.

Without the `librftest.a` blob, build with `-DCONFIG_ESP_SDR_RFTEST=n`: the receiver then runs
on the hardware AGC and records report `gain_idx` -1.

Other build options are in `Kconfig` (gain at boot, filter, burst length, boot survey range,
ISM centres, TDD band and bursts, duty margin). Pass them as `-DCONFIG_APP_...=...`.


## Boards

| Board | Build target | Records port | Logs / flashing |
| --- | --- | --- | --- |
| XIAO ESP32-S3 (final) | `xiao_esp32s3/esp32s3/procpu` | USB-C (CDC-ACM 2fe3:0005) | UART0 on D6/D7; flash via BOOT+RESET or `USJ` |
| ESP32-S3-DevKitC-1 N16R8 (bench) | `esp32s3_devkitc/esp32s3/procpu` | the "USB" connector (CDC-ACM 2fe3:0005) | the "UART" connector (CH343): logs at 115200 and normal auto-reset flashing |

Same source for both; only `boards/<board>.overlay` differs. Bench build and flash of the DevKitC:

```
cd <esp-sdr west workspace>
python -m west build --pristine -d build-dfsweep-devkitc -b esp32s3_devkitc/esp32s3/procpu <repo>/firmware/dfsweep
esptool --chip esp32s3 -p <UART COM port> -b 921600 write_flash 0x0 build-dfsweep-devkitc/zephyr/zephyr.bin
```

First bench run (DevKitC PCB antenna, residential, US): 52 steps/s, 135 ms per cycle, no dropped lines or
tuning errors. Against a quiet 2700-2780 MHz reference, AWS downlink and n41 sat several dB above the floor;
PCS was near the floor (the PCB antenna is tuned for 2.4 GHz).

## Flash

The app moves the USB port from the chip's USB-Serial-JTAG to the USB OTG controller, so once
it runs the PC sees the CDC-ACM port and esptool cannot reset the board by itself. Either:

1. hold **BOOT**, tap **RESET**, release BOOT: the ROM bootloader's USB-Serial-JTAG port
   appears; then
   ```
   west flash -d build-dfsweep --esp-device COMx
   ```
   (or `esptool --chip esp32s3 -p COMx write_flash 0x0 build-dfsweep/zephyr/zephyr.bin`),
   and press RESET afterwards; or
2. send `USJ` to the running app: it hands the PHY back to the USB-Serial-JTAG, the CDC-ACM
   port disappears and a USB-Serial-JTAG port appears, on which `west flash` resets the chip
   normally.

Since 0.3.1 `USJ` first takes the device off the bus for 200 ms, so a host behind a hub (the
Pi) sees the CDC-ACM port go and enumerates the USB-Serial-JTAG port, about 0.8 s after the
`ACK`. Before 0.3.1 the Pi never noticed the switch: the CDC-ACM port stalled every request
("Broken pipe") until `sudo usbreset <bus>/<dev>` re-enumerated it. Remote flash from the Pi
(bench, 2026-12-03: about 9 s per board, write to back as dfsweep):

```
# on the Pi; SER is the board's USB serial, e.g. 1CDBD45B0B60, and the USB-Serial-JTAG
# port is named after the same digits as a MAC, 1C:DB:D4:5B:0B:60
sss send SER USJ --port /dev/serial/by-id/usb-Zephyr_Project_ESP-SDR_dfsweep_SER-if00
python -m esptool --chip esp32s3 -p /dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_MAC-if00 \
  -b 921600 write-flash 0x0 zephyr.bin
```

esptool resets the board into the new image; it is back as dfsweep about 1.5 s later. Run
esptool as `python -m esptool`: in a venv the `esptool` launcher can import its own
`esptool.py` script instead of the package. The board's output stays off until a line arrives
on a freshly opened port, so the reply to that first line is lost: `sss send` above prints no
`ACK`, but the `USJ` still runs. Send `PING` first when the reply matters, as `sss txload` does.

The Pi must be on its own supply (5 V, 3 A). Powered from a PC's USB port with the boards on it,
it logged undervoltage, enumerated the boards after a reset only partly (descriptor reads timing
out) and rebooted when a hub reset powered all of them up at once.

The records port is the CDC-ACM port (VID:PID 2fe3:0005, product "ESP-SDR dfsweep", like the
esp-sdr apps). Logs and `printk` go to UART0 (D6 = TX, D7 = RX, 115200 8N1), never to the
records port.

## Commands

Lines as in `docs/protocol.md`; every command answers `ACK` or `ERR`. `ERR` reasons: `unknown`,
`args`, `busy` (job queue full), `full` (carrier list), `notsup`, `range`, `noradio`; `TX` adds
`band`, `oob`, `empty`, `tune`, `begin`, `start`.

| Command | Effect | Answer |
| --- | --- | --- |
| `PING` | | `ACK,PING` |
| `VER` | | `H` |
| `STAT` | | `N` |
| `ROLE,<cell-lo\|cell-hi>` | rx_id in `H` (RAM only, default `cell-hi`) | `ACK,ROLE,...`, then `H` |
| `SURVEY,<f_start_mhz>,<f_stop_mhz>[,<step_mhz>]` | One survey of [start, stop) in steps of `step` (1 to 40 MHz, default 40), `E` records for every step, run between two steps of the loop | `ACK,SURVEY,<start>,<stop>,<step>` after the last `E` |
| `SCAN,<on\|off>` | Continuous survey in the loop on or off (default on) | `ACK,SCAN,...` |
| `SCAN,<f_start_mhz>,<f_stop_mhz>[,<step_mhz>]` | Set the continuous survey range and turn it on (default 2496, 2690, 40) | `ACK,SCAN,...` |
| `LIST,<f_khz>:<bw_khz>,...` | Replace the carrier list (up to 16, bw 1 to 200000 kHz); `LIST` alone empties it | `ACK,LIST,<n>` |
| `LIST,+,<f_khz>:<bw_khz>,...` | Append to the list | `ACK,LIST,<n>` |
| `SWEEP,<on\|off>` | `C` records for the list in the loop (default off) | `ACK,SWEEP,...` |
| `ISM,<on\|off>` | ISM band captures in the loop (default on) | `ACK,ISM,...` |
| `GAIN,<idx\|auto>` | Fixed receive gain index (0 to the PHY's max) or the AGC; applied between two steps | `ACK,GAIN,<idx\|auto>`, `ERR,GAIN,notsup` without librftest, `ERR,GAIN,range` |
| `DUTY,<auto\|dbfs>` | Duty threshold: tracked noise floor + 6 dB (default), or a fixed level per 1 MHz bin in dBFS (-150 to 10) | `ACK,DUTY,...` |
| `USJ` | Hand the USB port to the USB-Serial-JTAG (for esptool) until the next reset | `ACK,USJ` |
| `TX,<mode>,...` / `TX,off` | Transmit in the 2.4 GHz ISM band only (0.3+), see [Transmit](#transmit) | `ACK,TX,<mode>,...` when it starts, `ACK,TX,off,<ms>` when it ends |
| `TXW,<index>,<hex>` | Upload part of a custom waveform (0.3+), see [Transmit](#transmit) | `ACK,TXW,<index>,<count>` |

The default carrier list is `1962500:65000` (PCS DL 1930 to 1995), `2155000:90000` (AWS DL 2110
to 2200) and `2593000:194000` (B41/n41 2496 to 2690). Replace it with real carriers once the
survey shows where they are. The host tool caps a command line at 127 bytes: about eight carriers
per `LIST`, more with `LIST,+,...`.

A loop cycle is: continuous survey (if on), carrier list (if `SWEEP,on`), ISM (if on). Queued
`SURVEY` and `GAIN` jobs run between steps.

## Transmit

Firmware 0.3+ (`CONFIG_APP_TX`, on by default; build with `-DCONFIG_APP_TX=n` for an image that
cannot transmit). The board loops one period of a waveform through the TX DAC at 80 MS/s around an
LO on a whole MHz, gapless, until the time is up, `TX,off`, or a new `TX` replaces it. The loop
stops measuring meanwhile; a running `DWELL` ends when a `TX` arrives. The front end is back in RX
when it ends.

**Band lock.** A component at baseband offset +f also leaves an IQ image at -f, and the LO leaks
through, so every |f| the waveform holds must satisfy `LO +- |f|` inside 2400.5 to 2483.0 MHz
(the band less a 0.5 MHz guard, `CONFIG_APP_TX_GUARD_KHZ`), and |f| <= 20 MHz
(`CONFIG_APP_TX_MAX_OFFSET_KHZ`, so the DAC's own images at f +- 80 MHz land in the analog
filter's stop band). An LO near 2442 allows the full +-20 MHz; at 2405 only +-4.5 MHz. Anything else
gets `ERR,TX,band`. The check covers the waveform as synthesised, not the analog chain: harmonics
and the PA's own spurs are not limited by it, so check the output on an analyzer.

**Power.** Steps 0 (weakest, the default) to 17 of the vendor PHY's TX power ladder; relative, not
dBm. The library does not limit power beyond the weakest step: start cabled into an attenuator or a
dummy load. Over the air, US Part 15 (15.249) allows a non-spread-spectrum signal only about
-1 dBm EIRP (50 mV/m at 3 m), so measure the absolute power before radiating.

| Command | Waveform |
| --- | --- |
| `TX,tone,<lo_mhz>,<off_khz>,<ms>[,<power>]` | CW at LO + offset (signed; 0 = the LO itself). Offsets fall on a 5 kHz grid (one 16000-sample, 200 us period); the ACK gives the one used |
| `TX,chirp,<lo_mhz>,<f0_khz>,<f1_khz>,<period_us>,<ms>[,<power>]` | Triangle sweep f0 to f1 and back, one period of 4 to 204 us. f1 moves slightly so a period holds whole cycles (no phase step at the wrap; ACK gives it). The band check adds the sweep's spill, sqrt(2 B / T) + 2 / T, beyond f0 and f1 (-40 dBc or better) |
| `TX,noise,<lo_mhz>,<bw_khz>,<ms>[,<power>]` | Flat noise-like band of width bw centred on the LO: equal tones every 19.53 kHz at random phases (one 4096-sample, 51.2 us period), no tone at the LO. Peak-to-average 7 to 9 dB |
| `TX,custom,<lo_mhz>,<n>,<ms>[,<power>]` | The waveform uploaded with `TXW`, first `n` samples (a power of two, 256 to 4096). Refused with `ERR,TX,oob=<dB>` if more than -30 dBc (`CONFIG_APP_TX_OOB_DBC`) of its power lies beyond the allowed offset (from its FFT) |
| `TX,off` | Stop |

`<ms>` is 1 to 60000 (`CONFIG_APP_TX_MAX_MS`). Tone, chirp and noise peak at 400 of 511
(`CONFIG_APP_TX_AMP`).

`ACK,TX,<mode>,<lo_mhz>,<detail>,<n>,<ms>,<power>` when it starts, where `<detail>` is the tone
offset in Hz, the chirp's `f0_hz,f1_hz`, the noise bandwidth in Hz, or the custom waveform's power
beyond the allowed offset in dBc; `n` is the period in samples. `ACK,TX,off,<elapsed_ms>` when it
ends (at once if nothing was running). `ERR,TX,<reason>`: `args`, `range` (ms, power, n or period),
`band`, `oob=<dB>`, `empty` (custom waveform all zero), `noradio`, `tune`, `notsup`, `begin` /
`start` (the DAC did not start).

**Custom waveforms.** `TXW,<index>,<hex>` writes samples from `index` on, 5 hex digits each: the raw
DAC word, Q in bits 19:10 and I in bits 9:0, each 10-bit two's complement (+-511). Up to 23 samples
per line (127-byte limit); the buffer keeps its contents (RAM only) until overwritten. From the
host, `sss txload <rx_id> <file> [--lo MHZ --ms MS --power P]` uploads one period from a `.npy`
(complex, or N x 2) or a two-column I Q text/`.csv` file, scales normalised samples to a peak of
400, checks the band lock as the board does, and with `--lo` starts `TX,custom`. Anything periodic
fits: one period of 3.2 to 51.2 us, any modulation within the offset the LO allows.

## Records

### `C`: one carrier

`C,t_us,f_khz,bw_khz,p_dbfs,gain_idx,clipped` as in `docs/protocol.md`.

- `t_us`: time of the first burst.
- `p_dbfs`: power in [f - bw/2, f + bw/2] with one decimal, from the Welch spectrum (Hann
  window, 256-point FFT segments, no overlap; 16 segments per 4096-sample burst; 312.5 kHz FFT
  bins at 80 MS/s). FFT bins partly in the band count with their overlap. The FFT bins at the LO
  (DC and LO leakage, `|k| <= 1`, +-469 kHz) are left out and the band's power is extrapolated
  from the rest of it (the measured part's mean density times the full width). DC is removed
  before the FFT.
- A carrier wider than one capture (38 MHz at 80 MS/s: +-20 MHz usable, less 1 MHz for the LO's
  rounding to whole MHz) is cut into equal pieces, one LO position each, and their powers add.
- `gain_idx`: the fixed index, -1 under the AGC.
- `clipped`: samples with I or Q at the ADC rail (|v| >= 511) in a burst, the largest over the
  bursts of the carrier. Counts the whole 80 MHz capture, not only the carrier: a strong signal
  near the carrier can clip it too.
- **TDD (B41/n41, 2496 to 2690 MHz)**: each piece takes 8 bursts (51 us each), spread over about
  25 ms by the processing between them (several 2.5 / 5 ms TDD periods), and keeps the
  **75th percentile** of the 8 band powers (the 6th lowest). Bursts that fall into uplink slots
  or guard periods read low and do not count unless most of them do; downlink slots, which
  take most of the frame in the usual US patterns, set the value. A nearby phone transmitting
  uplink in the same channel reads high; the 75th percentile rejects it only when it fills
  fewer than a quarter of the bursts.

### `E`: 1 MHz bins

`E,t_us,f0_khz,bin_khz,n,p_mean_hex,p_peak_hex,duty_hex`, `bin_khz` always 1000. Bin `i`
covers [f0 + i, f0 + i + 1) MHz. One record per step and at most 32 bins (the 255-byte line
limit): a step of more bins is split into consecutive records of equal size, each with its own
`f0_khz`. `t_us` is the time of the step's first burst.

Each array has `n` bytes, two lowercase hex digits each:

| Array | Byte `v` | Meaning |
| --- | --- | --- |
| `p_mean_hex` | `v = round(2 * (dBFS + 128))`, 1 to 255 | Mean power in the 1 MHz bin over every FFT segment of the step, dBFS = v / 2 - 128 (-127.5 to -0.5 dBFS, 0.5 dB steps, saturating) |
| `p_peak_hex` | same | Highest single-segment power in the bin (3.2 us segments at 80 MS/s, 6.4 us at 40 MS/s) |
| `duty_hex` | `v = round(255 * duty)` | Fraction of segments whose power in the bin exceeded the duty threshold |
| all | `0` | No data: less than half of the bin was measured (beyond the capture's span, or the step failed) |

Powers are per 1 MHz bin (not per Hz or per FFT bin). A bin is the sum of the FFT bins (or
parts of them) inside it, scaled up when part of it is left out (LO guard, span edge); bins at
the LO of a step are therefore estimated from about half their width.

The duty threshold is the tracked noise floor + `CONFIG_APP_DUTY_MARGIN_DB` (6 dB), or the
fixed level set with `DUTY,<dbfs>`. The floor is the 25th percentile of a step's bin means,
followed at once when lower and rising by at most 0.05 dB per step, one tracker per sample rate,
reset by `GAIN`. Noise alone exceeds floor + 6 dB in well under 1 % of segments. The very first
step after boot or a gain change has no floor yet and reports duty 0.

Steps:

- **Survey** (`SCAN`, `SURVEY`): windows [start + k step, start + (k + 1) step), the last one cut
  at stop; LO at the window's centre (rounded down to whole MHz), 80 MS/s, bins up to +-20 MHz
  from the LO. In the TDD band each step takes 4 bursts and all their segments feed mean, peak
  and duty: duty then shows the TDD downlink share.
- **ISM**: LO 2421 MHz for [2400, 2442) and 2462 MHz for [2442, 2484), 40 MS/s (156.25 kHz FFT
  bins, +-234 kHz LO guard). A 40 MS/s capture spans exactly +-20 MHz, so bins 2400, 2441,
  2482 and 2483 MHz (offsets 20 to 21 MHz) read 0 (no data); the records carry 42 bins each,
  2 x 21.

### `N` counters

`lines`, `odrop`, `cmds` as in the protocol, plus:

| Key | Meaning |
| --- | --- |
| `nohost` | Lines discarded because no host had the port open (DTR low) |
| `steps` | LO positions measured (survey/ISM steps, carrier pieces), total |
| `sps` | Steps per second over the last 5 s |
| `caps` | Bursts captured, total |
| `tune_err` | Retunes that failed (`-ERANGE`: VCO outside its window); the step is skipped |
| `cap_err` | Captures that failed (`-ETIMEDOUT`) |
| `tune_us` | Duration of the last retune, us |
| `dsp_us` | Processing of the last burst (spectrum, bins), us |
| `cyc_ms` | Duration of the last loop cycle, ms |

`odrop` counts lines dropped because the 8 KiB output buffer was full (host not reading). There
is no `heap` counter (the ESP-IDF version reports one).

## Step rate

From the code (not measured on hardware yet; `tune_us`, `dsp_us`, `cyc_ms` and `sps` report it):

- Retune: `esp_sdr_set_freq()` runs the PHY's channel setup and a fixed 3000 us settle
  busy-wait, so at least 3 ms, probably 3.5 to 5 ms. Same-frequency steps skip it.
- Capture: 51 us (4096 samples at 80 MS/s) or 102 us (40 MS/s).
- Processing: 16 Hann-windowed 256-point complex FFTs in C from IRAM (about 150 us each on the
  S3 at 240 MHz per `doc/hardware-quirks.md`) plus unpacking and binning, about 3 ms per burst.
- Output: 2 `E` lines (about 140 to 230 bytes) per step.

So a single-burst step takes about 7 to 8 ms (about 130 steps/s at most); a 4-burst TDD survey
step about 16 ms; an 8-burst TDD carrier piece about 28 ms. The boot loop (5 TDD survey steps +
2 ISM steps) is about 95 ms per cycle: about 10 cycles/s, about 75 steps/s, about 30 KB/s of
records. With `SWEEP,on` and the default list (2 + 3 single-burst pieces, 6 TDD pieces) a cycle
grows by about 200 ms. `CONFIG_APP_CYCLE_MIN_MS` caps the cycle rate if the record volume is too
high. Every thread stays bounded: the loop runs at the lowest priority, the heartbeat and
command threads preempt it during retunes and FFTs, and no output call waits for the host.

## Known limitations

- **Tuning range**: esp-sdr tunes 100 to 6000 MHz in the API, but the S3's PLL locks only
  about 1.8 to 2.8 GHz (one S3 measured 1828 to 2781 MHz without `-ERANGE`, 1817 to 2793 MHz on
  air). Below 2210 MHz the LO runs through the 5/6 divider, with much larger LO leakage (a
  DC of about +250/-130 counts was seen at 1900 MHz) and less ADC headroom. PCS (1930 to 1995)
  and AWS (2110 to 2200) are inside the range but not verified; steps that return `-ERANGE`
  are skipped and counted in `tune_err`. Anything below about 1.8 GHz (700/850 MHz bands,
  AWS uplink, ...) is out of reach.
- **TDD**: B41/n41 is time-division duplex. One 51 us burst can land in an uplink slot or a
  guard period; `C` uses the 75th percentile of 8 bursts, survey `E` steps 4 bursts (see
  above). Nearby phones transmitting in the same band (uplink) are indistinguishable from
  downlink at this level: TDD powers are "the channel's busy level", not downlink only.
- **Antenna**: a 2.4 GHz rod antenna is resonant near 2.45 GHz. At 1.9 and 2.1 GHz it is
  mismatched (and its pattern changes); expect several dB to tens of dB less than a matched
  antenna, frequency dependent. Compare a carrier with itself over time, not PCS against n41.
  n41 at 2.5 to 2.7 GHz is close enough to be usable.
- **Strong Wi-Fi**: the gain is one index for every band. A fixed index high enough for
  cell downlink can clip on a nearby access point in the ISM steps (`clipped` shows it only in
  `C`; in `E` it shows as a flat-topped, raised spectrum). Tune with `GAIN` on hardware.
- **No absolute calibration**: dBFS at a gain index; the analog filter (51 MHz setting, code 4)
  and the 40 MS/s decimation filter roll off towards the step edges (not corrected), and the
  receiver's noise floor differs between the divided and the direct LO.
- **Edges of 40 MS/s captures**: the radio's decimation filter's response near +-20 MHz is not
  characterized; ISM bins next to 2401, 2440, 2443 and 2481 MHz may read low.
- **Radio commands wait for the loop**: `SURVEY` and `GAIN` run after the current survey step
  or carrier (about 16 ms for a TDD survey step, about 170 ms for the default 194 MHz n41
  carrier) or the ISM pair; the other commands apply at once and take effect at the next step
  or cycle.
- **ROLE** is not stored: after a reset the board is `cell-hi` again.
- Flashing needs BOOT/RESET or the `USJ` command (no MCUboot/DFU in this image).
