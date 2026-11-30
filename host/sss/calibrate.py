"""`sss calibrate`: measure the RF set-up and pick the receiver settings, reproducibly.

Every number tuned by hand on the bench (S3 gain, ISM gain, duty margin) is re-measured here, so the
same run can be repeated when the real chain (divider + LNA + log-periodic antenna) is connected.
See docs/calibration.md for the procedure and the log of past runs.

Steps (cell board, then summaries of the passive Wi-Fi/BLE boards heard during the run):
  1. main gain sweep over a wide scan: noise floor, band levels above floor, full-scale peaks
  2. ISM gain sweep at the chosen main gain: full-scale peaks in 2400-2483 MHz
  3. duty margin sweep (DUTY,auto,<dB>): idle busy % in quiet bins
  4. spurs: bins that are always well above their step (receiver artefacts)
  5. dwell rate: captures/s in DWELL mode
  6. Wi-Fi noise floor and strongest RSSI per channel, BLE RSSI spread
Results: calibration/<id>.json and <id>.md at the repo root; --apply also writes calibration/current.json,
which `monitor` and `serve` send to the boards at start (unless --no-cal).
"""
from __future__ import annotations

import json
import statistics as st
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .ports import SerialLink
from .proto import BleAdv, Dwell, IsmBins, WifiTx, parse
from .startup import CAL_PATH

CAL_DIR = CAL_PATH.parent
ISM = (2400, 2484)
BANDS = {"PCS uplink": (1850, 1910), "PCS downlink": (1930, 1995), "AWS uplink": (1710, 1780),
         "AWS downlink": (2110, 2200), "2.4 GHz ISM": (2400, 2484), "n41": (2496, 2690)}
FULL_SCALE = 254          # E peak byte 254-255 = -1 dBFS or more: the ADC is at full scale
CELL_CLIP_MAX = 0.001     # main gain: accept at most 0.1 % full-scale bin peaks outside ISM
ISM_CLIP_MAX = 0.0005     # ISM gain: at most 0.05 % in 2400-2483 MHz
QUIET_BUSY_MAX = 0.015    # duty margin: idle busy in quiet bins at most 1.5 %
KNEE = 0.8                # ... or stop where the next step keeps >= 80 % of the value (diminishing returns:
                          # what is left is real traffic or the router, not something a setting can remove)


def pick_knee(order: list, value: dict, target: float):
    """First setting in `order` (most sensitive first) whose value is <= target, or after which the next
    setting no longer lowers the value by 20 %. `value` maps setting -> measured fraction."""
    for a, b in zip(order, order[1:]):
        va, vb = value[a], value[b]
        if va is None:
            continue
        if va <= target or vb is None or vb >= KNEE * va:
            return a
    return order[-1]


class Board:
    """One board: a reader thread keeps (host time, record) pairs; collect() takes a time slice."""

    def __init__(self, info):
        self.info = info
        self.link = SerialLink(info.device, info.vid, info.pid)
        self.recs: list = []
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()
        self.send("VER")

    def _run(self):
        while not self.stop.is_set():
            try:
                lines = self.link.readlines()
            except Exception:
                return
            now = time.monotonic()
            for ln in lines:
                rec = parse(ln)
                if rec is not None:
                    with self.lock:
                        self.recs.append((now, rec))

    def send(self, *args):
        self.link.send(*args)

    def since(self, t0: float) -> list:
        with self.lock:
            return [r for t, r in self.recs if t >= t0]

    def trim(self, before: float):
        with self.lock:
            self.recs = [(t, r) for t, r in self.recs if t >= before]

    def close(self):
        self.stop.set()
        self.t.join(timeout=1)
        self.link.close()


def _wait_ack(board: Board, cmd: str, t0: float, timeout: float = 4.0) -> str:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for r in board.since(t0):
            if getattr(r, "type", "") in ("ACK", "ERR") and getattr(r, "command", "") == cmd:
                return r.type
        time.sleep(0.1)
    return "timeout"


def command(board: Board, *args) -> str:
    t0 = time.monotonic()
    board.send(*args)
    return _wait_ack(board, args[0], t0)


@dataclass
class BinStats:
    mean: dict = field(default_factory=lambda: defaultdict(list))   # MHz -> [dBFS]
    peak: dict = field(default_factory=lambda: defaultdict(list))   # MHz -> [raw byte]
    duty: dict = field(default_factory=lambda: defaultdict(list))   # MHz -> [0..1]
    step: dict = field(default_factory=dict)                        # MHz -> f0 of its E record


def bins_from(recs) -> BinStats:
    b = BinStats()
    for r in recs:
        if not isinstance(r, IsmBins):
            continue
        for i in range(min(r.n, len(r.p_mean))):
            if not r.p_mean[i]:
                continue
            f = (r.f0_khz + i * r.bin_khz) // 1000
            b.mean[f].append(r.p_mean[i] / 2 - 128)
            if i < len(r.p_peak):
                b.peak[f].append(r.p_peak[i])
            if i < len(r.duty):
                b.duty[f].append(r.duty[i] / 255)
            b.step[f] = r.f0_khz // 1000
    return b


def _in(f, band):
    return band[0] <= f < band[1]


def _pct(vals, q):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(q * len(vals)))] if vals else None


def gain_metrics(b: BinStats) -> dict:
    means = {f: st.mean(v) for f, v in b.mean.items() if v}
    non_ism = [m for f, m in means.items() if not _in(f, ISM)]
    floor = _pct(non_ism, 0.10)
    out = {"floor_dbfs": None if floor is None else round(floor, 1), "bands": {}}
    for name, band in BANDS.items():
        v = [m for f, m in means.items() if _in(f, band)]
        if v and floor is not None:
            out["bands"][name] = round(st.median(v) - floor, 1)
    pk_cell = [p for f, ps in b.peak.items() if not _in(f, ISM) for p in ps]
    pk_ism = [p for f, ps in b.peak.items() if _in(f, ISM) for p in ps]
    out["cell_fullscale"] = sum(p >= FULL_SCALE for p in pk_cell) / max(1, len(pk_cell))
    out["ism_fullscale"] = sum(p >= FULL_SCALE for p in pk_ism) / max(1, len(pk_ism))
    out["ism_max_peak_dbfs"] = (max(pk_ism) / 2 - 128) if pk_ism else None
    out["bins"] = len(means)
    return out


def quiet_bins(b: BinStats) -> set:
    """Outside ISM, the lowest 40 % of bins (by mean) within each scan step: idle noise, not signals."""
    by_step = defaultdict(list)
    for f, v in b.mean.items():
        if v and not _in(f, ISM):
            by_step[b.step.get(f)].append((st.mean(v), f))
    out = set()
    for lst in by_step.values():
        lst.sort()
        out.update(f for _, f in lst[: max(1, int(0.4 * len(lst)))])
    return out


def spurs(b: BinStats) -> list:
    """Bins >= 6 dB above their step's median with a steady level: receiver artefacts, not traffic."""
    by_step = defaultdict(list)
    for f, v in b.mean.items():
        if len(v) >= 5:
            by_step[b.step.get(f)].append(f)
    out = []
    for fs in by_step.values():
        med = st.median(st.mean(b.mean[f]) for f in fs)
        for f in fs:
            m = st.mean(b.mean[f])
            if m - med >= 6 and st.pstdev(b.mean[f]) < 1.5:
                out.append({"mhz": f, "above_step_db": round(m - med, 1)})
    return sorted(out, key=lambda x: x["mhz"])


def _collect(board: Board, seconds: float) -> list:
    t0 = time.monotonic()
    time.sleep(seconds)
    return board.since(t0)


def run(boards: dict, setup: str, scan: str = "1840:2700:40", gains=(60, 54, 48, 42), ism_gains=(52, 48, 44, 40),
        margins=(6, 8, 10, 12, 14), dwell: str = "1880:20", settle_s: float = 3.0, measure_s: float = 10.0,
        say=print) -> dict:
    cal_id = time.strftime("%Y%m%d-%H%M%S")
    res = {"id": cal_id, "setup": setup, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
           "boards": {rx: {"port": b.info.device, "fw": b.info.fw_version} for rx, b in boards.items()},
           "params": {"scan": scan, "gains": list(gains), "ism_gains": list(ism_gains), "margins": list(margins),
                      "measure_s": measure_s},
           "steps": {}, "apply": {}}
    t_start = time.monotonic()
    # The analyzer (cell-hi) when there are two S3s; the watcher's gain comes from the same run (TODO: its own).
    cell = boards.get("cell-hi") or next((b for rx, b in boards.items() if rx.startswith("cell")), None)
    wifi = boards.get("wifi")
    if cell is not None and wifi is not None:
        # Same auto-setup as monitor/serve: the ISM plan is centred on the strongest 2.4 GHz AP.
        from .autosetup import plan_args, plan_ism, strongest_ap
        say("0/5 auto-setup: strongest 2.4 GHz access point")
        t0 = time.monotonic()
        command(wifi, "AHOP", 100, 300, "24")
        time.sleep(4.5)
        ap = strongest_ap(wifi.since(t0))
        command(wifi, "AHOP", 100, 1000, "ALL")
        pieces = plan_ism(ap["ch"] if ap else None)
        ack = command(cell, "ISMPLAN", *plan_args(pieces))
        res["steps"]["autosetup"] = {"ap": ap, "plan": plan_args(pieces), "ack": ack}
        say(f"  {ap} -> ISMPLAN {','.join(plan_args(pieces))} ({ack})")
    if cell is not None:
        lo, hi, *step = scan.split(":")
        say(f"cell: SCAN {scan}, ISM on, DUTY auto")
        command(cell, "SCAN", lo, hi, *step)
        command(cell, "ISM", "on")
        command(cell, "DUTY", "auto")

        say("1/5 main gain sweep")
        sweep = {}
        for g in gains:
            ack = command(cell, "GAIN", g)
            time.sleep(settle_s)
            m = gain_metrics(bins_from(_collect(cell, measure_s)))
            m["ack"] = ack
            sweep[str(g)] = m
            say(f"  gain {g}: floor {m['floor_dbfs']} dBFS, bands {m['bands']}, "
                f"full-scale cell {100 * m['cell_fullscale']:.2f}% ISM {100 * m['ism_fullscale']:.2f}%")
            cell.trim(time.monotonic() - 1)
        ok = [g for g in gains if sweep[str(g)]["cell_fullscale"] <= CELL_CLIP_MAX]
        cell_gain = max(ok) if ok else min(gains)
        res["steps"]["main_gain"] = {"sweep": sweep, "rule": f"highest gain with <= {100 * CELL_CLIP_MAX}% "
                                     "full-scale bin peaks outside ISM", "chosen": cell_gain}
        command(cell, "GAIN", cell_gain)

        say("2/5 ISM gain sweep")
        isweep = {}
        for g in ism_gains:
            ack = command(cell, "GAIN", g, "ism")
            time.sleep(settle_s)
            m = gain_metrics(bins_from(_collect(cell, measure_s)))
            isweep[str(g)] = {"ism_fullscale": m["ism_fullscale"], "ism_max_peak_dbfs": m["ism_max_peak_dbfs"],
                              "ism_above_floor_db": m["bands"].get("2.4 GHz ISM"), "ack": ack}
            say(f"  ISM gain {g}: full-scale {100 * m['ism_fullscale']:.3f}%, max peak {m['ism_max_peak_dbfs']} dBFS")
            cell.trim(time.monotonic() - 1)
        ism_gain = pick_knee(sorted(ism_gains, reverse=True),
                             {g: isweep[str(g)]["ism_fullscale"] for g in ism_gains}, ISM_CLIP_MAX)
        res["steps"]["ism_gain"] = {"sweep": isweep, "rule": f"highest ISM gain with <= {100 * ISM_CLIP_MAX}% "
                                    "full-scale bin peaks, else where the next lower gain cuts them by < 20 %",
                                    "chosen": ism_gain}
        command(cell, "GAIN", ism_gain, "ism")

        say("3/5 duty margin sweep (keep phones and other transmitters near the antenna idle)")
        time.sleep(15)                                  # gain changes reset the floors: let them settle
        msweep, quiet, last = {}, None, None
        for m_db in margins:
            ack = command(cell, "DUTY", "auto", m_db)
            time.sleep(settle_s)
            b = bins_from(_collect(cell, measure_s))
            quiet = quiet if quiet else quiet_bins(b)
            d = [x for f in quiet for x in b.duty.get(f, [])]
            busy = st.mean(d) if d else None
            msweep[str(m_db)] = {"quiet_busy": busy, "quiet_bins": len(quiet), "ack": ack}
            say(f"  margin {m_db} dB: idle busy in {len(quiet)} quiet bins {100 * busy:.2f}%" if busy is not None
                else f"  margin {m_db} dB: no data")
            last = b
            cell.trim(time.monotonic() - 1)
        margin = pick_knee(sorted(margins), {m_db: msweep[str(m_db)]["quiet_busy"] for m_db in margins},
                           QUIET_BUSY_MAX)
        res["steps"]["duty_margin"] = {"sweep": msweep, "rule": f"smallest margin with <= {100 * QUIET_BUSY_MAX}% "
                                       "idle busy in quiet bins, else where the next margin cuts it by < 20 %",
                                       "chosen": margin}
        command(cell, "DUTY", "auto", margin)

        say("4/5 spurs")
        res["steps"]["spurs"] = spurs(last) if last else []
        say(f"  {len(res['steps']['spurs'])} steady bins >= 6 dB above their step: "
            f"{[s['mhz'] for s in res['steps']['spurs']][:20]}")

        say("5/5 dwell rate")
        f, bw = dwell.split(":")
        t0 = time.monotonic()
        ack = command(cell, "DWELL", f, bw, 6)
        time.sleep(7)
        ps = [r for r in cell.since(t0) if isinstance(r, Dwell)]
        ts = [p.t_us for p in ps]
        gaps = [b - a for a, b in zip(ts, ts[1:])]
        res["steps"]["dwell"] = {"f_mhz": int(f), "bw_mhz": int(bw), "records": len(ps),
                                 "captures_per_s": round(len(ps) / 6, 1),
                                 "spacing_us_median": st.median(gaps) if gaps else None,
                                 "slice_us": ps[0].slice_us if ps else None, "ack": ack}
        say(f"  {res['steps']['dwell']['captures_per_s']} captures/s, spacing {res['steps']['dwell']['spacing_us_median']} us")
        time.sleep(1)
        res["apply"] = {"cell_gain": cell_gain, "ism_gain": ism_gain, "duty_margin_db": margin}
    else:
        say("no cell board: S3 steps skipped")

    # Passive boards: everything they sent during the run.
    wifi, ble = boards.get("wifi"), boards.get("ble")
    if wifi is not None:
        per = defaultdict(lambda: {"noise": [], "rssi": []})
        for r in wifi.since(t_start):
            if isinstance(r, WifiTx):
                per[r.ch]["noise"].append(r.noise)
                per[r.ch]["rssi"].append(r.rssi_max)
        res["steps"]["wifi"] = {str(ch): {"noise_dbm_median": st.median(v["noise"]), "rssi_max": max(v["rssi"]),
                                          "records": len(v["rssi"])} for ch, v in sorted(per.items())}
        say(f"wifi: {len(per)} channels heard; noise floor median "
            f"{st.median(x for v in per.values() for x in v['noise']) if per else None} dBm")
    if ble is not None:
        rs = [r.rssi for r in ble.since(t_start) if isinstance(r, BleAdv)]
        dur = max(1.0, time.monotonic() - t_start)
        res["steps"]["ble"] = {"adverts_per_s": round(len(rs) / dur, 1), "rssi_p10": _pct(rs, 0.1),
                               "rssi_p50": _pct(rs, 0.5), "rssi_p90": _pct(rs, 0.9)}
        say(f"ble: {res['steps']['ble']}")
    return res


def to_markdown(res: dict) -> str:
    s = res["steps"]
    out = [f"## Calibration {res['id']}", "", f"- Setup: {res['setup']}", f"- Time: {res['time']}",
           "- Boards: " + ", ".join(f"{rx} ({b['fw']}, {b['port']})" for rx, b in res["boards"].items()),
           f"- Applied: `{json.dumps(res['apply'])}`", ""]
    if "autosetup" in s:
        out += ["### Auto-setup", "", f"Strongest 2.4 GHz AP: `{s['autosetup']['ap']}`; ISM plan "
                f"`{','.join(s['autosetup']['plan'])}`", ""]
    if "main_gain" in s:
        out += ["### Main gain (wide scan " + res["params"]["scan"] + ")", "",
                "| Gain | Floor dBFS | " + " | ".join(f"{b} dB" for b in BANDS) + " | Full-scale cell | Full-scale ISM |",
                "| --- | --- | " + " | ".join("---" for _ in BANDS) + " | --- | --- |"]
        for g, m in s["main_gain"]["sweep"].items():
            out.append(f"| {g} | {m['floor_dbfs']} | " + " | ".join(str(m["bands"].get(b, "")) for b in BANDS)
                       + f" | {100 * m['cell_fullscale']:.2f}% | {100 * m['ism_fullscale']:.2f}% |")
        out += ["", f"Rule: {s['main_gain']['rule']}. Chosen: **{s['main_gain']['chosen']}**.", ""]
    if "ism_gain" in s:
        out += ["### ISM gain", "", "| ISM gain | Full-scale | Max peak dBFS | ISM above floor dB |",
                "| --- | --- | --- | --- |"]
        for g, m in s["ism_gain"]["sweep"].items():
            out.append(f"| {g} | {100 * m['ism_fullscale']:.3f}% | {m['ism_max_peak_dbfs']} | {m['ism_above_floor_db']} |")
        out += ["", f"Rule: {s['ism_gain']['rule']}. Chosen: **{s['ism_gain']['chosen']}**.", ""]
    if "duty_margin" in s:
        out += ["### Duty margin", "", "| Margin dB | Idle busy (quiet bins) |", "| --- | --- |"]
        for m_db, m in s["duty_margin"]["sweep"].items():
            qb = m["quiet_busy"]
            out.append(f"| {m_db} | {'' if qb is None else f'{100 * qb:.2f}%'} |")
        out += ["", f"Rule: {s['duty_margin']['rule']}. Chosen: **{s['duty_margin']['chosen']}**.", ""]
    if "spurs" in s:
        out += ["### Spurs", "", ", ".join(f"{x['mhz']} MHz (+{x['above_step_db']} dB)" for x in s["spurs"]) or "none", ""]
    if "dwell" in s:
        d = s["dwell"]
        out += ["### Dwell", "", f"{d['f_mhz']} MHz / {d['bw_mhz']} MHz: {d['captures_per_s']} captures/s, "
                f"spacing {d['spacing_us_median']} us, slice {d['slice_us']} us", ""]
    if "wifi" in s:
        out += ["### Wi-Fi (C5)", "", "| Ch | Noise dBm | Strongest RSSI | Records |", "| --- | --- | --- | --- |"]
        out += [f"| {ch} | {v['noise_dbm_median']} | {v['rssi_max']} | {v['records']} |" for ch, v in s["wifi"].items()]
        out.append("")
    if "ble" in s:
        out += ["### BLE (C5)", "", f"`{json.dumps(s['ble'])}`", ""]
    return "\n".join(out)


def save(res: dict, apply: bool) -> list[Path]:
    CAL_DIR.mkdir(parents=True, exist_ok=True)
    j = CAL_DIR / f"{res['id']}.json"
    m = CAL_DIR / f"{res['id']}.md"
    j.write_text(json.dumps(res, indent=1), encoding="utf-8")
    m.write_text(to_markdown(res), encoding="utf-8")
    paths = [j, m]
    if apply and res.get("apply"):
        CAL_PATH.write_text(json.dumps(res, indent=1), encoding="utf-8")
        paths.append(CAL_PATH)
    return paths


def add_calibrate_parser(sub, probing) -> None:
    sp = sub.add_parser("calibrate", help="measure the RF set-up and pick gains / duty margin (docs/calibration.md)")
    probing(sp)
    sp.add_argument("--setup", required=True,
                    help='what is connected, e.g. "bench: DevKitC PCB antenna, no LNA, no divider"')
    sp.add_argument("--apply", action="store_true",
                    help="also write calibration/current.json, sent to the boards by monitor/serve at start")
    sp.add_argument("--scan", default="1840:2700:40", help="cell scan for the sweeps (LO:HI:STEP MHz)")
    sp.add_argument("--gains", default="60,54,48,42", help="main gain indexes to try")
    sp.add_argument("--ism-gains", default="52,48,44,40", help="ISM gain indexes to try")
    sp.add_argument("--margins", default="6,8,10,12,14", help="DUTY,auto margins to try (dB)")
    sp.add_argument("--dwell", default="1880:20", help="F:BW (MHz) for the dwell-rate check")
    sp.add_argument("--measure", type=float, default=10.0, help="seconds per measurement (default 10)")
    sp.set_defaults(fn=cmd_calibrate)


def cmd_calibrate(args) -> int:
    from rich.console import Console
    from .ports import discover
    console = Console()
    with console.status("probing serial ports..."):
        infos = discover(timeout=args.probe_timeout, all_ports=getattr(args, "all_ports", False))
    if not infos:
        console.print("[red]no boards found[/]")
        return 1
    boards = {}
    try:
        for rx, info in infos.items():
            boards[rx] = Board(info)
        ints = lambda s: [int(x) for x in s.split(",") if x.strip()]  # noqa: E731
        res = run(boards, args.setup, scan=args.scan, gains=ints(args.gains), ism_gains=ints(args.ism_gains),
                  margins=ints(args.margins), dwell=args.dwell, measure_s=args.measure, say=console.print)
    finally:
        for b in boards.values():
            b.close()
    for p in save(res, args.apply):
        console.print(f"wrote {p}")
    if args.apply and not res.get("apply"):
        console.print("[yellow]nothing to apply (no cell board)[/]")
    return 0


def rechoose(res: dict) -> dict:
    """Re-apply the current selection rules to a saved run (no hardware needed)."""
    s = res["steps"]
    if "ism_gain" in s:
        sw = s["ism_gain"]["sweep"]
        gs = sorted((int(g) for g in sw), reverse=True)
        s["ism_gain"]["chosen"] = pick_knee(gs, {g: sw[str(g)]["ism_fullscale"] for g in gs}, ISM_CLIP_MAX)
        res["apply"]["ism_gain"] = s["ism_gain"]["chosen"]
        s["ism_gain"]["rule"] = (f"highest ISM gain with <= {100 * ISM_CLIP_MAX}% full-scale bin peaks, else where "
                                 "the next lower gain cuts them by < 20 %")
    if "duty_margin" in s:
        sw = s["duty_margin"]["sweep"]
        ms = sorted(int(m) for m in sw)
        s["duty_margin"]["chosen"] = pick_knee(ms, {m: sw[str(m)]["quiet_busy"] for m in ms}, QUIET_BUSY_MAX)
        res["apply"]["duty_margin_db"] = s["duty_margin"]["chosen"]
        s["duty_margin"]["rule"] = (f"smallest margin with <= {100 * QUIET_BUSY_MAX}% idle busy in quiet bins, else "
                                    "where the next margin cuts it by < 20 %")
    return res
