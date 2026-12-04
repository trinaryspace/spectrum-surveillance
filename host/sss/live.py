"""Live state for the `sss serve` dashboard: what every board is doing right now, and an event log.

    live = LiveState()
    live.board_info("wifi", port="COM12", serial="...", fw="...")
    live.feed(host_ns, rx_id, line)        # every raw line, metadata excluded
    live.snapshot(now_ns, wall_off_ns)     # -> the dict behind GET /now.json

It runs the same Pipeline as `sss monitor` (emitter table, activity tracker with baselines) with a
5 s activity window, so the page reacts within a few seconds. Once a second it looks for events:

  - surge:   a 20 MHz Wi-Fi channel in the S3's last second >= 30% busy and >= 3x its own typical
             level (the search half of search-and-track; the C5's busiest transmitter on that
             channel is named when the Wi-Fi board is listening there),
  - traffic: a Wi-Fi transmitter >= 5x its own baseline with real volume behind it,
  - bt:      the Bluetooth-gap measure >= 2.5x typical with no Wi-Fi surge masking it,
  - band:    a scanned cellular band (uplinks, n41) >= 3x its typical busy level,
  - board:   a board silent for 3 s, dropping lines, restarting (a cumulative counter in its N
             record went down) or answering ERR.

An event stays open while its condition holds and closes HOLD_S after it last held.

Separately it keeps every Wi-Fi record's and BLE advert's RSSI for FAST_KEEP_S, for the fast path
(`fast(...)` -> GET /fast.json): the page polls it about ten times a second, so signal strength
follows an antenna as it turns instead of the 5 s windows above.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field

import numpy as np

from .activity import F_LO_MHZ, Activity, wifi_ch_centre_mhz
from .pipeline import Pipeline
from .proto import BleAdv, Counters, Err, WifiTx

NS = 1_000_000_000
HOLD_S = 3.0
HIST_S = 120                     # seconds of per-board line history kept for sparklines
SILENT_S = 3.0

SURGE_BUSY, SURGE_X, SURGE_FLOOR = 0.30, 3.0, 0.05
TRAFFIC_X = 5.0
# Baselines need this many windows (30 s at the 5 s window) before "x usual" is trusted: in the first
# minute, and for a 5 GHz channel the hopping board barely visits, a few windows say little.
MIN_BASE_WINDOWS = 6
TRAFFIC_MIN = {"ctl": 30.0, "data_fps": 30.0, "data_bps": 20_000.0}
BT_X, BT_MIN = 2.5, 0.05
BAND_X, BAND_MIN = 3.0, 0.02
CH_SPAN_S = 30                   # the channel view sums this long: the hopping board visits each channel briefly
CH_HIST = 120                    # channel samples kept for "typical" (one per activity window: 10 min at 5 s)
FAST_KEEP_S = 60                 # per-record RSSI kept for the fast trace
FAST_LIST_S = 3.0                # fast.json lists what was heard this recently
FAST_NOW_S = 0.25                # "RSSI now" is the peak over this long (one 50 ms record is noisy)
FAST_MAX_PTS = 5000              # per address, whichever of this and FAST_KEEP_S is shorter
CELL_BANDS = [("AWS uplink", 1710, 1780), ("PCS uplink", 1850, 1910), ("n41 / B41", 2496, 2690)]

ROLES = {"wifi": "R1 · Wi-Fi (C5)", "ble": "R2 · BLE / 802.15.4 (C5)",
         "cell-lo": "R3 · PCS uplink watcher (S3)", "cell-hi": "R4 · analyzer (S3)", "base": "Base · encoder", "out": "Output"}
# Counters that only grow while a board runs: one going down means the board restarted.
CUMULATIVE = ("rx", "adv", "steps", "caps", "ctrl", "odrop")
COUNTER_KEYS = ("odrop", "nohost", "qdrop", "aggfull", "badaddr", "rx", "ctrl", "adv", "restart",
                "steps", "sps", "tune_err", "cap_err", "dwell_cps", "cyc_ms")


def _r(v, digits: int = 3):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return float(f"{f:.{digits}g}")


def _arr(a: np.ndarray, digits: int = 3) -> list:
    return [None if not np.isfinite(v) else float(f"{v:.{digits}g}") for v in a]


@dataclass
class Event:
    id: int
    kind: str                     # surge | traffic | bt | band | board | mark
    key: str
    severity: str                 # info | warning | critical
    title: str
    detail: str
    start_ns: int
    last_ns: int
    end_ns: int | None = None
    peak: float | None = None
    instant: bool = False         # a one-off (reboot, ERR, mark): closed as soon as it opens


class EventLog:
    def __init__(self, max_events: int = 300):
        self.events: deque[Event] = deque(maxlen=max_events)
        self.open: dict[str, Event] = {}
        self.next_id = 1

    def hold(self, now_ns: int, kind: str, key: str, title: str, detail: str, value: float | None = None,
             severity: str = "info") -> Event:
        k = f"{kind}:{key}"
        e = self.open.get(k)
        if e is None:
            e = Event(self.next_id, kind, key, severity, title, detail, now_ns, now_ns, peak=value)
            self.next_id += 1
            self.open[k] = e
            self.events.append(e)
        else:
            e.last_ns = now_ns
            e.detail = detail
            if value is not None and (e.peak is None or value > e.peak):
                e.peak = value
                e.title = title
        return e

    def once(self, now_ns: int, kind: str, key: str, title: str, detail: str, severity: str = "info") -> Event:
        e = Event(self.next_id, kind, key, severity, title, detail, now_ns, now_ns, now_ns, instant=True)
        self.next_id += 1
        self.events.append(e)
        return e

    def close_stale(self, now_ns: int) -> None:
        for k, e in list(self.open.items()):
            if now_ns - e.last_ns > HOLD_S * NS:
                e.end_ns = e.last_ns
                del self.open[k]


@dataclass
class _BoardLive:
    port: str = ""
    serial: str = ""
    fw: str = ""
    per_sec: deque = field(default_factory=lambda: deque(maxlen=HIST_S + 2))   # [sec, lines, Counter]
    last_ctr: dict = field(default_factory=dict)
    drops_seen: int = 0
    silent: bool = False
    replies_seen: int = 0


class LiveState:
    def __init__(self, window_s: float = 5.0, baseline_s: float = 600.0):
        self.pipe = Pipeline(use_clock=False)
        self.pipe.activity = Activity(window_s=window_s, baseline_s=baseline_s)
        self.events = EventLog()
        self.boards: dict[str, _BoardLive] = {}
        self.first_ns: int | None = None
        self.last_eval_sec: int | None = None
        self.ch_samples: deque = deque(maxlen=CH_HIST)    # (t_ns, Activity.channel_window())
        self.next_ch_ns: int | None = None
        self.lines = 0
        self.fast_rssi: dict[str, dict[str, deque]] = {"wifi": {}, "ble": {}}   # addr -> (host_ns, rssi)

    @property
    def act(self) -> Activity:
        return self.pipe.activity

    def board_info(self, rx_id: str, port: str = "", serial: str = "", fw: str = "") -> None:
        b = self.boards.setdefault(rx_id, _BoardLive())
        b.port, b.serial, b.fw = port or "", serial or "", fw or ""

    # ------------------------------------------------------------ feeding

    def feed(self, host_ns: int, rx_id: str, line: str) -> None:
        if self.first_ns is None:
            self.first_ns = host_ns
        self.lines += 1
        rec = self.pipe.feed(host_ns, rx_id, line)
        b = self.boards.setdefault(rx_id, _BoardLive())
        sec = host_ns // NS
        if not b.per_sec or b.per_sec[-1][0] != sec:
            b.per_sec.append([sec, 0, Counter()])
        b.per_sec[-1][1] += 1
        if isinstance(rec, WifiTx):
            self._hear_fast("wifi", rec.addr2, host_ns, rec.rssi_max)
        elif isinstance(rec, BleAdv):
            self._hear_fast("ble", rec.addr, host_ns, rec.rssi)
        if rec is not None:
            b.per_sec[-1][2][rec.type] += 1
            if isinstance(rec, Counters):
                went_down = [k for k in CUMULATIVE if isinstance(rec.values.get(k), int)
                             and isinstance(b.last_ctr.get(k), int) and rec.values[k] < b.last_ctr[k]]
                if went_down:
                    self.events.once(host_ns, "board", rx_id, f"{rx_id} restarted",
                                     f"its {', '.join(went_down)} counter{'s' if len(went_down) > 1 else ''} went back down",
                                     "warning")
                b.last_ctr = dict(rec.values)
            elif isinstance(rec, Err):
                self.events.once(host_ns, "board", rx_id, f"{rx_id} answered ERR",
                                 f"{rec.command}: {rec.reason}", "warning")
        self.tick(host_ns)

    def _hear_fast(self, kind: str, addr: str, host_ns: int, rssi: int) -> None:
        d = self.fast_rssi[kind].get(addr)
        if d is None:
            d = self.fast_rssi[kind][addr] = deque(maxlen=FAST_MAX_PTS)
        d.append((host_ns, rssi))

    def _prune_fast(self, now_ns: int) -> None:
        cut = now_ns - FAST_KEEP_S * NS
        for per in self.fast_rssi.values():
            for addr in [a for a, d in per.items() if d[-1][0] < cut]:
                del per[addr]
            for d in per.values():
                while d[0][0] < cut:
                    d.popleft()

    def fast(self, now_ns: int, wall_off_ns: int | None, addr: str | None = None,
             since_us: int | None = None) -> dict:
        """The fast path. RSSI now (peak over FAST_NOW_S, else the latest) and age for every Wi-Fi
        transmitter and BLE device heard in the last FAST_LIST_S; with `addr`, that Wi-Fi transmitter's
        every record after `since_us` (all FAST_KEEP_S without it), and the cursor for the next call."""
        def wall_ms(t):
            return (t + wall_off_ns) / 1e6 if wall_off_ns is not None else t / 1e6

        listed = {}
        for kind, per in self.fast_rssi.items():
            out = {}
            for a, d in per.items():
                t_last, r_last = d[-1]
                if now_ns - t_last > FAST_LIST_S * NS:
                    continue
                peak = None
                for t, r in reversed(d):
                    if now_ns - t > FAST_NOW_S * NS:
                        break
                    peak = r if peak is None else max(peak, r)
                out[a] = [r_last if peak is None else peak, _r((now_ns - t_last) / NS, 2)]
            listed[kind] = out
        res = {"now": wall_ms(now_ns), "wifi": listed["wifi"], "ble": listed["ble"], "trace": [], "cursor": since_us}
        d = self.fast_rssi["wifi"].get(addr) if addr else None
        if d:
            pts = list(d) if since_us is None else [(t, r) for t, r in d if t > since_us * 1000]
            res["trace"] = [[round(wall_ms(t), 1), r] for t, r in pts]
            if pts:
                res["cursor"] = pts[-1][0] // 1000
        return res

    def mark(self, host_ns: int, key: str, stamp: str) -> None:
        self.events.once(host_ns, "mark", key, f"Mark {key}", f"pressed at {stamp}")

    def tick(self, now_ns: int) -> None:
        sec = now_ns // NS
        if self.last_eval_sec == sec:
            return
        self.last_eval_sec = sec
        self._evaluate(now_ns)

    # ------------------------------------------------------------ events

    def _sample_channels(self, now_ns: int) -> None:
        """One non-overlapping sample of the Wi-Fi board's per-channel counts per activity window."""
        w = self.act.window_ns
        if self.next_ch_ns is None:
            self.next_ch_ns = now_ns + w
            return
        if now_ns < self.next_ch_ns:
            return
        if self.act.wifi_boards:
            self.ch_samples.append((now_ns, self.act.channel_window(now_ns)))
        self.next_ch_ns += w
        if self.next_ch_ns <= now_ns:
            self.next_ch_ns = now_ns + w

    def _evaluate(self, now_ns: int) -> None:
        act, ev = self.act, self.events
        self._prune_fast(now_ns)
        self._sample_channels(now_ns)
        wifi_rows = act.wifi_rows(now_ns)

        # Board health
        for rx, bl in self.boards.items():
            st = self.pipe.boards.get(rx)
            if st is None:
                continue
            age = (now_ns - st.last_ns) / NS
            if st.lines and age > SILENT_S:
                ev.hold(now_ns, "board", f"{rx}-silent", f"{rx} is silent", f"no line for {age:.0f} s",
                        age, "critical")
            drops = int(st.counters.get("odrop", 0) or 0) if isinstance(st.counters.get("odrop"), int) else 0
            if bl.drops_seen and drops > bl.drops_seen:
                ev.hold(now_ns, "board", f"{rx}-drops", f"{rx} is dropping lines",
                        f"output drops {drops - bl.drops_seen} since the last report (odrop {drops})",
                        float(drops), "warning")
            bl.drops_seen = drops

        spec_ready = len(act.hist_duty) >= MIN_BASE_WINDOWS
        # S3: a Wi-Fi channel surging in the last second. The channel is the one standing out most
        # above the band-wide level that second: a strong transmitter next to the antenna (an
        # upload) lifts the whole band, and the raw busiest channel can then be any of them.
        last = act.last_second(now_ns)
        if last is not None and act.base_duty is not None and spec_ready:
            ism = last[2400 - F_LO_MHZ:2484 - F_LO_MHZ]
            band_lvl = float(np.nanmedian(ism)) if np.isfinite(ism).any() else 0.0
            best = None
            for ch in range(1, 14):
                c = wifi_ch_centre_mhz(ch)
                busy, base = act.band(last, c - 10, c + 10)
                if busy is None or busy < SURGE_BUSY:
                    continue
                x = busy / max(base or 0.0, SURGE_FLOOR)
                if x >= SURGE_X and (best is None or busy - band_lvl > best[1] - band_lvl):
                    best = (ch, busy, base, x)
            if best:
                ch, busy, base, x = best
                near = [r for r in wifi_rows if r.ch is not None and abs(r.ch - ch) <= 2 and r.ch <= 14]
                if near:
                    top = max(near, key=lambda r: r.score)
                    who = f"Wi-Fi board hears {top.label} ({top.addr}) on ch {top.ch}"
                else:
                    who = "Wi-Fi board not listening there right now"
                wide = (f" Whole band raised to {100 * band_lvl:.0f}%: a strong transmitter close to the antenna."
                        if band_lvl >= SURGE_BUSY else "")
                ev.hold(now_ns, "surge", f"ch{ch}", f"2.4 GHz channel {ch} surge",
                        f"S3 {100 * busy:.0f}% busy, typically {100 * (base or 0):.0f}%. {who}.{wide}", busy)

        # C5: a transmitter well above its own baseline
        for r in wifi_rows:
            x = r.x
            if x is None or x < TRAFFIC_X or self.base_windows(r.addr) < MIN_BASE_WINDOWS:
                continue
            vol = ((r.ctl_fps or 0) >= TRAFFIC_MIN["ctl"] or r.data_fps >= TRAFFIC_MIN["data_fps"]
                   or (r.data_bps or 0) >= TRAFFIC_MIN["data_bps"])
            if not vol:
                continue
            parts = [f"{r.frames_ps:.0f} frames/s"]
            if r.ctl_fps:
                parts.append(f"{r.ctl_fps:.0f} control/s")
            if r.data_bps:
                parts.append(f"{r.data_bps / 1000:.1f} kB/s")
            ev.hold(now_ns, "traffic", r.addr, f"Traffic: {r.label}",
                    f"ch {r.ch}, {', '.join(parts)}, x{x:.0f} its usual", x)

        sp = act.spectrum(now_ns)
        if sp is not None and spec_ready:
            xb = sp.x_bt_gap
            if xb is not None and xb >= BT_X and (sp.bt_gap or 0) >= BT_MIN and not sp.bt_gap_masked_s:
                ev.hold(now_ns, "bt", "gap", "Bluetooth-like hopping",
                        f"quiet parts of 2.4 GHz {100 * sp.bt_gap:.1f}% busy, x{xb:.1f} typical "
                        f"(Classic Bluetooth, or another wideband source)", xb)
            w = act.spec_window(now_ns)
            if w is not None and act.base_duty is not None:
                duty = w[0]
                for name, lo, hi in CELL_BANDS:
                    busy, base = act.band(duty, lo, hi)
                    if busy is None or base is None:
                        continue
                    x = busy / max(base, 0.005)
                    if busy >= BAND_MIN and x >= BAND_X:
                        ev.hold(now_ns, "band", name, f"{name} active",
                                f"{100 * busy:.1f}% busy, typically {100 * base:.1f}%", x)
        ev.close_stale(now_ns)

    def wifi_channels(self, now_ns: int) -> list[dict]:
        """Per channel over the last CH_SPAN_S: rates per second listened, devices, the busiest one,
        and the typical traffic (median over the samples kept)."""
        acc: dict[int, dict] = {}
        hist: dict[int, list] = {}
        for t, sample in self.ch_samples:
            recent = now_ns - t <= CH_SPAN_S * NS
            for ch, c in sample.items():
                if c["listen_s"] >= 0.2:
                    hist.setdefault(ch, []).append((c["nd"] + c["nc"]) / c["listen_s"])
                if not recent:
                    continue
                a = acc.setdefault(ch, {"listen_s": 0.0, "n": 0, "nd": 0, "nc": 0, "tx": {}, "last": None})
                a["listen_s"] += c["listen_s"]
                a["n"] += c["n"]
                a["nd"] += c["nd"]
                a["nc"] += c["nc"]
                if c["listen_s"] > 0:
                    a["last"] = t
                for addr, v in c["tx"].items():
                    x = a["tx"].setdefault(addr, [0, 0, 0, -127])
                    x[0] += v[0]
                    x[1] += v[1]
                    x[2] += v[2]
                    x[3] = max(x[3], v[3])
        out = []
        for ch in sorted(set(acc) | set(hist)):
            a = acc.get(ch)
            base = float(np.median(hist[ch])) if len(hist.get(ch, ())) >= MIN_BASE_WINDOWS else None
            row = {"ch": ch, "band": "2.4" if ch <= 14 else "5", "base": _r(base), "listen_s": 0.0,
                   "fps": None, "data": None, "ctl": None, "traffic": None, "x": None, "devices": 0,
                   "top": None, "age_s": None}
            if a and a["listen_s"] >= 0.05:
                ls = a["listen_s"]
                traffic = (a["nd"] + a["nc"]) / ls
                row.update(listen_s=_r(ls), fps=_r(a["n"] / ls), data=_r(a["nd"] / ls), ctl=_r(a["nc"] / ls),
                           traffic=_r(traffic), devices=sum(1 for v in a["tx"].values() if v[0] or v[2]),
                           x=_r(traffic / max(base, 1.0)) if base is not None else None,
                           age_s=_r((now_ns - a["last"]) / NS) if a["last"] else None)
                if a["tx"]:
                    addr, v = max(a["tx"].items(), key=lambda kv: (kv[1][1] + kv[1][2], kv[1][0]))
                    label, is_ap = self.act.label(addr)
                    row["top"] = {"addr": addr, "label": label, "is_ap": is_ap, "traffic": _r((v[1] + v[2]) / ls),
                                  "fps": _r(v[0] / ls), "rssi": v[3]}
            out.append(row)
        return out

    def base_windows(self, addr: str) -> int:
        """How many windows a transmitter's baseline is built from."""
        tx = self.act.txs.get(addr)
        return max(len(tx.hist_fps), len(tx.hist_cps)) if tx else 0

    # ------------------------------------------------------------ snapshot

    def _spans(self, duty: np.ndarray) -> list[tuple[int, int]]:
        have = np.isfinite(duty)
        spans, start, gap = [], None, 0
        for i, h in enumerate(have):
            if h:
                if start is None:
                    start = i
                gap = 0
            elif start is not None:
                gap += 1
                if gap > 5:
                    spans.append((start, i - gap + 1))
                    start, gap = None, 0
        if start is not None:
            spans.append((start, len(have) - gap))
        return [(a + F_LO_MHZ, b + F_LO_MHZ) for a, b in spans if b - a >= 3]

    def snapshot(self, now_ns: int, wall_off_ns: int | None) -> dict:
        self.tick(now_ns)
        act = self.act

        def wall_ms(t):
            return None if t is None or wall_off_ns is None else (t + wall_off_ns) / 1e6

        boards = []
        for rx in sorted(set(self.boards) | set(self.pipe.boards)):
            bl = self.boards.get(rx) or _BoardLive()
            st = self.pipe.boards.get(rx)
            sec_now = now_ns // NS
            hist = {s: n for s, n, _ in bl.per_sec}
            lps_hist = [hist.get(s, 0) for s in range(sec_now - HIST_S, sec_now)]
            rec_rate = Counter()
            for s, _, c in bl.per_sec:
                if sec_now - 5 <= s < sec_now:
                    rec_rate.update(c)
            age = (now_ns - st.last_ns) / NS if st and st.lines else None
            state = "waiting" if age is None else "silent" if age > SILENT_S else "ok"
            if state == "ok" and any(e.key.startswith(rx) and e.kind == "board" for e in self.events.open.values()):
                state = "warning"
            ctr = {k: st.counters[k] for k in COUNTER_KEYS if st and k in st.counters}
            reply = None
            if st and st.replies:
                r = st.replies[-1]
                reply = (f"ACK {r.command}" + ("," + ",".join(r.args) if r.args else "")) if r.type == "ACK" \
                    else f"ERR {r.command} {r.reason}"
            boards.append({
                "rx_id": rx, "role": ROLES.get(rx, rx), "state": state,
                "port": bl.port, "serial": bl.serial,
                "fw": (st.hello.fw_version if st and st.hello else bl.fw),
                "board": st.hello.board if st and st.hello else "",
                "lines": st.lines if st else 0, "age_s": _r(age), "lps": _r(st.rate.rate(now_ns) if st else 0),
                "lps_hist": lps_hist,
                "rec_ps": {k: _r(v / 5) for k, v in sorted(rec_rate.items())},
                "channel": st.channel if st else None, "counters": ctr,
                "logs": st.logs if st else 0, "malformed": st.malformed if st else 0,
                "last_log": st.last_log if st else "", "reply": reply,
            })

        # Spectrum now: every measured stretch, now vs typical
        spans = []
        w = act.spec_window(now_ns)
        if w is not None:
            duty, db, peak = w
            bd = act.base_duty if act.base_duty is not None else np.full(act.nbins, np.nan)
            for lo, hi in self._spans(duty):
                a, b = lo - F_LO_MHZ, hi - F_LO_MHZ
                spans.append({"lo": lo, "hi": hi, "duty": _arr(duty[a:b]), "base": _arr(bd[a:b]),
                              "db": _arr(db[a:b]), "peak": _arr(np.where(np.isfinite(peak[a:b]), peak[a:b], np.nan))})
        sp = act.spectrum(now_ns)
        spec = None
        if sp is not None:
            spec = {
                "ism": _r(sp.ism_duty), "ism_base": _r(sp.ism_duty_base),
                "channels": [{"ch": ch, "busy": _r(sp.ch_busy.get(ch)), "base": _r(sp.ch_busy_base.get(ch))}
                             for ch in range(1, 12)],
                "bt": _r(sp.bt_gap), "bt_base": _r(sp.bt_gap_base), "bt_x": _r(sp.x_bt_gap),
                "bt_masked_s": sp.bt_gap_masked_s, "bt_masked_ch": sp.bt_gap_masked_ch,
                "n41": _r(sp.n41_duty), "n41_base": _r(sp.n41_duty_base),
            }
            if w is not None and act.base_duty is not None:
                spec["bands"] = []
                for name, lo, hi in CELL_BANDS:
                    busy, base = act.band(w[0], lo, hi)
                    if busy is not None:
                        spec["bands"].append({"name": name, "lo": lo, "hi": hi, "busy": _r(busy), "base": _r(base)})

        wifi = []
        for r in act.wifi_rows(now_ns)[:40]:
            wifi.append({"addr": r.addr, "label": r.label, "is_ap": r.is_ap, "ch": r.ch,
                         "listen_s": _r(r.listen_s), "fps": _r(r.frames_ps), "data_fps": _r(r.data_fps),
                         "kbps": _r(r.data_bps / 1000) if r.data_bps is not None else None,
                         "ctl": _r(r.ctl_fps), "x": _r(r.x), "rssi": r.rssi_max, "phy": r.phy,
                         "base_ready": self.base_windows(r.addr) >= MIN_BASE_WINDOWS})

        table = self.pipe.table
        ble = []
        for e in table.ble_rows():
            age = (now_ns - e.last_ns) / NS
            if age > 60:
                continue
            ble.append({"addr": e.addr, "label": e.label or "(no name)", "rssi": e.rssi_last,
                        "rssi_max": e.rssi_max, "rate": _r(table.rate(e, now_ns)), "random": e.randomized,
                        "age_s": _r(age), "count": e.count})
        ble.sort(key=lambda d: -(d["rate"] or 0))
        aps, clients = table.wifi_rows(now_ns)
        recent = lambda rows, five=None: sum(  # noqa: E731
            1 for r in rows if now_ns - r.last_ns < 60 * NS and (five is None or (r.ch > 14) == five))
        wst = self.pipe.boards.get("wifi")
        last_win = self.ch_samples[-1][1] if self.ch_samples else {}

        events = []
        for e in reversed(self.events.events):
            events.append({"id": e.id, "kind": e.kind, "severity": e.severity, "title": e.title,
                           "detail": e.detail, "start": wall_ms(e.start_ns),
                           "end": wall_ms(e.end_ns), "active": e.end_ns is None,
                           "dur_s": _r(((e.end_ns or now_ns) - e.start_ns) / NS), "peak": _r(e.peak)})
            if len(events) >= 150:
                break

        return {
            "now": wall_ms(now_ns), "uptime_s": _r((now_ns - self.first_ns) / NS if self.first_ns else 0),
            "lines": self.lines, "boards": boards, "spans": spans, "spectrum": spec,
            "wifi": wifi, "ble": ble[:40],
            "counts": {"aps": recent(aps), "clients": recent(clients), "ble": len(ble),
                       "aps5": recent(aps, True), "clients5": recent(clients, True)},
            "wifi_channels": self.wifi_channels(now_ns),
            "wifi_board": None if wst is None else {
                "channel": wst.channel,
                "visited": sorted(ch for ch, c in last_win.items() if c["listen_s"] > 0.05),
                "span_s": CH_SPAN_S},
            "events": events,
            "baseline_ready": act.base_duty is not None or any(t.hist_fps for t in act.txs.values()),
        }
