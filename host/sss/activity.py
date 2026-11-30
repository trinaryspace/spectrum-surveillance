"""Activity: how busy each Wi-Fi transmitter and each part of the spectrum is right now, against
its own recent baseline. This is what tells a download, a Bluetooth audio stream or a phone's
uplink from idle.

    act = Activity(window_s=15)
    act.feed(rx_id, record, host_ns)      # every parsed record (Pipeline does this)
    act.wifi_rows(now_ns)                 # busiest Wi-Fi transmitters
    act.spectrum(now_ns)                  # ISM / n41 duty and power

Wi-Fi rates are per second of *listening* on the transmitter's channel: the receiver hops over
36 channels, so a transmitter is only heard a few percent of the time. Listening time per tuned
channel comes from K records (and the W records' tuned channel when no K was seen), credited
continuously while the board is parked.

Baselines: every `window_s` the current window's values are snapshotted; the baseline is the
median of the snapshots over the last `baseline_s` (default 10 min), so a short burst does not
move it but a lasting change does.

Times are host monotonic nanoseconds.
"""
from __future__ import annotations

import warnings
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .proto import ZERO_MAC, Channel, IsmBins, Ssid, Tick, WifiTx, is_bogus_transmitter, is_hidden_ssid

NS = 1_000_000_000

# Spectrum grid: 1 MHz bins over what the cell/ISM boards can tune.
F_LO_MHZ, F_HI_MHZ = 1700, 2800
ISM = (2400, 2484)
ISM_BT = (2402, 2481)       # Classic Bluetooth / BLE channel centres 2402..2480
N41 = (2496, 2690)
BLOCK_MHZ = 5

# Floors for "x baseline" ratios, so an idle baseline of 0 gives a finite ratio.
FPS_FLOOR = 1.0             # data frames / s
BPS_FLOOR = 1000.0          # bytes / s
DUTY_FLOOR = 0.005

MAX_CREDIT_GAP_NS = 2 * NS  # no listening credited across a silence longer than this
BROADCAST = "ff:ff:ff:ff:ff:ff"  # the BSSID of probe requests: not a network

# A second in which a Wi-Fi channel is this busy, and this many times its own baseline, is left out
# of the Bluetooth-gap measure: a strong nearby Wi-Fi transmitter (a phone uploading next to the
# antenna) raises the busy level across the whole ISM band at once, which is exactly what Classic
# Bluetooth hopping looks like. Seen on the bench: 56-86% busy outside the channel during uploads.
SURGE_DUTY = 0.5
SURGE_X = 3.0
SURGE_BASE_FLOOR = 0.05


def wifi_ch_centre_mhz(ch: int) -> int:
    return 2407 + 5 * ch


def ratio(now: float | None, base: float | None, floor: float) -> float | None:
    if now is None or base is None:
        return None
    return max(now, 0.0) / max(base, floor)


def _median(values) -> float | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return float(np.median(vals))


# ---------------------------------------------------------------- Wi-Fi


@dataclass
class _Tx:
    """Long-lived state of one transmitter (addr2)."""
    addr: str
    kinds: set = field(default_factory=set)
    bssid: str = ZERO_MAC
    ch: int | None = None          # primary tuned channel, last window it was heard
    last_ns: int = 0
    rssi_max: int = -127
    hist_fps: deque = field(default_factory=deque)
    hist_bps: deque = field(default_factory=deque)
    hist_cps: deque = field(default_factory=deque)


@dataclass
class WifiActivity:
    addr: str
    label: str
    is_ap: bool
    bssid: str
    ch: int
    listen_s: float                # seconds listened on `ch` in the window
    frames_ps: float               # all frames / s of listening
    data_fps: float                # data frames carrying payload / s of listening
    data_bps: float | None         # their bytes / s (None: old firmware, unknown)
    phy: str
    rssi_max: int
    base_fps: float | None
    base_bps: float | None
    ctl_fps: float | None = None   # control frames / s of listening (None: firmware without them)
    base_cps: float | None = None

    @property
    def x_fps(self) -> float | None:
        return ratio(self.data_fps, self.base_fps, FPS_FLOOR)

    @property
    def x_bps(self) -> float | None:
        return ratio(self.data_bps, self.base_bps, BPS_FLOOR)

    @property
    def x_cps(self) -> float | None:
        return None if self.ctl_fps is None else ratio(self.ctl_fps, self.base_cps, FPS_FLOOR)

    @property
    def x(self) -> float | None:
        """Ratio to baseline: by bytes when known, else by data frames; control frames count too, because
        traffic too fast for the receiver to decode still shows up as Block Acks and RTS."""
        xs = [v for v in ((self.x_bps if self.data_bps is not None else self.x_fps), self.x_cps)
              if v is not None]
        return max(xs) if xs else None

    @property
    def score(self) -> float:
        data = self.data_bps if self.data_bps is not None else self.data_fps * 500.0
        return max(data, (self.ctl_fps or 0.0) * 1000.0)


class _WifiBucket:
    __slots__ = ("listen", "tx", "phy", "ctl")

    def __init__(self):
        self.listen: dict[int, int] = {}                     # tuned ch -> ns listened
        self.tx: dict[str, dict[int, list]] = {}             # addr -> ch -> [n, nd, dbytes, dknown]
        self.phy: dict[str, set] = {}
        self.ctl: dict[str, dict[int, int]] = {}             # addr -> ch -> control frames


# ---------------------------------------------------------------- spectrum


class _SpecBucket:
    __slots__ = ("duty", "db", "cnt", "peak")

    def __init__(self, n: int):
        self.duty = np.zeros(n)
        self.db = np.zeros(n)
        self.cnt = np.zeros(n)
        self.peak = np.full(n, -np.inf)


@dataclass
class BlockActivity:
    lo: int
    hi: int
    duty: float | None
    duty_base: float | None
    db: float | None
    db_base: float | None


@dataclass
class SpectrumActivity:
    ism_duty: float | None
    ism_duty_base: float | None
    ch_busy: dict                   # Wi-Fi channel 1..11 -> mean duty over centre +-10 MHz (or None)
    ch_busy_base: dict
    bt_gap: float | None            # mean duty in the quiet ISM bins (where Classic BT hopping shows)
    bt_gap_base: float | None
    bt_gap_bins: int
    bt_gap_masked_s: int            # seconds of the window left out: a Wi-Fi channel surged (see SURGE_*)
    bt_gap_masked_ch: int | None    # the channel that surged most
    n41_duty: float | None
    n41_duty_base: float | None
    n41_db: float | None
    n41_db_base: float | None
    n41_peak: float | None          # max peak dBFS in the window
    blocks: list                    # BlockActivity for ISM then n41, 5 MHz each

    @property
    def x_bt_gap(self) -> float | None:
        return ratio(self.bt_gap, self.bt_gap_base, DUTY_FLOOR)

    @property
    def x_n41(self) -> float | None:
        return ratio(self.n41_duty, self.n41_duty_base, DUTY_FLOOR)


def _nanmean(a: np.ndarray) -> float | None:
    a = a[~np.isnan(a)]
    return float(a.mean()) if a.size else None


# ---------------------------------------------------------------- the tracker


class Activity:
    def __init__(self, window_s: float = 15.0, baseline_s: float = 600.0, bucket_s: float = 1.0,
                 forget_s: float = 600.0):
        self.window_ns = int(window_s * NS)
        self.bucket_ns = int(bucket_s * NS)
        self.hist_len = max(1, int(round(baseline_s / window_s)))
        self.forget_ns = int(forget_s * NS)
        # Wi-Fi
        self.wifi_boards: set[str] = set()
        self.cur_ch: int | None = None
        self.credit_ns: int | None = None
        self.wb: dict[int, _WifiBucket] = {}
        self.txs: dict[str, _Tx] = {}
        self.ssids: dict[str, str] = {}
        # Spectrum
        self.nbins = F_HI_MHZ - F_LO_MHZ
        self.sb: dict[int, _SpecBucket] = {}
        self.spec_seen = False
        self.ctl_seen = False             # any W with control-frame counts (newer firmware)
        self._last_ctl: dict[str, dict[int, int]] = {}
        self.hist_duty: deque = deque(maxlen=self.hist_len)    # per-MHz window duty arrays
        self.hist_db: deque = deque(maxlen=self.hist_len)
        self.hist_bt: deque = deque(maxlen=self.hist_len)      # BT-gap duty values
        self.hist_n41: deque = deque(maxlen=self.hist_len)
        self.hist_n41_db: deque = deque(maxlen=self.hist_len)
        self.base_duty: np.ndarray | None = None
        self.base_db: np.ndarray | None = None
        self.next_snap_ns: int | None = None
        self.now_ns = 0

    # ------------------------------------------------------------ feeding

    def feed(self, rx_id: str, rec, host_ns: int) -> None:
        if self.next_snap_ns is None:
            self.next_snap_ns = host_ns + self.window_ns
        while host_ns >= self.next_snap_ns:
            self._snapshot(self.next_snap_ns)
            self.next_snap_ns += self.window_ns
        self.now_ns = max(self.now_ns, host_ns)
        if isinstance(rec, WifiTx):
            self.wifi_boards.add(rx_id)
            self._credit(host_ns)
            if self.cur_ch is None:
                self.cur_ch = rec.ch
            self._wifi(rec, host_ns)
        elif isinstance(rec, Channel):
            self.wifi_boards.add(rx_id)
            self._credit(host_ns)
            self.cur_ch = rec.ch
        elif isinstance(rec, Tick):
            if rx_id in self.wifi_boards:
                self._credit(host_ns)
        elif isinstance(rec, Ssid):
            old = self.ssids.get(rec.bssid)
            if not (is_hidden_ssid(rec.ssid) and old and not is_hidden_ssid(old)):
                self.ssids[rec.bssid] = rec.ssid       # a hidden SSID never replaces a known name
        elif isinstance(rec, IsmBins):
            self._spec(rec, host_ns)

    def _bucket_key(self, t_ns: int) -> int:
        return t_ns // self.bucket_ns

    def _wbucket(self, key: int) -> _WifiBucket:
        b = self.wb.get(key)
        if b is None:
            b = self.wb[key] = _WifiBucket()
            self._prune(key)
        return b

    def _prune(self, key: int) -> None:
        keep = self.window_ns // self.bucket_ns + 2
        for d in (self.wb, self.sb):
            for k in [k for k in d if k < key - keep]:
                del d[k]

    def _credit(self, t_ns: int) -> None:
        """Credit listening time on the current channel up to t_ns, split over buckets."""
        if self.credit_ns is None or self.cur_ch is None:
            self.credit_ns = t_ns if self.credit_ns is None else max(self.credit_ns, t_ns)
            return
        if t_ns <= self.credit_ns:
            return
        if t_ns - self.credit_ns > MAX_CREDIT_GAP_NS:
            self.credit_ns = t_ns           # the board was silent: don't count it as listening
            return
        t = self.credit_ns
        while t < t_ns:
            key = self._bucket_key(t)
            seg_end = min(t_ns, (key + 1) * self.bucket_ns)
            lst = self._wbucket(key).listen
            lst[self.cur_ch] = lst.get(self.cur_ch, 0) + (seg_end - t)
            t = seg_end
        self.credit_ns = t_ns

    def _wifi(self, w: WifiTx, t_ns: int) -> None:
        if is_bogus_transmitter(w.addr2):
            return
        tx = self.txs.get(w.addr2)
        if tx is None:
            tx = self.txs[w.addr2] = _Tx(w.addr2, hist_fps=deque(maxlen=self.hist_len),
                                         hist_bps=deque(maxlen=self.hist_len),
                                         hist_cps=deque(maxlen=self.hist_len))
        tx.kinds.update(w.kinds)
        if w.bssid != ZERO_MAC:
            tx.bssid = w.bssid
        tx.last_ns = max(tx.last_ns, t_ns)
        b = self._wbucket(self._bucket_key(t_ns))
        per_ch = b.tx.setdefault(w.addr2, {})
        acc = per_ch.get(w.ch)
        if acc is None:
            acc = per_ch[w.ch] = [0, 0, 0, 0, -127]
        if w.nd is None:
            nd = w.n if "D" in w.kinds else 0
        else:
            nd = w.nd
        acc[0] += w.n
        acc[1] += nd
        if w.dbytes is not None:
            acc[2] += w.dbytes
            acc[3] += 1
        acc[4] = max(acc[4], w.rssi_max)
        if w.phy:
            b.phy.setdefault(w.addr2, set()).update(w.phy)
        if w.nc is not None:
            c = b.ctl.setdefault(w.addr2, {})
            c[w.ch] = c.get(w.ch, 0) + w.nc
            self.ctl_seen = True

    def _spec(self, e: IsmBins, t_ns: int) -> None:
        n = min(e.n, len(e.p_mean))
        if n <= 0:
            return
        mean = np.frombuffer(e.p_mean[:n], dtype=np.uint8).astype(float)
        peak = np.frombuffer(e.p_peak[:n].ljust(n, b"\0"), dtype=np.uint8).astype(float)
        duty = np.frombuffer(e.duty[:n].ljust(n, b"\0"), dtype=np.uint8).astype(float) / 255.0
        f = (e.f0_khz + np.arange(n) * e.bin_khz) // 1000 - F_LO_MHZ
        ok = (mean > 0) & (f >= 0) & (f < self.nbins)
        if not ok.any():
            return
        self.spec_seen = True
        f, mean, peak, duty = f[ok], mean[ok], peak[ok], duty[ok]
        db = mean / 2 - 128
        pk = np.where(peak > 0, peak / 2 - 128, db)
        key = self._bucket_key(t_ns)
        b = self.sb.get(key)
        if b is None:
            b = self.sb[key] = _SpecBucket(self.nbins)
            self._prune(key)
        # Bins within one record are distinct, so fancy-index += is exact.
        b.duty[f] += duty
        b.db[f] += db
        b.cnt[f] += 1
        b.peak[f] = np.maximum(b.peak[f], pk)

    # ------------------------------------------------------------ windows

    def _in_window(self, d: dict, now_ns: int):
        lo = self._bucket_key(now_ns - self.window_ns)
        hi = self._bucket_key(now_ns)
        return [v for k, v in d.items() if lo < k <= hi]

    def _wifi_window(self, now_ns: int) -> dict[str, tuple]:
        """addr -> (primary ch, listen_s, n, nd, dbytes or None, phy, rssi_max)."""
        buckets = self._in_window(self.wb, now_ns)
        listen: dict[int, int] = {}
        per: dict[str, dict[int, list]] = {}
        phy: dict[str, set] = {}
        for b in buckets:
            for ch, ns in b.listen.items():
                listen[ch] = listen.get(ch, 0) + ns
            for addr, chs in b.tx.items():
                pa = per.setdefault(addr, {})
                for ch, acc in chs.items():
                    t = pa.setdefault(ch, [0, 0, 0, 0, -127])
                    t[0] += acc[0]; t[1] += acc[1]; t[2] += acc[2]; t[3] += acc[3]
                    t[4] = max(t[4], acc[4])
            for addr, s in b.phy.items():
                phy.setdefault(addr, set()).update(s)
        self._last_ctl = {}
        for b in buckets:
            for addr, chs in b.ctl.items():
                pc = self._last_ctl.setdefault(addr, {})
                for ch, v in chs.items():
                    pc[ch] = pc.get(ch, 0) + v
        # Transmitters known but not heard in this window: rate 0 on their usual channel.
        out = {}
        for addr, tx in self.txs.items():
            chs = per.get(addr)
            if chs:
                ch = max(chs, key=lambda c: (chs[c][0], chs[c][4]))
                n, nd, db, dknown, rmax = chs[ch]
                dbytes = db if dknown else None
            elif tx.ch is not None and now_ns - tx.last_ns < self.forget_ns:
                ch, n, nd, dbytes, rmax = tx.ch, 0, 0, (0 if tx.hist_bps else None), -127
            else:
                continue
            ls = listen.get(ch, 0) / NS
            p = "".join(c for c in "bgnax" if c in phy.get(addr, ()))
            out[addr] = (ch, ls, n, nd, dbytes, p, rmax)
        return out

    def _spec_window(self, now_ns: int):
        """(duty, db, peak) per MHz over the window; NaN / -inf where no data."""
        buckets = self._in_window(self.sb, now_ns)
        if not buckets:
            return None
        duty = sum(b.duty for b in buckets)
        db = sum(b.db for b in buckets)
        cnt = sum(b.cnt for b in buckets)
        peak = np.maximum.reduce([b.peak for b in buckets])
        with np.errstate(invalid="ignore", divide="ignore"):
            duty = np.where(cnt > 0, duty / cnt, np.nan)
            db = np.where(cnt > 0, db / cnt, np.nan)
        return duty, db, peak

    @staticmethod
    def _idx(lo: int, hi: int) -> slice:
        return slice(lo - F_LO_MHZ, hi - F_LO_MHZ)

    def _bt_gap(self, duty: np.ndarray, db_ref: np.ndarray) -> tuple[float | None, int]:
        sl = self._idx(*ISM_BT)
        ref = db_ref[sl]
        d = duty[sl]
        good = ~np.isnan(ref) & ~np.isnan(d)
        if good.sum() < 5:
            return None, 0
        p20 = np.percentile(ref[good], 20)
        quiet = good & (ref <= p20 + 3.0)
        if not quiet.any():
            return None, 0
        return float(d[quiet].mean()), int(quiet.sum())

    def _surge_ch(self, duty: np.ndarray) -> int | None:
        """The Wi-Fi channel (1..13) surging in this per-MHz duty, or None."""
        best, best_d = None, 0.0
        for ch in range(1, 14):
            sl = self._idx(wifi_ch_centre_mhz(ch) - 10, wifi_ch_centre_mhz(ch) + 10)
            d = _nanmean(duty[sl])
            if d is None or d < SURGE_DUTY:
                continue
            base = _nanmean(self.base_duty[sl]) if self.base_duty is not None else None
            if d >= SURGE_X * max(base or 0.0, SURGE_BASE_FLOOR) and d > best_d:
                best, best_d = ch, d
        return best

    def _bt_gap_window(self, now_ns: int, db_ref: np.ndarray) -> tuple[float | None, int, int, int | None]:
        """Bluetooth gap over the window's buckets, leaving out the seconds a Wi-Fi channel surged.
        (gap, quiet bins, seconds left out, surging channel)."""
        duty = np.zeros(self.nbins)
        cnt = np.zeros(self.nbins)
        lo, hi = self._bucket_key(now_ns - self.window_ns), self._bucket_key(now_ns)
        surge = {}                              # bucket key -> surging channel (one extra each side)
        for k in range(lo, hi + 2):
            b = self.sb.get(k)
            if b is not None:
                with np.errstate(invalid="ignore", divide="ignore"):
                    ch = self._surge_ch(np.where(b.cnt > 0, b.duty / b.cnt, np.nan))
                if ch is not None:
                    surge[k] = ch
        masked, chs = 0, {}
        for k in range(lo + 1, hi + 1):         # as _in_window: lo < k <= hi
            b = self.sb.get(k)
            if b is None:
                continue
            ch = surge.get(k) or surge.get(k - 1) or surge.get(k + 1)
            if ch is not None:              # the edges of a surge only partly fill their second
                masked += 1
                chs[ch] = chs.get(ch, 0) + 1
                continue
            duty += b.duty
            cnt += b.cnt
        with np.errstate(invalid="ignore", divide="ignore"):
            duty = np.where(cnt > 0, duty / cnt, np.nan)
        bt, n = self._bt_gap(duty, db_ref)
        return bt, n, masked, (max(chs, key=chs.get) if chs else None)

    # ------------------------------------------------------------ public views for the dashboard

    def spec_window(self, now_ns: int | None = None):
        """(duty, db, peak) per MHz from F_LO_MHZ over the window, NaN where not measured; or None."""
        return self._spec_window(self.now_ns if now_ns is None else now_ns)

    def last_second(self, now_ns: int | None = None) -> np.ndarray | None:
        """Per-MHz duty of the newest complete bucket (NaN where not measured), or None."""
        now_ns = self.now_ns if now_ns is None else now_ns
        b = self.sb.get(self._bucket_key(now_ns) - 1)
        if b is None:
            return None
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(b.cnt > 0, b.duty / b.cnt, np.nan)

    def channel_window(self, now_ns: int | None = None) -> dict[int, dict]:
        """Per tuned Wi-Fi channel over the window: seconds listened, frames (n), data frames (nd),
        control frames (nc), and per transmitter [n, nd, nc, rssi_max]. 2.4 GHz channels overlap,
        so a transmitter is also heard while the board is tuned to its neighbours."""
        now_ns = self.now_ns if now_ns is None else now_ns
        if self.wifi_boards:
            self._credit(now_ns)
        out: dict[int, dict] = {}

        def get(ch):
            c = out.get(ch)
            if c is None:
                c = out[ch] = {"listen_s": 0.0, "n": 0, "nd": 0, "nc": 0, "tx": {}}
            return c
        for b in self._in_window(self.wb, now_ns):
            for ch, ns in b.listen.items():
                get(ch)["listen_s"] += ns / NS
            for addr, chs in b.tx.items():
                for ch, acc in chs.items():
                    c = get(ch)
                    c["n"] += acc[0]
                    c["nd"] += acc[1]
                    t = c["tx"].setdefault(addr, [0, 0, 0, -127])
                    t[0] += acc[0]
                    t[1] += acc[1]
                    t[3] = max(t[3], acc[4])
            for addr, chs in b.ctl.items():
                for ch, v in chs.items():
                    c = get(ch)
                    c["nc"] += v
                    c["tx"].setdefault(addr, [0, 0, 0, -127])[2] += v
        return out

    def surge_channel(self, duty: np.ndarray) -> int | None:
        """The Wi-Fi channel surging in a per-MHz duty array (see SURGE_*), or None."""
        return self._surge_ch(duty)

    def band(self, duty: np.ndarray, lo: int, hi: int) -> tuple[float | None, float | None]:
        """(mean duty of `duty` over [lo, hi) MHz, the same over the baseline)."""
        sl = self._idx(max(lo, F_LO_MHZ), min(hi, F_HI_MHZ))
        base = _nanmean(self.base_duty[sl]) if self.base_duty is not None else None
        return _nanmean(duty[sl]), base

    # ------------------------------------------------------------ snapshots (baselines)

    def _snapshot(self, t_ns: int) -> None:
        if self.wifi_boards:
            self._credit(t_ns)
        for addr, (ch, ls, n, nd, dbytes, _p, _r) in self._wifi_window(t_ns).items():
            tx = self.txs[addr]
            if n:
                tx.ch = ch
            if ls < 0.1:
                continue                       # not listened to: no information this window
            tx.hist_fps.append(nd / ls)
            if dbytes is not None:
                tx.hist_bps.append(dbytes / ls)
            if self.ctl_seen:
                tx.hist_cps.append(self._last_ctl.get(addr, {}).get(ch, 0) / ls)
        for addr in [a for a, tx in self.txs.items() if t_ns - tx.last_ns > self.forget_ns]:
            del self.txs[addr]
        w = self._spec_window(t_ns)
        if w is not None:
            duty, db, _ = w
            self.hist_duty.append(duty)
            self.hist_db.append(db)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                self.base_duty = np.nanmedian(np.stack(self.hist_duty), axis=0)
                self.base_db = np.nanmedian(np.stack(self.hist_db), axis=0)
            bt, _, _, _ = self._bt_gap_window(t_ns, self.base_db)
            self.hist_bt.append(bt)
            self.hist_n41.append(_nanmean(duty[self._idx(*N41)]))
            self.hist_n41_db.append(_nanmean(db[self._idx(*N41)]))

    # ------------------------------------------------------------ reports

    def label(self, addr: str) -> tuple[str, bool]:
        """(label, is_ap): an AP's SSID, else "client of <SSID or BSSID>", else the address."""
        tx = self.txs.get(addr)
        if tx is None:
            return addr, False
        is_ap = bool(tx.kinds & {"B", "R"})
        if is_ap:
            s = self.ssids.get(addr)
            if s is None:
                return addr, True
            return ("(hidden)" if is_hidden_ssid(s) else s), True
        if tx.bssid not in (ZERO_MAC, addr, BROADCAST):
            s = self.ssids.get(tx.bssid)
            name = s if s and not is_hidden_ssid(s) else tx.bssid
            return f"client of {name}", False
        if "Q" in tx.kinds:
            return "probing device", False
        return addr, False

    def wifi_rows(self, now_ns: int | None = None, min_listen_s: float = 0.1) -> list[WifiActivity]:
        """Transmitters heard in the window, busiest first (by data bytes/s, else data frames/s)."""
        now_ns = self.now_ns if now_ns is None else now_ns
        if self.wifi_boards:
            self._credit(now_ns)
        rows = []
        for addr, (ch, ls, n, nd, dbytes, p, rmax) in self._wifi_window(now_ns).items():
            if n == 0 or ls < min_listen_s:
                continue
            tx = self.txs[addr]
            label, is_ap = self.label(addr)
            rows.append(WifiActivity(
                addr=addr, label=label, is_ap=is_ap, bssid=tx.bssid, ch=ch, listen_s=ls,
                frames_ps=n / ls, data_fps=nd / ls, data_bps=None if dbytes is None else dbytes / ls,
                phy=p, rssi_max=rmax, base_fps=_median(tx.hist_fps), base_bps=_median(tx.hist_bps),
                ctl_fps=(self._last_ctl.get(addr, {}).get(ch, 0) / ls) if self.ctl_seen else None,
                base_cps=_median(tx.hist_cps)))
        rows.sort(key=lambda r: (-r.score, -r.frames_ps, r.addr))
        return rows

    def spectrum(self, now_ns: int | None = None) -> SpectrumActivity | None:
        now_ns = self.now_ns if now_ns is None else now_ns
        w = self._spec_window(now_ns)
        if w is None:
            return None
        duty, db, peak = w
        bd = self.base_duty if self.base_duty is not None else np.full(self.nbins, np.nan)
        bdb = self.base_db if self.base_db is not None else np.full(self.nbins, np.nan)
        ref = np.where(np.isnan(bdb), db, bdb)

        def m(a, lo, hi):
            return _nanmean(a[self._idx(lo, hi)])

        ch_busy, ch_base = {}, {}
        for ch in range(1, 12):
            c = wifi_ch_centre_mhz(ch)
            ch_busy[ch] = m(duty, c - 10, c + 10)
            ch_base[ch] = m(bd, c - 10, c + 10)
        bt, nbt, nmask, mch = self._bt_gap_window(now_ns, ref)
        blocks = []
        for lo0, hi0 in (ISM, N41):
            for lo in range(lo0, hi0, BLOCK_MHZ):
                hi = min(lo + BLOCK_MHZ, hi0)
                blocks.append(BlockActivity(lo, hi, m(duty, lo, hi), m(bd, lo, hi), m(db, lo, hi),
                                            m(bdb, lo, hi)))
        pk = peak[self._idx(*N41)]
        pk = pk[np.isfinite(pk)]
        return SpectrumActivity(
            ism_duty=m(duty, *ISM), ism_duty_base=m(bd, *ISM), ch_busy=ch_busy, ch_busy_base=ch_base,
            bt_gap=bt, bt_gap_base=_median(self.hist_bt), bt_gap_bins=nbt,
            bt_gap_masked_s=nmask, bt_gap_masked_ch=mch,
            n41_duty=m(duty, *N41), n41_duty_base=_median(self.hist_n41),
            n41_db=m(db, *N41), n41_db_base=_median(self.hist_n41_db),
            n41_peak=float(pk.max()) if pk.size else None, blocks=blocks)
