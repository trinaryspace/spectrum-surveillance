"""Commands sent to the boards when `monitor` / `serve` start: the saved calibration first, then the
command-line options (which win, being sent last)."""
from __future__ import annotations

import json
from pathlib import Path

# calibration/current.json at the repo root, written by `sss calibrate --apply`.
CAL_PATH = Path(__file__).resolve().parents[2] / "calibration" / "current.json"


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
    """Send the calibration (unless --no-cal) and the start-up options. Returns what was sent."""
    sent = []

    def to(src, cmd, *parts):
        src.send(cmd, *parts)
        text = f"{src.info.rx_id} {cmd},{','.join(str(p) for p in parts)}"
        sent.append(text)
        if recorder:
            recorder.meta(f"sent {text}")

    cells = [src for rx, src in sources.items() if rx.startswith("cell")]
    if not getattr(args, "no_cal", False):
        cal = load_calibration(getattr(args, "cal", None))
        if cal and recorder:
            recorder.meta(f"calibration {cal.get('id', '?')} setup={cal.get('setup', '?')!r}")
        for cmd, parts in calibration_commands(cal):
            for src in cells:
                to(src, cmd, *parts)

    if not getattr(args, "no_auto", False):
        from . import autosetup
        res = autosetup.run(sources, to, warn)
        if res:
            ap = res["ap"]
            text = ("autosetup no 2.4 GHz AP heard" if ap is None else
                    f"autosetup ap={ap['addr']} ssid={ap.get('ssid')!r} ch={ap['ch']} rssi={ap['rssi']}")
            text += " plan=" + ",".join(autosetup.plan_args(res["plan"]))
            sent.append(text)
            if recorder:
                recorder.meta(text)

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
    for opt, value, cmd in (("--cell-gain", getattr(args, "cell_gain", None), "GAIN"),
                            ("--cell-duty", getattr(args, "cell_duty", None), "DUTY"),
                            ("--cell-scan", getattr(args, "cell_scan", None), "SCAN"),
                            ("--cell-dwell", getattr(args, "cell_dwell", None), "DWELL")):
        if value is None:
            continue
        if not cells:
            warn(f"{opt} given but no cell board found")
        for src in cells:
            to(src, cmd, *(value.split(":") if cmd in ("SCAN", "DWELL") else [value]))
    return sent
