# Spectrum Surveillance

A rotating directional receiver that finds the direction and strength of Wi-Fi, Bluetooth, 802.15.4 and cellular
signals. Four ESP32 receivers share one 0.8–6 GHz log-periodic antenna through an LNA and a 1:4 Wilkinson
divider. A Raspberry Pi 4B tags every measurement with the antenna bearing and builds an emitter table.

**Setting it up or using it?** Start with the [user guide](docs/user-guide.md): building and flashing
the boards, running `sss`, and the settings you can change.

## Layout

| Path | Contents |
| --- | --- |
| `hardware/antenna-logper/` | PCB log-periodic antenna, 0.8–6 GHz (ByTechLab reference design, see its LICENSE.md) |
| `hardware/lna-tr-board/` | PMA2-63LN+ LNA with RFSW6024 T/R switches: KiCad, ADS sims, slides |
| `hardware/pa-sky65900/` | 2.4 GHz SKY65900 PA: KiCad, ADS sims, datasheet |
| `hardware/divider-wilkinson-1x4/` | 1:4 Wilkinson, 0.8–6 GHz, 6 dB output pads: design.yaml, KiCad, results |
| `hardware/mechanical/` | Lamp CadQuery model and STL / DXF / STEP / 3MF |
| `firmware/` | ESP-IDF and Zephyr firmware (see firmware/README.md) |
| `host/` | Python pipeline for the Pi |
| `docs/` | Plans, protocol, bench logs |

## Not in this repo

- Raw CST results of the log-periodic: upstream at
  https://github.com/ByTechLab/RF---PCB-Log-Periodic-Antenna--0.8-6-GHz- (commit 76fd178).
- ADS library folders and Momentum internals of the divider: regenerate with ads-agent from
  `hardware/divider-wilkinson-1x4/design.yaml`; the full workspace stays in `ads-designs`.

Binary design files (PDF, images, STEP/STL/3MF, XLSX, ZIP, ADS datasets) are stored with Git LFS.
