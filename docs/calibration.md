# Calibration: what was measured, what was tuned, and how to redo it

Every RF number in this project was first measured on a **bench set-up** that is not the real system.
Each one has to be measured again once the real RF chain is connected:

| | Bench (now) | Real system |
| --- | --- | --- |
| Antenna | DevKitC-1 PCB antenna (S3); 2.4 GHz omni whips on the XIAO C5s | 0.8–6 GHz log-periodic, rotating |
| Front end | none | PMA2-63LN+ LNA board (planned gain about 16 dB at 2.4 GHz, 11 dB at 5 GHz) |
| Split | none (each board on its own antenna) | 1:4 Wilkinson + 6 dB pads (about −12.3 to −12.9 dB per port) |
| Cell receiver | ESP32-S3-DevKitC-1 | XIAO ESP32-S3 (R3 cell-lo, R4 cell-hi) |
| Host / power | laptop + USB hub | Raspberry Pi 4B, through the slip ring |

Expect the real chain to add a few dB of net gain at 2.4 GHz and much more antenna gain on the
bearing being faced. The router-clipping problem below will likely get **worse**, not better.

The tool for redoing it is **`sss calibrate`** (host/sss/calibrate.py). Each run writes
`calibration/<id>.json` and `<id>.md` at the repo root. With `--apply`, it also writes
`calibration/current.json`, which `sss monitor` and `sss serve` send to the boards at start
(`GAIN`, `GAIN …,ism`, `DUTY,auto,<margin>`). `--no-cal` skips that, `--cal FILE` picks another
file, and command-line options still win because they're sent last. Firmware defaults don't need
to change after a calibration.

## Redo procedure (real system)

Before starting:
- Firmware: dfsweep ≥ 0.2.0 on both XIAO S3s, rx-wifi with `AHOP` and control frames, rx-ble154.
- Everything powered as in the final build: Pi USB through the slip ring, not the laptop's ports. The
  C5s brown out (reset reason 14) during their first RF calibration on weak power.
- Pi Wi-Fi and Bluetooth **off** (its own radio sits next to the antenna). Use Ethernet through the
  slip ring for the Pi's link.
- Phones near the antenna idle or away. The duty-margin step assumes quiet bins are quiet.

Steps:
1. **Receiver floor and spurs, antenna replaced by a 50 Ω load.** Use the attenuators into a load if
   there is no SMA terminator.
   `sss calibrate --setup "real: terminated at LNA input, motor stopped"` (no `--apply`).
   This gives the receiver's own noise floor and the true spur list (artefacts, not signals).
2. **On the antenna, motor stopped, facing the strongest local AP.** This is the worst case for clipping.
   `sss calibrate --apply --setup "real: antenna, motor stopped, facing <what>"`.
3. **Motor running at measurement speed.**
   `sss calibrate --setup "real: antenna, motor <rpm>"` (no `--apply`). Compare the floors with
   step 2: a rise means motor or slip-ring noise.
4. **Two cell boards:** `sss calibrate` drives the analyzer (`cell-hi`); `--apply` then gives its gain
   and duty margin to both boards. The wide scan includes the PCS uplink, so the gain suits the watcher
   too, but (TODO) the watcher, `cell-lo`, may want its own gain: it only sees 1850-1915 MHz and none of
   the 2.4 GHz routers that set the clipping limit.
5. **Verify detection** with a labelled 6-minute recording, as in the bench experiment on 2026-11-27.
   Run `sss monitor` (or `sss serve`) and press keys at each change: idle 2 min, download, idle, BT
   speaker, idle, phone call. Then run `sss report <recording>` and check each activity stands out.
   Compare with the bench results below.
6. **RSSI offset (TODO):** C5 RSSI is at the ESP's input. For dBm at the antenna, subtract LNA +
   divider gain, measured with a known source or from the board data. Record it in the calibration
   file once the host supports it.
7. Commit `calibration/*.json`, `*.md` and `current.json`, and add a row to the run log below.

What `sss calibrate` does, so its numbers can be judged:
0. **Auto-setup:** the Wi-Fi board hops 2.4 GHz for 4.5 s. The strongest beaconing AP (its channel is
   the tuned channel where it is loudest) gets an S3 2.4 GHz capture centred on it (`ISMPLAN`). The
   same step runs at every `monitor` / `serve` start (`--no-auto` to skip).
1. **Main gain sweep** (default 60/54/48/42) over a wide scan (default 1840–2700 MHz, 40 MHz steps):
   noise floor (10th percentile of per-MHz means outside ISM), each band's median above the floor,
   and the share of bin peaks at ADC full scale. Rule: highest gain with ≤ 0.1 % full-scale peaks
   outside ISM.
2. **ISM gain sweep** (52/48/44/40) at that main gain. Rule: highest gain with ≤ 0.05 % full-scale
   peaks in 2400–2483 MHz, else the knee. The knee is where the next lower gain cuts clipping by
   less than 20 %: the remainder is the router, not something gain can remove.
3. **Duty margin sweep** (`DUTY,auto,<dB>`, 6–14 dB): idle busy % in "quiet bins", the lowest 40 %
   of each scan step outside ISM. Rule: smallest margin with ≤ 1.5 % idle busy, else the knee.
4. **Spurs:** bins at least 6 dB above their step's median with a steady level. On the antenna this
   also catches real steady carriers, so trust the terminated run.
5. **Dwell rate:** captures/s in `DWELL` (bench: 200/s).
6. **Wi-Fi and BLE:** per-channel noise and strongest RSSI, BLE RSSI spread. Recorded for
   comparison only.

## Tunables and where they live

| What | Where | Bench value | Set by |
| --- | --- | --- | --- |
| S3 main gain index | `CONFIG_APP_RX_GAIN` (firmware/dfsweep/Kconfig) | 60 | `GAIN,<n>`; calibration `cell_gain` |
| S3 ISM gain index | `CONFIG_APP_ISM_GAIN` | 48 default; 44 applied | `GAIN,<n>,ism`; calibration `ism_gain` |
| Duty margin above step floor | `CONFIG_APP_DUTY_MARGIN_DB` | 10 default; 12 applied | `DUTY,auto,<dB>`; calibration `duty_margin_db` |
| Floor tracker rate limits | `floor_update()` in dfsweep/src/main.c | settle over 10 visits, then −0.5/+0.1 dB per visit | firmware only |
| S3 2.4 GHz capture plan | `ISMPLAN` from host/sss/autosetup.py; default `CONFIG_APP_ISM_CENTRE1/2_MHZ` | ch 8 router: 2414:2400:2429, 2447:2429:2465, 2477:2465:2484 | auto-setup at every start |
| S3 2.4 GHz sample rate | `CONFIG_APP_ISM_40MSPS` (off = 80 MS/s) | 80 MS/s | firmware |
| Wi-Fi adaptive hop | rx-wifi `ADAPT_REF_FPS`, `AHOP,<min>,<max>` | 25 frames/s, 100–1000 ms | `AHOP`; `--ahop` |
| Activity baselines | host/sss/activity.py | 15 s windows, 10-minute median baseline | code |
| Call / data / idle rules | host/sss/dwell.py constants | untested on a real call | code (tune after the call experiment) |
| Calibration rules | host/sss/calibrate.py constants | as above | code |

## Log of bench measurements (2026-11-27)

All on the bench set-up above. Same house, router (NETGEAR, 2.4 GHz ch 7/8 and 5 GHz ch 149) about
−33 to −36 dBm at the boards.

**S3 main gain, firmware 0.1, wide scan.** dB above the 2000–2100 MHz quiet region; "ISM clip" is the
share of ISM bin peaks at full scale.

| Gain | Quiet floor dBFS | AWS | WCS 2350–2360 | ISM mean | n41 | ISM clip | ISM max peak |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 60 | −57.2 | +6.1 | +10.3 | +11.8 | +4.3 | 0.1 % | −0.5 |
| 50 | −62.3 | +4.1 | +7.5 | +10.0 | +4.5 | 0.0 % | −0.5 |
| 40 | −64.2 | +1.2 | +4.2 | +5.8 | +3.2 | 0.0 % | −12.0 |
| 30 | −67.5 | +0.9 | +2.1 | +2.4 | +2.7 | 0.0 % | −10.5 |
| 20 | −66.2 | −0.6 | +0.7 | +2.0 | +1.9 | 0.0 % | −30.5 |

Decision: keep 60. Lower gain costs cell signal-to-noise fast.

**Duty threshold, firmware 0.1** (one floor shared by the whole scan). n41-only scan plus ISM, idle:

| Threshold | 2.4 GHz gap 2475–2483 | Wi-Fi ch 1/6/11 | n41 2496–2560 / 2560–2690 |
| --- | --- | --- | --- |
| auto (floor + 6 dB) | 31 % | 23–27 % | 28 % / 11 % |
| −50 dBFS | 65 % | 54–66 % | 28 % / 9 % |
| −46 dBFS | 42 % | 34–38 % | 8 % / 2 % |
| −42 dBFS | 19 % | 17–19 % | 1.4 % / 0.5 % |
| −38 dBFS | 15 % | 13–15 % | 1.1 % / 0.1 % |

The 2.4 GHz band has no quiet gaps here: the router at −33 dBm spills across the whole band. Used
`--cell-duty -42` for the first labelled experiment.

**Duty threshold, firmware 0.2** (floor per scan step):
- Margin 6 dB: idle PCS uplink 22 %, PCS downlink 17–20 %, 2240–2300 MHz 51–58 %. The step after the
  scan's biggest retune was pinned low: the floor followed any lower reading at once.
- Floor tracker changed to: settle over 10 visits, then −0.5/+0.1 dB per visit. 2240–2300 MHz went
  58 % → 12 %; PCS uplink still about 20 %.
- Fixed thresholds on idle PCS uplink (floor about −60 dBFS): −54 → 5.2 %, −51 → 1.4 %, −48 → 0.1 %,
  −45 → 0.0 %. So about 10 dB of margin is needed: 3.2 µs FFT segments give noisy per-segment powers.
- Margin default set to 10 dB. Idle: PCS uplink 2–5 %, 2000–2100 MHz 2 %, AWS 3 %, n41 2–3 %.

**S3 ISM gain** (n41 + ISM scan, 10 s each): ISM bin peaks at full scale, then max peak.

| ISM gain | Full scale | Max peak |
| --- | --- | --- |
| 60 (same as main) | 0.49 % | −0.5 dBFS |
| 48 | 0.07 % | −0.5 dBFS |
| 44 | 0.00 % | −5.0 dBFS |
| 40 | 0.04 % | −0.5 dBFS |

In the calibration run, the same gains gave 0.24–0.68 %. Clipping follows the router's traffic more
than the gain, so 10 s windows are noisy and the calibration uses the knee rule.

**Dwell (firmware 0.2):** at 25 MHz bandwidth (40 MS/s), 200 captures/s, one every 4.8 ms, each
0.4 ms (16 × 25 µs slices), about 14 kB/s, no dropped lines. Time coverage is only about 8 %. At
≤ 14 MHz bandwidth (16 MS/s) each capture is 1 ms.

**Tuning holes:** the 40 MHz steps at 1800–1840 MHz and 2200–2240 MHz fail to tune (VCO window), so
those bins are never measured. PCS uplink starts at 1850, so 1840–2000 scans are fine.

**Receiver artefacts seen:**
- 1871–1872 MHz about +7 dB in the 1840–1880 step.
- Constant lines near 2411 and 2447 MHz in the ISM waterfall.
- The calibration run's "spur" list (2063/64, 2079, 2159/60, 2319/20, 2351/52, 2399 MHz) is on the
  antenna, so it mixes artefacts and real steady carriers (2351/52 sits in AT&T WCS, 2159/60 in AWS).
  To be settled by a terminated run.

**Wi-Fi (C5):**
- Noise floor reported about −97 dBm on every channel; router −33 to −36 dBm.
- Adaptive hop: with the dwell driven by all frames including beacons, the router's 80 MHz channel
  hit the 1 s cap even when idle. Changed to traffic frames only (not B/R). The 149–161 share was then
  32 % idle, 39 % during a download, 52 % just after; full cycle 6–9 s.
- Control frames from the 2-stream HE80 laptop: 10–23/s idle, 680–750/s while downloading at about
  320 Mbit/s.

**S3 2.4 GHz vs the Wi-Fi board (firmware 0.2.0 → 0.2.1):**
- With the fixed captures (2421 and 2462 MHz centres, split at 2442), the S3 read the whole band
  8–13 % busy. The Wi-Fi board heard only the router (ch 8, −36 dBm) strongly; everything else was
  ≤ −48 dBm.
- Artefacts in that set-up:
  - a bump at the capture split (2439–2440 MHz);
  - the router's IQ image across the 2462 MHz centre (2479–2480 MHz);
  - full-scale peaks in the lower capture.
- Time correlation with the Wi-Fi board's frames/s (1 s bins, idle house): r = +0.32 on ch 8, about 0
  elsewhere. BLE adverts: r ≈ 0. BLE takes < 1 % airtime and the S3 can't see it.
- Auto-setup centred a capture on the router: 2414–2428 MHz fell 10 % → 3 % busy and 2465–2475 MHz
  8–9 % → 0.3–2 %. 2400–2413 and 2475–2480 MHz stayed busy: at 40 MS/s the router, 23–43 MHz from
  those captures' centres, aliased onto them (the analog filter passes ±25.5 MHz).
- With the ISM captures at 80 MS/s, busy per 7 MHz block was:

  | MHz | 2400–2434 | 2435–2469 (router ch 8 and edges) | 2470–2483 |
  | --- | --- | --- | --- |
  | Busy | 3–5 % | 9–10 % | 0.4–2 % |

  This now agrees with the Wi-Fi board.

**Labelled experiment (`data/20261127-191404.sss.zst`, firmware 0.1, `--cell-duty -42`):**
- PCS uplink 1860–1890 MHz: busy 0.0 % idle → 2–3 % during a T-Mobile LTE Band 2 call.
- 2.4 GHz 2400–2434 MHz: 12–17 % → 24–33 % with a JBL speaker streaming (Classic BT).
- The 5 GHz download wasn't visible in data frames (2-stream HE80). It was seen through control
  frames after the rx-wifi change.

## Calibration run log

| Run | Setup | Applied | Notes |
| --- | --- | --- | --- |
| 20261127-203602 | bench (above) | main 60, ISM 44, margin 12 | First run. ISM and margin re-chosen with the knee rule from the saved sweep (`sss.calibrate.rechoose`). |
