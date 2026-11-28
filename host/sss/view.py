"""Rich renderables for the live monitor and the replay summary."""
from __future__ import annotations

import math

from rich.columns import Columns
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .activity import Activity
from .emitters import EmitterTable
from .pipeline import NS, Pipeline
from .spectrum import Spectrum

_COUNTER_KEYS = ("odrop", "qdrop", "aggfull", "rx", "heap")


def _age(now_ns: int, t_ns: int) -> str:
    s = max(0.0, (now_ns - t_ns) / NS)
    return f"{s:.0f}s" if s < 120 else f"{s / 60:.0f}m"


def _rssi_style(rssi: float) -> str:
    if rssi >= -60:
        return "bold green"
    if rssi >= -75:
        return "yellow"
    return "dim"


def board_panels(pipe: Pipeline, now_ns: int) -> Columns:
    panels = []
    for rx_id in sorted(pipe.boards):
        b = pipe.boards[rx_id]
        t = Table.grid(padding=(0, 1))
        t.add_column(style="cyan")
        t.add_column()
        if b.hello:
            t.add_row("fw", f"{b.hello.board} {b.hello.fw_version}")
        if b.port:
            t.add_row("port", f"{b.port} sn={b.serial_number or '?'}")
        t.add_row("lines/s", f"{b.rate.rate(now_ns):.0f}  (total {b.lines})")
        ctrs = "  ".join(f"{k}={b.counters[k]}" for k in _COUNTER_KEYS if k in b.counters)
        if ctrs:
            t.add_row("counters", ctrs)
        if b.host_drops:
            t.add_row("host drops", Text(str(b.host_drops), style="red"))
        if b.channel is not None:
            t.add_row("channel", str(b.channel))
        c = b.clock
        if c.ready:
            res = "" if math.isnan(c.residual_us) else f"  rms {c.residual_us:.0f} us"
            t.add_row("clock", f"{c.drift_ppm:+.1f} ppm{res}")
        if b.logs or b.malformed:
            t.add_row("other", f"log {b.logs}  bad {b.malformed}")
        if b.replies:
            r = b.replies[-1]
            txt = f"ACK {r.command},{','.join(r.args)}" if r.type == "ACK" else f"ERR {r.command} {r.reason}"
            t.add_row("last reply", Text(txt, style="green" if r.type == "ACK" else "red"))
        stale = now_ns - b.last_ns > 3 * NS
        title = f"[bold]{rx_id}[/]" + (" [red](silent)[/]" if stale else "")
        panels.append(Panel(t, title=title, expand=False))
    return Columns(panels)


def emitter_tables(table: EmitterTable, now_ns: int, rows: int = 25) -> list[Table]:
    aps, clients = table.wifi_rows(now_ns)
    out = []

    t = Table(title=f"Wi-Fi access points ({len(aps)})", title_justify="left", expand=False)
    for col in ("SSID", "BSSID", "ch", "MHz", "RSSI", "max", "frames", "age"):
        t.add_column(col, justify="right" if col in ("ch", "MHz", "RSSI", "max", "frames", "age") else "left")
    for r in aps[:rows]:
        chs = str(r.ch) + ("*" if len(r.channels) > 1 else "")
        t.add_row(r.label, r.addr + (" (r)" if r.randomized else ""), chs, str(r.freq_mhz or "?"),
                  Text(str(r.rssi_last), style=_rssi_style(r.rssi_last)), str(r.rssi_max), str(r.count),
                  _age(now_ns, r.last_ns))
    out.append(t)

    t = Table(title=f"Wi-Fi clients ({len(clients)})", title_justify="left", expand=False)
    for col in ("address", "rand", "associated / probing", "ch", "MHz", "RSSI", "max", "frames", "kinds", "age"):
        t.add_column(col, justify="right" if col in ("ch", "MHz", "RSSI", "max", "frames", "age") else "left")
    for r in clients[:rows]:
        chs = ",".join(str(c) for c in r.channels[:4]) + ("..." if len(r.channels) > 4 else "")
        t.add_row(r.addr, "yes" if r.randomized else "", r.label, chs, str(r.freq_mhz or "?"),
                  Text(str(r.rssi_last), style=_rssi_style(r.rssi_last)), str(r.rssi_max), str(r.count),
                  r.kinds, _age(now_ns, r.last_ns))
    out.append(t)

    ble = table.ble_rows()
    t = Table(title=f"BLE devices ({len(ble)})  2.4 GHz BLE", title_justify="left", expand=False)
    for col in ("address", "random", "label", "RSSI", "max", "avg", "adv/s", "adverts", "age"):
        t.add_column(col, justify="left" if col in ("address", "random", "label") else "right")
    for e in ble[:rows]:
        t.add_row(e.addr, "yes" if e.randomized else "", e.label,
                  Text(str(e.rssi_last), style=_rssi_style(e.rssi_last)), str(e.rssi_max),
                  f"{e.rssi_ewma:.0f}", f"{table.rate(e, now_ns):.1f}", str(e.count), _age(now_ns, e.last_ns))
    out.append(t)
    return out


def monitor_view(pipe: Pipeline, now_ns: int, rows: int = 25, footer: str = "",
                 marks: list[str] | None = None) -> Group:
    parts = [board_panels(pipe, now_ns), *activity_tables(pipe.activity, now_ns),
             *emitter_tables(pipe.table, now_ns, rows), *spectrum_tables(pipe.spectrum, now_ns)]
    if marks:
        parts.append(Text("marks: " + "   ".join(marks[-6:]), style="bold magenta"))
    if footer:
        parts.append(Text(footer, style="dim"))
    return Group(*parts)


def summary_view(pipe: Pipeline, rows: int = 25) -> Group:
    t = Table(title="Records per board", title_justify="left")
    types = sorted(pipe.type_counts())
    t.add_column("board")
    for ty in types:
        t.add_column(ty, justify="right")
    t.add_column("log", justify="right")
    t.add_column("bad", justify="right")
    t.add_column("lines", justify="right")
    for rx_id in sorted(pipe.boards):
        b = pipe.boards[rx_id]
        t.add_row(rx_id, *(str(b.records.get(ty, 0)) for ty in types), str(b.logs), str(b.malformed), str(b.lines))
    return Group(t, board_panels(pipe, pipe.now_ns), *activity_tables(pipe.activity, pipe.now_ns),
                 *emitter_tables(pipe.table, pipe.now_ns, rows),
                 *spectrum_tables(pipe.spectrum, pipe.now_ns))


_SPARK = " ▁▂▃▄▅▆▇█"


def spectrum_tables(spec: Spectrum, now_ns: int) -> list:
    """One row per band: a sparkline of 5 MHz blocks (height = dB above the noise floor, 0-16 dB)."""
    rows, floor = spec.band_rows(now_ns)
    out = []
    if rows:
        t = Table(title=f"Band power (cell / ISM)   floor {floor:.1f} dBFS, bars = dB above floor, 5 MHz each",
                  title_justify="left", expand=False)
        for col, j in (("band", "left"), ("MHz", "left"), ("level above floor", "left"), ("median", "right"),
                       ("strongest", "right"), ("at MHz", "right"), ("peak", "right"), ("duty", "right"),
                       ("seen", "right")):
            t.add_column(col, justify=j)
        for r in rows:
            spark = Text()
            for _, above in r["blocks"]:
                if above is None:
                    spark.append("·", style="dim")
                    continue
                k = max(0, min(len(_SPARK) - 1, int(round(above / 2))))
                style = "red" if above >= 12 else "yellow" if above >= 6 else "green"
                spark.append(_SPARK[k] if k else "_", style=style)
            t.add_row(r["name"], f"{r['lo']}-{r['hi']}", spark, f"{r['median']:.1f}", f"{r['best']:.1f}",
                      str(r["best_f"]), f"{r['peak']:.1f}", f"{100 * r['duty']:.0f}%", f"{100 * r['coverage']:.0f}%")
        out.append(t)
    fresh_c = [c for c in spec.carriers.values() if now_ns - c.last_ns <= spec.stale_ns]
    if fresh_c:
        c_t = Table(title=f"Carriers ({len(fresh_c)})", title_justify="left", expand=False)
        for col in ("centre MHz", "width MHz", "power dBFS", "gain", "clipped", "age"):
            c_t.add_column(col, justify="right")
        for c in sorted(fresh_c, key=lambda c: c.f_khz):
            c_t.add_row(f"{c.f_khz / 1000:.1f}", f"{c.bw_khz / 1000:.1f}", f"{c.p_dbfs:.1f}", str(c.gain_idx),
                        "yes" if c.clipped else "", _age(now_ns, c.last_ns))
        out.append(c_t)
    return out


# ---------------------------------------------------------------- activity


def fmt_x(x: float | None) -> str:
    if x is None:
        return "-"
    return f"x{x:.0f}" if x >= 10 else f"x{x:.1f}"


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{100 * v:.0f}"


def _x_style(x: float | None) -> str:
    if x is None:
        return "dim"
    return "bold red" if x >= 5 else "yellow" if x >= 2 else ""


def activity_lines(act: Activity, now_ns: int) -> list[Text]:
    """Compact ISM and n41 rows."""
    sp = act.spectrum(now_ns)
    if sp is None:
        return []
    ism = Text("ISM busy %  ")
    for ch in range(1, 12):
        v = sp.ch_busy.get(ch)
        x = None if v is None else v / max(sp.ch_busy_base.get(ch) or 0.0, 0.005)
        style = _x_style(x) if sp.ch_busy_base.get(ch) is not None else ""
        ism.append(f"ch{ch} {_pct(v)}  ", style=style)
    bt = sp.bt_gap
    base = "" if sp.bt_gap_base is None else f", base {100 * sp.bt_gap_base:.1f}%"
    ism.append(f"| BT gap {'-' if bt is None else f'{100 * bt:.1f}%'} ")
    ism.append(fmt_x(sp.x_bt_gap), style=_x_style(sp.x_bt_gap))
    ism.append(f" ({sp.bt_gap_bins} quiet bins{base})", style="dim")
    if sp.bt_gap_masked_s:
        ism.append(f" {sp.bt_gap_masked_s} s left out: Wi-Fi ch{sp.bt_gap_masked_ch} surge", style="yellow")
    n41 = Text("n41 2496-2690  ")
    n41.append(f"duty {'-' if sp.n41_duty is None else f'{100 * sp.n41_duty:.1f}%'} ")
    n41.append(fmt_x(sp.x_n41), style=_x_style(sp.x_n41))
    if sp.n41_db is not None:
        b = "" if sp.n41_db_base is None else f" (base {sp.n41_db_base:.1f})"
        n41.append(f"   mean {sp.n41_db:.1f} dBFS{b}")
    if sp.n41_peak is not None:
        n41.append(f"   peak {sp.n41_peak:.1f} dBFS", style="red" if sp.n41_peak > -6 else "")
    return [ism, n41]


def activity_tables(act: Activity, now_ns: int, rows: int = 10) -> list:
    out = []
    wrows = act.wifi_rows(now_ns)
    win = act.window_ns / NS
    if wrows:
        t = Table(title=f"Activity (last {win:.0f} s)   rates per second of listening on the channel, "
                        f"x = vs 10-min baseline", title_justify="left", expand=False)
        for col in ("transmitter", "address", "ch", "listen", "frames/s", "data/s", "kB/s", "ctl/s", "phy",
                    "x base", "RSSI"):
            t.add_column(col, justify="left" if col in ("transmitter", "address", "phy") else "right")
        for r in wrows[:rows]:
            kbs = "?" if r.data_bps is None else f"{r.data_bps / 1000:.1f}"
            cps = "?" if r.ctl_fps is None else f"{r.ctl_fps:.0f}"
            t.add_row(r.label[:28], r.addr, str(r.ch), f"{r.listen_s:.1f}s", f"{r.frames_ps:.0f}",
                      f"{r.data_fps:.0f}", kbs, cps, r.phy, Text(fmt_x(r.x), style=_x_style(r.x)),
                      Text(str(r.rssi_max), style=_rssi_style(r.rssi_max)))
        out.append(t)
    out.extend(activity_lines(act, now_ns))
    return out
