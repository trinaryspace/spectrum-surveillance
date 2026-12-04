# ESP → host record protocol

Single source of truth for every line the receivers send and every command they accept.
Firmware: `firmware/common/proto`. Host: `host/sss/proto.py`. Change all three together.

## Line rules

- ASCII, fields separated by `,`, terminated by `\n` (a preceding `\r` is ignored). Max 255 bytes.
- Field 1 is the record type, field 2 is the sender's clock in microseconds since boot (`t_us`, unsigned 64-bit).
- Free text (SSIDs, BLE names) is sent as lowercase hex so commas and non-ASCII bytes never break a line.
- MAC addresses are `aa:bb:cc:dd:ee:ff`, most significant byte first.
- **The host speaks first.** ESP-IDF boards stay silent after boot until they receive any line (the host
  sends `VER` on connect), and go silent again after 0.5 s of output nobody reads. Writing to a
  USB-Serial-JTAG port that no host is reading can wedge its transmit path. The Zephyr boards (cell) gate
  on DTR instead.
- Any line that does not start with a known type followed by `,` is not a record (bootloader output, ESP-IDF
  logs). The host keeps it in the raw recording and otherwise ignores it.

## Records common to every board

| Type | Fields after `type,t_us` | Meaning |
| --- | --- | --- |
| `H` | `rx_id,board,fw_version,mac` | Hello: at boot, every 10 s, and in reply to `VER` |
| `T` | (none) | Clock heartbeat every 100 ms |
| `ACK` | `command,args...` | A command was applied; `t_us` is when it took effect. The command name is the first field, its arguments follow, e.g. `ACK,<t>,HOP,200,ALL` |
| `ERR` | `command,reason` | A command was rejected, or a scheduled action failed (e.g. `ERR,<t>,CH,tune-failed-149` during hopping). `reason` is one token, no commas |
| `N` | `key=value,...` | Counters, every 5 s and in reply to `STAT`. ESP-IDF boards send `lines`, `odrop`, `cmds`, `heap`, `nohost` (lines held back while no host was reading), `rst` (ESP-IDF reset reason, 14 = power glitch); boards append their own (R1: `rx`, `qdrop`, `aggfull`, `badaddr`, `ctrl`; R2: `adv`, `restart`) |

`rx_id` values: `wifi` (R1), `ble` (R2), `cell-lo` (R3), `cell-hi` (R4), `base`, `out`, or a bench tool name.
`odrop` counts output lines dropped because the USB buffer was full (host not reading fast enough).

## R1 Wi-Fi (`rx_id=wifi`)

| Type | Fields after `type,t_us` | Meaning |
| --- | --- | --- |
| `W` | `ch,rssi_max,rssi_mean,n,noise,kinds,addr2,bssid,nd,dbytes,phy,nc` | One transmitter on one channel, aggregated over 50 ms |
| `S` | `bssid,ssid_hex` | SSID of a BSSID; sent when first seen and again every 30 s |
| `K` | `ch` | Radio is now listening on channel `ch` (sent on every hop or park) |

- `ch` is the channel the radio was tuned to, not necessarily the transmitter's own channel: strong 2.4 GHz
  signals are also heard on neighbouring channels. Take the channel with the highest RSSI as the real one.
- `rssi_max`, `rssi_mean`, `noise`: dBm at the ESP's RF input.
- `S` is only sent for beacons and probe responses (an AP's own SSID). SSIDs that clients probe for are not
  reported.
- Randomized addresses: for Wi-Fi, bit `0x02` of the first octet is set. For BLE, use `addr_type` 1 or 3.
- `kinds`: the frame kinds seen from this transmitter in the window, any of
  `B` beacon, `R` probe response, `Q` probe request, `D` data, `M` other management, `C` control (Block Ack
  Request, Block Ack, PS-Poll, RTS: the control frames that carry a transmitter address).
- `bssid`: from the frame's address fields; `00:00:00:00:00:00` when the frame carries none (probe
  requests to the broadcast BSSID, 4-address data frames).
- `nd`, `dbytes`: data frames that carry a payload (not Null / QoS Null) and the sum of their lengths in
  bytes, MAC header to FCS. Together with listening time from `K` they show how busy a transmitter is.
- `phy`: PHY formats of the frames in the window, any of `b` 11b, `g` 11a/g, `n` HT, `a` VHT, `x` HE, in
  that order. The C5 has one receive chain: frames sent with two or more spatial streams, or wider than it
  can receive (80 MHz on 5 GHz), are not decoded and so not counted.
- `nc`: control frames from this transmitter. Block Acks and RTS are sent in legacy format even around
  data the C5 cannot decode, so a busy 2-stream or 80 MHz link still shows up here.
- Firmware built from `6c7e314` or earlier sends only the first 8 `W` fields, and up to `46b24ba` the first 11; hosts accept both. Frames
  whose transmitter address is group-addressed or zero are dropped on the board (R1 counter `badaddr`).

## R2 BLE / 802.15.4 (`rx_id=ble`)

| Type | Fields after `type,t_us` | Meaning |
| --- | --- | --- |
| `B` | `rssi,addr,addr_type,adv_type,company_id,svc16,name_hex` | One BLE advertisement |
| `Z` | `ch,rssi,lqi,pan,src,frame_type` | One 802.15.4 frame (not implemented yet) |

- `addr_type`: 0 public, 1 random, 2 public identity, 3 random identity.
- `adv_type`: 0 ADV_IND, 1 ADV_DIRECT_IND, 2 ADV_SCAN_IND, 3 ADV_NONCONN_IND, 4 SCAN_RSP.
- `company_id`: 4 hex digits from the first manufacturer-specific data field, or empty.
- `svc16`: 4 hex digits, the first 16-bit service UUID (list or service data), or empty.
- `name_hex`: complete or shortened local name, hex, or empty.

## R3/R4 cell and ISM (`rx_id=cell-lo`, `cell-hi`)

| Type | Fields after `type,t_us` | Meaning |
| --- | --- | --- |
| `C` | `f_khz,bw_khz,p_dbfs,gain_idx,clipped` | Power of one carrier |
| `E` | `f0_khz,bin_khz,n,p_mean_hex,p_peak_hex,duty_hex` | Band powers in 1 MHz bins (survey steps and the ISM scan) |
| `P` | `f_khz,bw_khz,slice_ns,pow_hex,occ,clipped` | One `DWELL` capture: power per time slice and occupied bandwidth |
| `R` | `f_khz,rate,gain_idx,iq_base64` | Raw burst for cell-ID decode (not implemented yet) |

- `C`: `p_dbfs` has one decimal. `gain_idx` is -1 under AGC. `clipped` is the largest per-burst count of
  samples at full scale. For TDD bands (2496–2690 MHz) the power is the 75th percentile of 8 bursts.
  `t_us` is the first burst.
- `E`: `bin_khz` is always 1000 and one record carries at most 32 bins; longer steps are split into
  consecutive records. `p_mean_hex` and `p_peak_hex` hold one byte per bin, `v = round(2*(dBFS+128))`,
  so dBFS = v/2 - 128 (-127.5 to -0.5 in 0.5 dB steps); `v = 0` means no data for that bin.
  `p_peak` is the highest single-segment power (3.2 us segments at 80 MS/s, 6.4 us at 40 MS/s).
  `duty_hex`: one byte per bin, `round(255 * fraction of segments above the duty threshold)`.
- Duty threshold (`DUTY,auto`, firmware 0.2+): the noise floor of *that* step (LO position and rate,
  to 10 MHz) + a margin (default 10 dB, `DUTY,auto,<dB>`; see docs/calibration.md). The floor is the
  25th percentile of the step's bin means, smoothed over its first 10 visits, then limited to -0.5 dB
  and +0.1 dB per visit (one bad capture after a large retune cannot pin it low); a step's first
  visit after boot or a gain change has no floor yet and reports duty 0. Firmware 0.1 shared one floor across the whole scan, which sat below
  the noise of the louder steps (the receiver's response is about 10 dB higher at 2.4 GHz than at
  1.9 GHz). `DUTY,<dBFS>` is one fixed threshold for every bin.
- ISM gain (firmware 0.2+): the two ISM steps run at their own gain (default index 48, `GAIN,<n>,ism`),
  the survey, carriers and dwell at the main gain (default 60). ISM `E` values are at the ISM gain, so
  compare them with each other, not with the cell bands. `C` records report the main gain.
- `P` (firmware 0.2+, only during `DWELL`): one record per capture, sent back to back.
  - `t_us`: start of the capture. `f_khz`, `bw_khz`: the dwell's centre and bandwidth.
  - `pow_hex`: one byte per time slice (16 by default), `v = round(2*(dBFS+128))` as `E`, `v = 0` no
    data. Slice power is the whole capture band after the analog filter (set to the dwell bandwidth + 2
    MHz), DC removed; full scale as `E` (a complex tone of amplitude 512 is 0 dBFS).
  - `slice_ns`: slice length. The rate follows the bandwidth: up to 14 MHz 16 MS/s (16000 samples,
    1 ms per capture, 62.5 us slices), up to 36 MHz 40 MS/s (400 us, 25 us slices), up to 40 MHz
    80 MS/s (200 us, 12.5 us slices).
  - `occ`: 1 MHz bins of `[f - bw/2, f + bw/2)` above the duty threshold in a 1024-sample window around
    the capture's loudest slice (occupied bandwidth in MHz). The dwell's floor is learnt from the
    quietest slice's window every 8 captures.
  - `clipped`: samples at ADC full scale in the capture (capped at 65535).
  - About 75 bytes per record; at a few hundred captures/s that is 20-40 kB/s on the USB port.
- Counters in `N`: `steps`, `sps` (steps/s), `caps`, `tune_err`, `cap_err`, `tune_us`, `dsp_us`, `cyc_ms`,
  `dwell_cps` (captures/s of the running dwell, 0 otherwise; dwell captures also count in `steps`).

## Base and probing — not implemented yet

| Type | Fields after `type,t_us` | Meaning |
| --- | --- | --- |
| `A` | `count,index_count` | Encoder count, from the base board |
| `X` | `ch,tx_start_us,tx_end_us` | Probe transmitted by R1 |

## Commands (host → board)

Same line rules, at most 127 bytes. The board answers with `ACK` or `ERR`.

| Command | Boards | Effect |
| --- | --- | --- |
| `PING` | all | `ACK,PING` |
| `VER` | all | Sends `H` |
| `STAT` | all | Sends `N` |
| `CH,<n>` | wifi | Stop hopping and listen on channel `n` |
| `HOP,<dwell_ms>,<list>` | wifi | Hop over `<list>` with `dwell_ms` per channel. `<list>` is `ALL`, `24`, `5`, or channels separated by `:` |
| `AHOP,<min_ms>,<max_ms>,<list>` | wifi | Adaptive hop (boot default `AHOP,100,1000,ALL`): each channel's dwell is `min_ms × (1 + frames/s ÷ 25)` from its recent visits, capped at `max_ms`, so busy channels get most of the time and quiet ones are still visited every cycle. Listening time per channel still comes from `K` |
| `SURVEY,<f_start_mhz>,<f_stop_mhz>[,<step_mhz>]` | cell | One stepped survey as `E` records; `ACK` after the last one |
| `SCAN,<on\|off>` or `SCAN,<start>,<stop>[,<step>]` | cell | Continuous survey loop (default 2496–2690 MHz) |
| `LIST,<f_khz>:<bw_khz>,...` | cell | Replace the carrier list (`LIST,+,...` appends, `LIST` clears; max 16) |
| `SWEEP,<on\|off>` | cell | Loop over the carrier list as `C` records |
| `ISM,<on\|off>` | cell | Include the 2.4 GHz scan in the loop (default on) |
| `ISMPLAN,<c>:<lo>:<hi>,...` or `ISMPLAN,default` | cell | 2.4 GHz captures (1-4): each centred at `c` MHz, reporting `[lo, hi)` within +-20 MHz of `c` (firmware 0.2.1+). The host sends one with a capture centred on the strongest access point (auto-setup, `host/sss/autosetup.py`) so its IQ image falls on itself and no capture split cuts its channel. `default` is 2421 + 2462 MHz split at 2442 |
| `GAIN,<idx\|auto>` | cell | Fixed gain index or AGC (survey, carriers, dwell) |
| `GAIN,<idx\|auto\|same>,ism` | cell | Gain of the ISM steps only (`same`: the main gain); firmware 0.2+ |
| `DUTY,auto[,<margin_dB>]` or `DUTY,<dbfs>` | cell | Duty-cycle threshold: the step's tracked noise floor + margin (default 10 dB), or one fixed dBFS value |
| `DWELL,<f_mhz>,<bw_mhz>[,<s>]` / `DWELL,off` | cell | Suspend the loop and capture one frequency back to back for `s` seconds (default 60, max 600; bw 1-40 MHz), as `P` records. `ACK,DWELL,f,bw,s` when it starts, `ACK,DWELL,off` when it ends; a new `DWELL` replaces a running one; queued `SURVEY`/`GAIN` run after it. Firmware 0.2+ |
| `TX,tone,<lo_mhz>,<off_khz>,<ms>[,<p>]`, `TX,chirp,<lo_mhz>,<f0_khz>,<f1_khz>,<period_us>,<ms>[,<p>]`, `TX,noise,<lo_mhz>,<bw_khz>,<ms>[,<p>]`, `TX,custom,<lo_mhz>,<n>,<ms>[,<p>]` / `TX,off` | cell | Transmit, 2.4 GHz ISM band only: the waveform, its IQ image and the LO must stay within 2400.5-2483.0 MHz and +-20 MHz of the LO, else `ERR,TX,band` (custom: `ERR,TX,oob=<dB>`). Power step `p` 0 (weakest, default) to 17. `ACK,TX,<mode>,<lo>,<detail>,<n>,<ms>,<p>` when it starts, `ACK,TX,off,<elapsed_ms>` when it ends; the loop does not measure meanwhile. Details in `firmware/dfsweep/README.md` (Transmit). Firmware 0.3+ |
| `TXW,<index>,<hex>` | cell | Upload custom waveform samples from `index` on: 5 hex digits each (raw DAC word, Q << 10 \| I, 10-bit two's complement), up to 23 per line. `ACK,TXW,<index>,<count>`. `sss txload` does it from a file. Firmware 0.3+ |
| `ROLE,<cell-lo\|cell-hi>` | cell | Set `rx_id` (RAM only), then sends `H` |
| `USJ` | cell | Hand the USB port back to USB-Serial-JTAG for reflashing |
