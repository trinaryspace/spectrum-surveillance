"""`sss timeline`: one row per time step of a recording, for finding events (downloads, audio
streams, calls) by eye: marks, the busiest Wi-Fi transmitters against their baseline, ISM channel
occupancy, the Bluetooth-gap duty and n41 activity.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable, Iterator

from .activity import Activity, WifiActivity
from .proto import WifiTx, is_bogus_transmitter, parse
from .record import META
from .view import fmt_x

NS = 1_000_000_000


@dataclass
class TimelineRow:
    t_ns: int                       # end of the step (host monotonic)
    offset_s: float                 # since the first line
    wall: str                       # HH:MM:SS local, or +offset when the start time is unknown
    marks: list[str] = field(default_factory=list)
    wifi: list[WifiActivity] = field(default_factory=list)
    ch_busy: dict = field(default_factory=dict)
    bt_gap: float | None = None
    x_bt_gap: float | None = None
    bt_masked_s: int = 0
    bt_masked_ch: int | None = None
    n41_duty: float | None = None
    x_n41: float | None = None
    n41_peak: float | None = None


def _short(addr: str) -> str:
    return addr[-5:]


def _tx_text(r: WifiActivity) -> str:
    name = r.label if r.label != r.addr else r.addr
    rate = f"{r.data_fps:.0f}fr/s" if r.data_bps is None else f"{r.data_bps / 1000:.1f}kB/s"
    if r.ctl_fps:
        rate += f" {r.ctl_fps:.0f}ctl/s"
    return f"{name}({_short(r.addr)}) ch{r.ch} {rate} {fmt_x(r.x)}"


def format_row(r: TimelineRow) -> str:
    def pct(v):
        return "-" if v is None else f"{100 * v:.0f}"

    marks = ("[" + " ".join(r.marks) + "] ") if r.marks else ""
    ism = "/".join(pct(r.ch_busy.get(c)) for c in (1, 6, 11))
    bt = "-" if r.bt_gap is None else f"{100 * r.bt_gap:.1f}%"
    if r.bt_masked_s:
        bt += f" (ch{r.bt_masked_ch} surge {r.bt_masked_s}s out)"
    n41 = "-" if r.n41_duty is None else f"{100 * r.n41_duty:.1f}%"
    pk = "-" if r.n41_peak is None else f"{r.n41_peak:.0f}"
    wifi = "; ".join(_tx_text(w) for w in r.wifi)
    return (f"{r.wall} {marks}ISM1/6/11 {ism}%  BT {bt} {fmt_x(r.x_bt_gap)}  "
            f"n41 {n41} {fmt_x(r.x_n41)} pk {pk}  | {wifi}")


def timeline(lines: Iterable[tuple[int, str, str]], step_s: float = 10.0, top: int = 5,
             baseline_s: float = 600.0) -> Iterator[TimelineRow]:
    """Rows from (host_ns, rx_id, line) triples, metadata lines included (see read_recording)."""
    step = int(step_s * NS)
    act = Activity(window_s=step_s, baseline_s=baseline_s)
    wall_off: int | None = None
    t0 = t_next = None
    pending: list[tuple[int, str]] = []
    last_ns = None

    def row(t_ns: int) -> TimelineRow:
        if wall_off is not None:
            wall = time.strftime("%H:%M:%S", time.localtime((t_ns + wall_off) / NS))
        else:
            wall = f"+{(t_ns - t0) / NS:7.0f}s"
        marks = [m for ts, m in pending if ts <= t_ns]
        pending[:] = [(ts, m) for ts, m in pending if ts > t_ns]
        r = TimelineRow(t_ns, (t_ns - t0) / NS, wall, marks, act.wifi_rows(t_ns)[:top])
        sp = act.spectrum(t_ns)
        if sp is not None:
            r.ch_busy = sp.ch_busy
            r.bt_gap, r.x_bt_gap = sp.bt_gap, sp.x_bt_gap
            r.bt_masked_s, r.bt_masked_ch = sp.bt_gap_masked_s, sp.bt_gap_masked_ch
            r.n41_duty, r.x_n41, r.n41_peak = sp.n41_duty, sp.x_n41, sp.n41_peak
        return r

    for host_ns, rx_id, line in lines:
        if rx_id == META:
            if line.startswith("start wall_ns="):
                kv = dict(p.split("=", 1) for p in line.split() if "=" in p)
                try:
                    wall_off = int(kv["wall_ns"]) - int(kv["mono_ns"])
                except (KeyError, ValueError):
                    pass
            elif line.startswith("mark "):
                parts = line.split()
                pending.append((host_ns, parts[1] if len(parts) > 1 else "?"))
            continue
        if t0 is None:
            t0, t_next = host_ns, host_ns + step
        while host_ns >= t_next:
            yield row(t_next)
            t_next += step
        last_ns = host_ns
        rec = parse(line)
        if rec is None or (isinstance(rec, WifiTx) and is_bogus_transmitter(rec.addr2)):
            continue
        act.feed(rx_id, rec, host_ns)
    # A last, partial step: only when it covers at least half a step (or it holds marks).
    if last_ns is not None and t_next is not None and (last_ns - (t_next - step) >= step // 2 or pending):
        yield row(last_ns)
