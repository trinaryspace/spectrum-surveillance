"""Browser view of a recording (`sss report`) and the binned data model it shares with `sss serve`.

`Binner` turns the line stream into fixed time bins: per-MHz busy fraction and power from E records,
per-transmitter Wi-Fi frames per second of listening, BLE adverts, and per-board line rates. The page
(sss/web/page.html) draws it: spectrum waterfalls (time across, frequency up), one lane per device on
the same time axis, the key marks, inventory tables and board health.

In a report the bins start at `--bin` seconds and double whenever there would be more than
`max_rows` of them, so a 2-hour recording stays a few MB. In live mode (`window_s`) the bin size is
fixed and old bins fall off the front.
"""
from __future__ import annotations

import base64
import json
import time
from collections import Counter
from pathlib import Path

import numpy as np

from .emitters import ble_label
from .proto import (ZERO_MAC, BleAdv, Channel, Counters, Hello, IsmBins, Ssid, WifiTx,
                    is_bogus_transmitter, is_hidden_ssid, parse)
from .record import META, read_recording

NS = 1_000_000_000
F_LO_MHZ, F_HI_MHZ = 1600, 2800          # spectrum grid (1 MHz bins); the S3 tunes inside this
SPAN_MERGE_MHZ = 45                       # scanned stretches closer than this share one waterfall
MAX_CREDIT_GAP_NS = 2 * NS                # no listening credited across a longer silence
WEB_DIR = Path(__file__).resolve().parent / "web"

# Bands named on the waterfalls (US).
BANDS = [
    ("AWS uplink", 1710, 1780),
    ("PCS uplink (phones)", 1850, 1910),
    ("PCS downlink", 1930, 1995),
    ("AWS downlink", 2110, 2200),
    ("WCS", 2305, 2360),
    ("2.4 GHz ISM", 2400, 2484),
    ("n41 / B41 (TDD)", 2496, 2690),
]

# Counters worth showing as "change over the recording" in the health table.
HEALTH_KEYS = ("odrop", "nohost", "qdrop", "aggfull", "badaddr", "rx", "ctrl", "adv", "restart",
               "steps", "tune_err", "cap_err")


class _Row:
    """One time bin."""
    __slots__ = ("duty", "db", "cnt", "listen", "wtx", "ble", "lines")

    def __init__(self):
        self.duty = self.db = self.cnt = None      # float32 arrays over the MHz grid, made on first E
        self.listen: dict[int, float] = {}         # tuned Wi-Fi channel -> seconds listened
        self.wtx: dict[str, dict[int, list]] = {}  # addr -> ch -> [n, nd, dbytes, nc, rssi_max]
        self.ble: dict[str, list] = {}             # addr -> [adverts, rssi_sum]
        self.lines: Counter = Counter()            # rx_id -> lines

    def merge(self, o: "_Row") -> None:
        if o.duty is not None:
            if self.duty is None:
                self.duty, self.db, self.cnt = o.duty, o.db, o.cnt
            else:
                self.duty += o.duty
                self.db += o.db
                self.cnt += o.cnt
        for ch, s in o.listen.items():
            self.listen[ch] = self.listen.get(ch, 0.0) + s
        for addr, chs in o.wtx.items():
            mine = self.wtx.setdefault(addr, {})
            for ch, acc in chs.items():
                m = mine.get(ch)
                if m is None:
                    mine[ch] = list(acc)
                else:
                    m[0] += acc[0]; m[1] += acc[1]; m[2] += acc[2]; m[3] += acc[3]
                    m[4] = max(m[4], acc[4])
        for addr, acc in o.ble.items():
            m = self.ble.get(addr)
            if m is None:
                self.ble[addr] = list(acc)
            else:
                m[0] += acc[0]; m[1] += acc[1]
        self.lines.update(o.lines)


class _Tx:
    __slots__ = ("kinds", "bssid", "rssi_max", "ch_frames", "ch_rssi", "frames", "nd", "dbytes",
                 "nc", "first", "last", "has_bytes", "has_ctl")

    def __init__(self, t: int):
        self.kinds: set = set()
        self.bssid = ZERO_MAC
        self.rssi_max = -127
        self.ch_frames: Counter = Counter()
        self.ch_rssi: dict[int, int] = {}
        self.frames = self.nd = self.dbytes = self.nc = 0
        self.first = self.last = t
        self.has_bytes = self.has_ctl = False


class _Ble:
    __slots__ = ("n", "rssi_max", "rssi_sum", "company", "svc16", "name", "addr_type", "first", "last")

    def __init__(self, b: BleAdv, t: int):
        self.n = 0
        self.rssi_max = -127
        self.rssi_sum = 0
        self.company, self.svc16, self.name, self.addr_type = b.company_id, b.svc16, _clean(b.name), b.addr_type
        self.first = self.last = t


class _Board:
    __slots__ = ("lines", "last_ns", "gaps", "first_ctr", "last_ctr", "rst", "reboots", "prev_lines",
                 "fw", "port", "board", "mac")

    def __init__(self):
        self.lines = 0
        self.last_ns: int | None = None
        self.gaps: list[tuple[int, int]] = []      # (start host_ns, length ns) of silences > 1 s
        self.first_ctr: dict = {}
        self.last_ctr: dict = {}
        self.rst: set = set()
        self.reboots = 0
        self.prev_lines: int | None = None
        self.fw = self.port = self.board = self.mac = ""


def _sig(v: float | None, digits: int = 3):
    """Round for JSON: a few significant digits, None stays None."""
    if v is None:
        return None
    if v == 0:
        return 0
    return float(f"{v:.{digits}g}")


def _clean(name: str | None) -> str | None:
    """Names from the air: drop NUL padding and other control characters."""
    if name is None:
        return None
    return "".join(c for c in name if c >= " " and c != chr(127)).strip() or None


def _wall(ns: int | None) -> str | None:
    if ns is None:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ns / NS))


class Binner:
    def __init__(self, bin_s: float = 1.0, max_rows: int = 800, window_s: float | None = None):
        self.bin_ns = max(1, int(bin_s * NS))
        self.max_rows = max(2, max_rows)
        self.window_rows = int(round(window_s / bin_s)) if window_s else None
        self.t0: int | None = None                 # host_ns at the start of row 0
        self.rows: list[_Row] = []
        self.first_ns: int | None = None
        self.last_ns: int | None = None
        self.wall_off: int | None = None           # wall_ns - host_ns (from the recorder's start line)
        self.name = ""
        self.marks: list[tuple[int, str, str]] = []  # (host_ns, key, wall HH:MM:SS)
        self.sent: list[str] = []
        self.boards: dict[str, _Board] = {}
        self.ssid: dict[str, str] = {}
        self.tx: dict[str, _Tx] = {}
        self.blev: dict[str, _Ble] = {}
        self.freq_seen = np.zeros(F_HI_MHZ - F_LO_MHZ, dtype=bool)
        self.cur_ch: int | None = None
        self.last_wifi_ns: int | None = None

    # ------------------------------------------------------------ input

    def _board(self, rx_id: str) -> _Board:
        b = self.boards.get(rx_id)
        if b is None:
            b = self.boards[rx_id] = _Board()
        return b

    def _meta(self, host_ns: int, text: str) -> None:
        if text.startswith("start wall_ns="):
            kv = dict(p.split("=", 1) for p in text.split() if "=" in p)
            try:
                self.wall_off = int(kv["wall_ns"]) - int(kv["mono_ns"])
            except (KeyError, ValueError):
                pass
        elif text.startswith("board "):
            kv = dict(p.split("=", 1) for p in text.split()[1:] if "=" in p)
            rx = kv.get("rx_id")
            if rx:
                b = self._board(rx)
                b.fw, b.port, b.mac = kv.get("fw", b.fw), kv.get("port", b.port), kv.get("mac", b.mac)
        elif text.startswith("sent "):
            self.sent.append(text[5:])
        elif text.startswith("mark "):
            parts = text.split()
            key = parts[1] if len(parts) > 1 else "?"
            self.marks.append((host_ns, key, parts[2] if len(parts) > 2 else ""))

    def _row(self, host_ns: int) -> _Row:
        if self.t0 is None:
            self.t0 = host_ns
        i = (host_ns - self.t0) // self.bin_ns
        if i < 0:
            return self.rows[0] if self.rows else self._append()
        while i >= len(self.rows):
            self._append()
        if self.window_rows:
            drop = len(self.rows) - self.window_rows
            if drop > 0:
                del self.rows[:drop]
                self.t0 += drop * self.bin_ns
                i -= drop
        elif len(self.rows) > self.max_rows:
            merged = []
            for k in range(0, len(self.rows), 2):
                r = self.rows[k]
                if k + 1 < len(self.rows):
                    r.merge(self.rows[k + 1])
                merged.append(r)
            self.rows = merged
            self.bin_ns *= 2
            i = (host_ns - self.t0) // self.bin_ns
        return self.rows[max(0, i)]

    def _append(self) -> _Row:
        r = _Row()
        self.rows.append(r)
        return r

    def feed(self, host_ns: int, rx_id: str, line: str) -> None:
        if rx_id == META:
            self._meta(host_ns, line)
            return
        if self.first_ns is None:
            self.first_ns = host_ns
        self.last_ns = host_ns if self.last_ns is None else max(self.last_ns, host_ns)
        b = self._board(rx_id)
        if b.last_ns is not None and host_ns - b.last_ns > NS:
            b.gaps.append((b.last_ns, host_ns - b.last_ns))
        b.last_ns = host_ns if b.last_ns is None else max(b.last_ns, host_ns)
        b.lines += 1
        row = self._row(host_ns)
        row.lines[rx_id] += 1
        rec = parse(line)
        if rec is None:
            return
        if rx_id.startswith("wifi"):
            self._credit(host_ns, row)
        if isinstance(rec, IsmBins):
            self._spec(rec, row)
        elif isinstance(rec, WifiTx):
            self._wifi(rec, host_ns, row)
        elif isinstance(rec, BleAdv):
            self._ble(rec, host_ns, row)
        elif isinstance(rec, Channel):
            self.cur_ch = rec.ch
        elif isinstance(rec, Ssid):
            old = self.ssid.get(rec.bssid)
            if not (is_hidden_ssid(rec.ssid) and old and not is_hidden_ssid(old)):
                self.ssid[rec.bssid] = rec.ssid if is_hidden_ssid(rec.ssid) else (_clean(rec.ssid) or rec.ssid)
        elif isinstance(rec, Counters):
            self._counters(b, rec)
        elif isinstance(rec, Hello):
            b.fw, b.board, b.mac = rec.fw_version, rec.board, rec.mac

    def _credit(self, host_ns: int, row: _Row) -> None:
        last, self.last_wifi_ns = self.last_wifi_ns, host_ns
        if last is None or self.cur_ch is None:
            return
        dt = host_ns - last
        if 0 < dt <= MAX_CREDIT_GAP_NS:
            row.listen[self.cur_ch] = row.listen.get(self.cur_ch, 0.0) + dt / NS

    def _spec(self, e: IsmBins, row: _Row) -> None:
        n = min(e.n, len(e.p_mean))
        if n <= 0:
            return
        mean = np.frombuffer(e.p_mean[:n], dtype=np.uint8)
        duty = np.frombuffer(e.duty[:n].ljust(n, b"\0"), dtype=np.uint8)
        f = (e.f0_khz + np.arange(n) * e.bin_khz) // 1000 - F_LO_MHZ
        ok = (mean > 0) & (f >= 0) & (f < F_HI_MHZ - F_LO_MHZ)
        if not ok.any():
            return
        f = f[ok]
        if row.duty is None:
            size = F_HI_MHZ - F_LO_MHZ
            row.duty = np.zeros(size, np.float32)
            row.db = np.zeros(size, np.float32)
            row.cnt = np.zeros(size, np.float32)
        # Bins inside one record are distinct, so fancy-index += is exact.
        row.duty[f] += duty[ok] / 255.0
        row.db[f] += mean[ok] / 2.0 - 128.0
        row.cnt[f] += 1
        self.freq_seen[f] = True

    def _wifi(self, w: WifiTx, host_ns: int, row: _Row) -> None:
        if is_bogus_transmitter(w.addr2):
            return
        if self.cur_ch is None:
            self.cur_ch = w.ch
        tx = self.tx.get(w.addr2)
        if tx is None:
            tx = self.tx[w.addr2] = _Tx(host_ns)
        tx.kinds.update(w.kinds)
        if w.bssid != ZERO_MAC:
            tx.bssid = w.bssid
        tx.rssi_max = max(tx.rssi_max, w.rssi_max)
        tx.ch_frames[w.ch] += w.n
        tx.ch_rssi[w.ch] = max(tx.ch_rssi.get(w.ch, -127), w.rssi_max)
        nd = w.nd if w.nd is not None else (w.n if "D" in w.kinds else 0)
        tx.frames += w.n
        tx.nd += nd
        tx.dbytes += w.dbytes or 0
        tx.nc += w.nc or 0
        tx.has_bytes |= w.dbytes is not None
        tx.has_ctl |= w.nc is not None
        tx.last = host_ns
        acc = row.wtx.setdefault(w.addr2, {}).get(w.ch)
        if acc is None:
            acc = row.wtx[w.addr2][w.ch] = [0, 0, 0, 0, -127]
        acc[0] += w.n
        acc[1] += nd
        acc[2] += w.dbytes or 0
        acc[3] += w.nc or 0
        acc[4] = max(acc[4], w.rssi_max)

    def _ble(self, b: BleAdv, host_ns: int, row: _Row) -> None:
        e = self.blev.get(b.addr)
        if e is None:
            e = self.blev[b.addr] = _Ble(b, host_ns)
        e.n += 1
        e.rssi_max = max(e.rssi_max, b.rssi)
        e.rssi_sum += b.rssi
        e.last = host_ns
        if b.name and not e.name:
            e.name = _clean(b.name)
        if b.company_id is not None and e.company is None:
            e.company = b.company_id
        if b.svc16 is not None and e.svc16 is None:
            e.svc16 = b.svc16
        acc = row.ble.get(b.addr)
        if acc is None:
            row.ble[b.addr] = [1, b.rssi]
        else:
            acc[0] += 1
            acc[1] += b.rssi

    def _counters(self, b: _Board, rec: Counters) -> None:
        v = rec.values
        if not b.first_ctr:
            b.first_ctr = dict(v)
        lines = v.get("lines")
        if isinstance(lines, int):
            if b.prev_lines is not None and lines < b.prev_lines:
                b.reboots += 1
                b.first_ctr = dict(v)          # counters restart with the board
            b.prev_lines = lines
        b.last_ctr = dict(v)
        if "rst" in v:
            b.rst.add(v["rst"])

    def mark(self, host_ns: int, key: str, stamp: str) -> None:
        self.marks.append((host_ns, key, stamp))

    # ------------------------------------------------------------ output

    def _wall_ns(self, host_ns: int | None) -> int | None:
        if host_ns is None or self.wall_off is None:
            return None
        return host_ns + self.wall_off

    def _label(self, addr: str) -> tuple[str, str]:
        tx = self.tx[addr]
        if tx.kinds & {"B", "R"}:
            s = self.ssid.get(addr)
            if s is None:
                return addr, "AP"
            return ("(hidden)" if is_hidden_ssid(s) else s), "AP"
        if tx.bssid != addr and not is_bogus_transmitter(tx.bssid):      # not zero, not broadcast
            s = self.ssid.get(tx.bssid)
            name = s if s and not is_hidden_ssid(s) else tx.bssid
            return f"client of {name}", "client"
        return addr, "other"

    def _spans(self, rows: list) -> list[tuple[int, int]]:
        """Scanned stretches of the MHz grid in the bins we have; a stretch measured in only a few bins
        (e.g. the scan before a SCAN command took effect) is left out."""
        rows_with = np.zeros(F_HI_MHZ - F_LO_MHZ, dtype=np.int32)
        for r in rows:
            if r.cnt is not None:
                rows_with += r.cnt > 0
        need = max(3, len(rows) // 100) if not self.window_rows else 1
        idx = np.flatnonzero(rows_with >= need)
        if idx.size == 0:
            return []
        spans = []
        lo = prev = int(idx[0])
        for f in idx[1:]:
            f = int(f)
            if f - prev > SPAN_MERGE_MHZ:
                spans.append((lo, prev + 1))
                lo = f
            prev = f
        spans.append((lo, prev + 1))
        return [(a + F_LO_MHZ, b + F_LO_MHZ) for a, b in spans]

    def to_dict(self, max_wifi: int = 15, max_ble: int = 10, max_table: int = 300) -> dict:
        rows = self.rows
        if self.window_rows and len(rows) > 1:
            rows = rows[:-1]                       # live: the newest bin is still filling
        nrows = len(rows)
        bin_s = self.bin_ns / NS
        t0 = self.t0 if self.t0 is not None else 0

        spans = []
        for lo, hi in self._spans(rows):
            a, b = lo - F_LO_MHZ, hi - F_LO_MHZ
            duty = np.zeros((nrows, b - a), np.uint8)
            mean = np.zeros((nrows, b - a), np.uint8)
            for i, r in enumerate(rows):
                if r.cnt is None:
                    continue
                c = r.cnt[a:b]
                have = c > 0
                if not have.any():
                    continue
                d = np.where(have, r.duty[a:b] / np.maximum(c, 1), 0)
                m = np.where(have, r.db[a:b] / np.maximum(c, 1), 0)
                duty[i] = np.where(have, 1 + np.rint(np.clip(d, 0, 1) * 254), 0)
                mean[i] = np.where(have, np.clip(np.rint(2 * (m + 128)), 1, 255), 0)
            spans.append({
                "lo": lo, "hi": hi,
                "bands": [{"name": n, "lo": max(bl, lo), "hi": min(bh, hi)}
                          for n, bl, bh in BANDS if bl < hi and bh > lo],
                "duty": base64.b64encode(duty.tobytes()).decode("ascii"),
                "mean": base64.b64encode(mean.tobytes()).decode("ascii"),
            })

        # Wi-Fi lanes: each transmitter on its main tuned channel, rates per second of listening.
        lanes_w = []
        for addr, tx in self.tx.items():
            if not tx.ch_frames:
                continue
            ch = tx.ch_frames.most_common(1)[0][0]
            fps, kbps, cps, rssi = [], [], [], []
            for r in rows:
                ls = r.listen.get(ch, 0.0)
                acc = r.wtx.get(addr, {}).get(ch)
                if ls < 0.05:
                    fps.append(None); kbps.append(None); cps.append(None); rssi.append(None)
                    continue
                n, nd, db, nc, rmax = acc if acc else (0, 0, 0, 0, -127)
                fps.append(_sig(n / ls))
                kbps.append(_sig(db / ls / 1000) if tx.has_bytes else None)
                cps.append(_sig(nc / ls) if tx.has_ctl else None)
                rssi.append(rmax if acc else None)
            heard = [v for v in fps if v is not None]
            if not heard or tx.frames < 3:
                continue
            score = float(np.percentile(heard, 90))
            label, kind = self._label(addr)
            lanes_w.append({"addr": addr, "label": label, "kind": kind, "ch": ch, "score": _sig(score),
                            "fps": fps, "kbps": kbps, "cps": cps, "rssi": rssi})
        lanes_w.sort(key=lambda d: -(d["score"] or 0))
        lanes_w = lanes_w[:max_wifi]

        lanes_b = []
        for addr, e in sorted(self.blev.items(), key=lambda kv: -kv[1].n)[:max_ble]:
            aps, rssi = [], []
            for r in rows:
                acc = r.ble.get(addr)
                aps.append(_sig(acc[0] / bin_s) if acc else 0)
                rssi.append(round(acc[1] / acc[0]) if acc else None)
            lanes_b.append({"addr": addr, "label": ble_label(e.name, e.company, e.svc16) or addr,
                            "random": e.addr_type in (1, 3), "aps": aps, "rssi": rssi})

        lanes_board = [{"rx_id": rx, "lps": [_sig(r.lines.get(rx, 0) / bin_s) for r in rows]}
                       for rx in sorted(self.boards)]

        aps, clients = [], []
        for addr, tx in self.tx.items():
            label, kind = self._label(addr)
            ch = max(tx.ch_rssi, key=lambda c: (tx.ch_rssi[c], tx.ch_frames[c])) if tx.ch_rssi else None
            rec = {"addr": addr, "label": label, "ch": ch, "rssi": tx.rssi_max, "frames": tx.frames,
                   "data_kb": _sig(tx.dbytes / 1000) if tx.has_bytes else None,
                   "ctl": tx.nc if tx.has_ctl else None, "kinds": "".join(sorted(tx.kinds)),
                   "random": bool(int(addr[:2], 16) & 2),
                   "first": _wall(self._wall_ns(tx.first)), "last": _wall(self._wall_ns(tx.last))}
            if kind == "AP":
                s = self.ssid.get(addr)
                rec["ssid"] = "(name not heard)" if s is None else "(hidden)" if is_hidden_ssid(s) else s
                aps.append(rec)
            else:
                rec["assoc"] = label[len("client of "):] if kind == "client" else ""
                clients.append(rec)
        aps.sort(key=lambda d: -d["rssi"])
        clients.sort(key=lambda d: -d["frames"])
        ble = [{"addr": a, "label": ble_label(e.name, e.company, e.svc16) or "(no name)",
                "random": e.addr_type in (1, 3), "adverts": e.n, "rssi": e.rssi_max,
                "rssi_mean": round(e.rssi_sum / e.n) if e.n else None,
                "first": _wall(self._wall_ns(e.first)), "last": _wall(self._wall_ns(e.last))}
               for a, e in sorted(self.blev.items(), key=lambda kv: -kv[1].n)]
        makers = Counter(d["label"].split(" [")[0] if not d["label"].startswith("(") else "(no name)"
                         for d in ble)

        health = []
        for rx, b in sorted(self.boards.items()):
            deltas = {}
            for k in HEALTH_KEYS:
                v0, v1 = b.first_ctr.get(k), b.last_ctr.get(k)
                if isinstance(v0, int) and isinstance(v1, int):
                    deltas[k] = v1 - v0
            health.append({
                "rx_id": rx, "fw": b.fw, "board": b.board, "port": b.port, "lines": b.lines,
                "gaps": [[round((g0 - t0) / 1e6), round(gl / 1e6)] for g0, gl in b.gaps[:200]],
                "n_gaps": len(b.gaps), "longest_gap_s": _sig(max((g[1] for g in b.gaps), default=0) / NS),
                "rst": sorted(str(x) for x in b.rst), "reboots": b.reboots, "deltas": deltas,
            })

        start, end = self._wall_ns(self.first_ns), self._wall_ns(self.last_ns)
        return {
            "name": self.name,
            "start": _wall(start), "end": _wall(end),
            "duration_s": _sig((self.last_ns - self.first_ns) / NS, 4) if self.first_ns is not None else 0,
            "t0_wall_ms": (t0 + self.wall_off) / 1e6 if self.wall_off is not None and self.t0 is not None
            else None,
            "bin_ms": self.bin_ns / 1e6, "nrows": nrows,
            "marks": [{"t": (m[0] - t0) / 1e6, "key": m[1], "wall": m[2]} for m in self.marks],
            "sent": self.sent,
            "spans": spans,
            "wifi": lanes_w, "ble": lanes_b, "boards": lanes_board,
            "inventory": {"aps": aps[:max_table], "clients": clients[:max_table], "ble": ble[:max_table],
                          "n_aps": len(aps), "n_clients": len(clients), "n_ble": len(ble),
                          "ble_makers": makers.most_common(20)},
            "health": health,
        }


def page_html(data: dict | None, mode: str = "report", title: str = "Spectrum report") -> str:
    """The page with `data` embedded (report) or empty (live: it polls /data.json)."""
    tpl = (WEB_DIR / "page.html").read_text(encoding="utf-8")
    blob = json.dumps(data, separators=(",", ":"), allow_nan=False) if data is not None else "null"
    blob = blob.replace("</", "<\\/")      # never end the <script> early
    title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (tpl.replace("__SSS_TITLE__", title).replace("__SSS_MODE__", mode)
            .replace("__SSS_DATA__", blob))


def build_report(path: str, bin_s: float = 1.0, max_rows: int = 800) -> dict:
    b = Binner(bin_s=bin_s, max_rows=max_rows)
    b.name = Path(path).name
    for host_ns, rx_id, line in read_recording(path, include_meta=True):
        b.feed(host_ns, rx_id, line)
    return b.to_dict()


def default_output(path: str) -> Path:
    p = Path(path)
    name = p.name
    for suffix in (".sss.zst", ".zst"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return p.with_name(name + ".html")


def cmd_report(args) -> int:
    t = time.monotonic()
    data = build_report(args.file, bin_s=args.bin, max_rows=args.max_rows)
    out = Path(args.output) if args.output else default_output(args.file)
    out.write_text(page_html(data, "report", f"Spectrum report - {Path(args.file).name}"), encoding="utf-8")
    size = out.stat().st_size
    print(f"wrote {out} ({size / 1e6:.1f} MB, {data['nrows']} bins of {data['bin_ms'] / 1000:g} s, "
          f"{time.monotonic() - t:.0f} s)")
    return 0


def add_report_parser(sub) -> None:
    sp = sub.add_parser("report", help="write a self-contained HTML report of a recording")
    sp.add_argument("file")
    sp.add_argument("-o", "--output", help="output .html (default: next to the recording)")
    sp.add_argument("--bin", type=float, default=1.0,
                    help="starting time bin in seconds; doubled until the report has <= --max-rows bins")
    sp.add_argument("--max-rows", type=int, default=800, help="most time bins in the report (default 800)")
    sp.set_defaults(fn=cmd_report)
