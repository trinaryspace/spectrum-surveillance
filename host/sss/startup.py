"""Commands sent to the boards when `monitor` / `serve` start: the S3 roles, the saved calibration,
auto-setup, the PCS uplink watcher's job, then the command-line options (which win, being sent last).

With two S3 boards (sss.ports.assign_cell_roles) they split the work:
  - cell-hi, the analyzer: the n41 survey and the 2.4 GHz band as before; --cell-scan goes here.
  - cell-lo, the watcher: ISM off, a continuous scan of the PCS uplink only (WATCH_DEFAULT, or --watch),
    so a nearby phone is measured every ~40 ms instead of never; --cell-dwell goes here, which leaves the
    analyzer scanning while the watcher captures one channel.
With one S3 board nothing changes: it does everything, as before.
"""
from __future__ import annotations

import json
from pathlib import Path

from .ports import CELL_ANALYZER, CELL_WATCHER

# calibration/current.json at the repo root, written by `sss calibrate --apply`.
CAL_PATH = Path(__file__).resolve().parents[2] / "calibration" / "current.json"

# PCS uplink, US band 2 (1850-1910) and band 25 (to 1915): two LO positions, 1870 and 1902 MHz.
WATCH_DEFAULT = "1850:1915:40"


def watcher_key(sources: dict, watch: str | None = WATCH_DEFAULT) -> str | None:
    """The key of the PCS uplink watcher: cell-lo, when there is also another cell board to be the analyzer
    and --watch isn't off."""
    cells = [rx for rx in sources if rx.startswith("cell")]
    if not watch or watch == "off" or CELL_WATCHER not in sources or len(cells) < 2:
        return None
    return CELL_WATCHER


def load_calibration(path: Path | None = None) -> dict | None:
    p = Path(path) if path else CAL_PATH
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def calibration_commands(cal: dict | None) -> list[tuple[str, list[str]]]:
    """(command, args) for the cell boards from a calibration file's "apply" section."""
    if not cal:
        return []
    a = cal.get("apply", {})
    cmds = []
    if a.get("cell_gain") is not None:
        cmds.append(("GAIN", [str(a["cell_gain"])]))
    if a.get("ism_gain") is not None:
        cmds.append(("GAIN", [str(a["ism_gain"]), "ism"]))
    if a.get("duty_margin_db") is not None:
        cmds.append(("DUTY", ["auto", str(a["duty_margin_db"])]))
    return cmds


def send_startup(args, sources: dict, recorder, warn=print) -> list[str]:
    """Send the roles, calibration (unless --no-cal), auto-setup, watcher job and start-up options.
    Returns what was sent."""
    sent = []
    names = {id(src): rx for rx, src in sources.items()}   # the host's name: a board may still report another

    def to(src, cmd, *parts):
        src.send(cmd, *parts)
        text = f"{names.get(id(src), src.info.rx_id)} {cmd},{','.join(str(p) for p in parts)}"
        sent.append(text)
        if recorder:
            recorder.meta(f"sent {text}")

    cells = [src for rx, src in sources.items() if rx.startswith("cell")]
    watch = getattr(args, "watch", WATCH_DEFAULT)
    wkey = watcher_key(sources, watch)
    watcher = sources.get(wkey) if wkey else None
    analyzers = [src for src in cells if src is not watcher]

    # The boards both boot as cell-hi: tell each S3 the name the host gave it (RAM only, so every start).
    for rx in (CELL_ANALYZER, CELL_WATCHER):
        src = sources.get(rx)
        if src is not None and getattr(src.info, "rx_id", rx) != rx:
            to(src, "ROLE", rx)

    if not getattr(args, "no_cal", False):
        cal = load_calibration(getattr(args, "cal", None))
        if cal and recorder:
            recorder.meta(f"calibration {cal.get('id', '?')} setup={cal.get('setup', '?')!r}")
        for cmd, parts in calibration_commands(cal):
            for src in cells:
                to(src, cmd, *parts)

    if not getattr(args, "no_auto", False):
        from . import autosetup
        res = autosetup.run({rx: s for rx, s in sources.items() if rx != wkey}, to, warn)
        if res:
            ap = res["ap"]
            text = ("autosetup no 2.4 GHz AP heard" if ap is None else
                    f"autosetup ap={ap['addr']} ssid={ap.get('ssid')!r} ch={ap['ch']} rssi={ap['rssi']}")
            text += " plan=" + ",".join(autosetup.plan_args(res["plan"]))
            sent.append(text)
            if recorder:
                recorder.meta(text)

    if watcher is not None:
        to(watcher, "ISM", "off")
        to(watcher, "SWEEP", "off")
        to(watcher, "SCAN", *watch.split(":"))
        if recorder:
            recorder.meta(f"watcher {wkey} scan={watch}")

    wifi = sources.get("wifi")
    channels = getattr(args, "channels", "ALL")
    for opt, value, cmd in (("--ahop", getattr(args, "ahop", None), "AHOP"),
                            ("--hop", getattr(args, "hop", None), "HOP"),
                            ("--wifi-ch", getattr(args, "wifi_ch", None), "CH")):
        if value is None or value is False:
            continue
        if wifi is None:
            warn(f"{opt} given but no wifi board found")
        elif cmd == "AHOP":
            lo, _, hi = str(value).partition(":")
            to(wifi, "AHOP", lo, hi or lo, channels)
        elif cmd == "HOP":
            to(wifi, "HOP", value, channels)
        else:
            to(wifi, "CH", value)
    # With a watcher, a scan range is the analyzer's and a dwell the watcher's; gain and duty go to both.
    targets = {"SCAN": analyzers, "DWELL": [watcher] if watcher is not None else cells}
    for opt, value, cmd in (("--cell-gain", getattr(args, "cell_gain", None), "GAIN"),
                            ("--cell-duty", getattr(args, "cell_duty", None), "DUTY"),
                            ("--cell-scan", getattr(args, "cell_scan", None), "SCAN"),
                            ("--cell-dwell", getattr(args, "cell_dwell", None), "DWELL")):
        if value is None:
            continue
        if not cells:
            warn(f"{opt} given but no cell board found")
        for src in targets.get(cmd, cells):
            to(src, cmd, *(value.split(":") if cmd in ("SCAN", "DWELL") else [value]))
    return sent
