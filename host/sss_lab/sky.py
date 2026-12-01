"""What the antenna hears in each direction.

BearingMap: the S3s' busy level (E records, duty per 1 MHz bin) per direction sector and 5 MHz block.
  The beam passes each sector once a revolution; every pass ("visit") gives one value per block. "Now" is
  the newest visit, "usual" the median of that sector's older visits, so a busy router at 90 deg doesn't
  raise the bar for a phone at 250 deg. With the antenna not turning, visits are 2 s slices of time.

Profiles: signal strength against bearing for every Wi-Fi transmitter and BLE device, from their own
  records. A full revolution gives the direction the device is loudest in: its bearing.

estimate(): the bearing of a set of (bearing, dB[, revolution]) samples: the loudest 10 deg bin, refined
  by the power-weighted mean of its neighbours, with how far it stands above the rest of the circle
  (contrast) and how much of the circle was seen (coverage). A signal that changes over time (a phone
  starting an upload) also makes one direction look loud, so with two or more revolutions each one is
  estimated on its own and the bearing is only trusted if most of them agree (within AGREE_DEG).
"""
from __future__ import annotations

import math
from collections import OrderedDict, deque
from dataclasses import dataclass

import numpy as np

from .bearing import NS

F_LO, F_HI = 1700, 2800
AGREE_DEG = 30.0           # a revolution's own loudest direction this close to the overall one agrees
MIN_REV_SAMPLES = 8        # samples a revolution needs to have an opinion


@dataclass
class Estimate:
    bearing: float          # degrees
    contrast_db: float      # loudest bin above the median of the bins seen
    coverage: float         # fraction of 10 deg bins with data
    peak_db: float
    n: int
    revs: int = 0               # revolutions (or halves) that had an opinion
    agree: float | None = None  # fraction of them whose own loudest direction matches the overall one
    check: str = "single"       # single: one revolution, nothing to cross-check | revs: per revolution |
                                # halves: even vs odd revolutions (too few samples per revolution) |
                                # none: several revolutions, too few samples even for halves

    @property
    def trusted(self) -> bool:
        if self.coverage < 0.5 or self.contrast_db < 3.0:
            return False
        if self.check == "single":
            return True
        return self.check != "none" and (self.agree or 0) >= 0.6

    def _reps(self) -> str:
        if self.check == "revs":
            return f", {round(self.agree * self.revs)} of {self.revs} revolutions agree"
        if self.check == "halves":
            return ", even and odd revolutions agree" if self.agree == 1 else ", even and odd revolutions disagree"
        if self.check == "none":
            return ", too few records per revolution to cross-check"
        return ""

    def text(self) -> str:
        if not self.trusted:
            return (f"bearing unclear ({100 * self.coverage:.0f}% of the circle seen, "
                    f"+{self.contrast_db:.0f} dB{self._reps()})")
        one = " (one revolution only)" if self.check == "single" else ""
        return (f"toward {self.bearing:.0f} deg (+{self.contrast_db:.0f} dB over the rest of the circle"
                f"{self._reps()}){one}")


def estimate(samples, bin_deg: float = 10.0) -> Estimate | None:
    """samples: iterable of (bearing_deg, level_db) or (bearing_deg, level_db, revolution)."""
    nb = int(round(360 / bin_deg))
    lin = np.zeros(nb)
    cnt = np.zeros(nb)
    n = 0
    by_rev: dict[int, list] = {}
    for smp in samples:
        b, db = smp[0], smp[1]
        if b is None or db is None:
            continue
        if len(smp) > 2 and smp[2] is not None:
            by_rev.setdefault(int(smp[2]), []).append((b, db))
        i = int(b // bin_deg) % nb
        lin[i] += 10 ** (db / 10)
        cnt[i] += 1
        n += 1
    if n == 0:
        return None
    seen = cnt > 0
    mean = np.where(seen, lin / np.maximum(cnt, 1), 0.0)
    db = np.full(nb, np.nan)
    db[seen] = 10 * np.log10(np.maximum(mean[seen], 1e-30))
    k = int(np.nanargmax(db))
    # Refine within +-2 bins of the loudest: power-weighted circular mean of the bin centres.
    idx = [(k + d) % nb for d in range(-2, 3)]
    w = np.array([mean[i] for i in idx])
    w = np.maximum(w - w.min(), 0) if w.max() > w.min() else np.ones_like(w)
    ang = np.radians([(i + 0.5) * bin_deg for i in idx])
    b = math.degrees(math.atan2(float((w * np.sin(ang)).sum()), float((w * np.cos(ang)).sum()))) % 360
    med = float(np.nanmedian(db[seen]))
    est = Estimate(b, float(db[k]) - med, float(seen.mean()), float(db[k]), n)
    if len(by_rev) < 2:
        return est                          # one revolution (or no revolution info): nothing to cross-check
    revs = [estimate(v, bin_deg) for v in by_rev.values() if len(v) >= MIN_REV_SAMPLES]
    revs = [r for r in revs if r is not None and r.coverage >= 0.5]
    check = "revs"
    if len(revs) < 2:
        # Too few records in each revolution (a hopping Wi-Fi board): compare even with odd revolutions.
        halves = [[s for r, v in by_rev.items() if r % 2 == p for s in v] for p in (0, 1)]
        revs = [estimate(h, bin_deg) for h in halves if len(h) >= MIN_REV_SAMPLES]
        revs = [r for r in revs if r is not None and r.coverage >= 0.5]
        check = "halves" if len(revs) == 2 else "none"
    est.check = check
    if revs and check != "none":
        est.revs = len(revs)
        est.agree = sum(abs((r.bearing - b + 180) % 360 - 180) <= AGREE_DEG for r in revs) / len(revs)
    return est


class BearingMap:
    def __init__(self, sectors: int = 12, block_mhz: int = 5, keep: int = 120, min_visits: int = 6,
                 max_visit_s: float = 2.0, close_after_s: float = 0.5):
        self.S, self.block = sectors, block_mhz
        self.width = 360.0 / sectors
        self.nb = (F_HI - F_LO) // block_mhz
        self.K, self.min_visits = keep, min_visits
        self.max_visit_ns, self.close_ns = int(max_visit_s * NS), int(close_after_s * NS)
        self.hist = np.full((sectors, self.nb, keep), np.nan, dtype=np.float32)
        self.vt = np.zeros((sectors, keep), dtype=np.int64)       # when each visit closed
        self.pos = np.zeros(sectors, dtype=int)
        self.nvis = np.zeros(sectors, dtype=int)
        self.open: dict[tuple, list] = {}
        self.rev_s: float | None = None

    def sector_of(self, bearing: float) -> int:
        return int(bearing // self.width) % self.S

    def centre(self, s: int) -> float:
        return (s + 0.5) * self.width

    def feed(self, rec, bearing: float, unwrapped: float, t_ns: int, rev_s: float | None) -> None:
        """One E record (sss.proto.IsmBins) captured at host time t_ns, antenna at `bearing`."""
        self.rev_s = rev_s
        n = min(rec.n, len(rec.p_mean))
        if n <= 0:
            return
        mean = np.frombuffer(rec.p_mean[:n], dtype=np.uint8)
        duty = np.frombuffer(rec.duty[:n].ljust(n, b"\0"), dtype=np.uint8).astype(float) / 255.0
        f = (rec.f0_khz + np.arange(n) * rec.bin_khz) // 1000
        blk = (f - F_LO) // self.block
        ok = (mean > 0) & (blk >= 0) & (blk < self.nb)
        if not ok.any():
            return
        vid = int(unwrapped // self.width)
        turning = rev_s is not None and rev_s / self.S <= self.max_visit_ns / NS
        key = (vid,) if turning else (vid, t_ns // self.max_visit_ns)
        v = self.open.get(key)
        if v is None:
            v = self.open[key] = [self.sector_of(bearing), np.zeros(self.nb), np.zeros(self.nb), t_ns]
        np.add.at(v[1], blk[ok], duty[ok])
        np.add.at(v[2], blk[ok], 1)
        v[3] = max(v[3], t_ns)
        self.tick(t_ns)

    def tick(self, now_ns: int) -> None:
        """Close the visits nothing has been added to for `close_after_s` (records arrive slightly out of
        order across boards, so a visit stays open a little after the beam has moved on)."""
        for key in [k for k, v in self.open.items() if now_ns - v[3] > self.close_ns]:
            s, sm, cn, last = self.open.pop(key)
            if not cn.any():
                continue
            with np.errstate(invalid="ignore", divide="ignore"):
                vals = np.where(cn > 0, sm / cn, np.nan)
            p = self.pos[s]
            self.hist[s, :, p] = vals
            self.vt[s, p] = last
            self.pos[s] = (p + 1) % self.K
            self.nvis[s] += 1

    def _slice(self, lo: int, hi: int) -> slice:
        return slice(max(0, (lo - F_LO) // self.block), min(self.nb, -(-(hi - F_LO) // self.block)))

    def now_and_usual(self, s: int, lo: int, hi: int, now_ns: int) -> tuple[float, float | None, int] | None:
        """(busy on the newest visit, usual busy = median of older visits or None, older visits counted)
        for sector `s` over [lo, hi) MHz. None when the sector has no recent data there."""
        k = int(min(self.nvis[s], self.K))
        if k == 0:
            return None
        order = [(self.pos[s] - 1 - i) % self.K for i in range(k)]          # newest first
        block = self.hist[s, self._slice(lo, hi)][:, order]
        has = ~np.isnan(block)
        cnt = has.sum(axis=0)
        if not cnt.any():
            return None
        per_visit = np.where(cnt > 0, np.nansum(block, axis=0) / np.maximum(cnt, 1), np.nan)
        valid = np.flatnonzero(cnt > 0)
        newest = valid[0]
        fresh = max(5.0, 3 * self.rev_s) if self.rev_s else 5.0
        if now_ns - int(self.vt[s, order[newest]]) > fresh * NS:
            return None                       # the beam hasn't been here (or nothing scanned it) lately
        older = per_visit[valid[1:]]
        usual = float(np.median(older)) if older.size >= self.min_visits else None
        return float(per_visit[newest]), usual, int(older.size)

    def hottest(self, ranges, now_ns: int, min_busy: float, min_x: float, floor: float = 0.005):
        """(sector, lo, hi, x, busy, usual) of the range and direction furthest above its own usual level,
        if any is at least `min_busy` busy and `min_x` times usual."""
        best = None
        for s in range(self.S):
            for lo, hi in ranges:
                r = self.now_and_usual(s, lo, hi, now_ns)
                if r is None or r[1] is None:
                    continue
                busy, usual, _ = r
                x = busy / max(usual, floor)
                if busy >= min_busy and x >= min_x and (best is None or x > best[3]):
                    best = (s, lo, hi, x, busy, usual)
        return best


class Profiles:
    """Signal strength against bearing per transmitter (Wi-Fi addr2, BLE address), last `keep_s`."""

    def __init__(self, keep_s: float = 180.0, max_addrs: int = 3000):
        self.keep_ns, self.max_addrs = int(keep_s * NS), max_addrs
        self.d: OrderedDict[str, deque] = OrderedDict()
        self.kind: dict[str, str] = {}

    def add(self, addr: str, rssi: int, bearing: float, t_ns: int, kind: str, rev: int | None = None) -> None:
        q = self.d.get(addr)
        if q is None:
            q = self.d[addr] = deque()
            self.kind[addr] = kind
            if len(self.d) > self.max_addrs:
                old, _ = self.d.popitem(last=False)
                self.kind.pop(old, None)
        else:
            self.d.move_to_end(addr)
        q.append((t_ns, bearing, rssi, rev))
        while q and t_ns - q[0][0] > self.keep_ns:
            q.popleft()

    def estimate(self, addr: str, since_ns: int | None = None) -> Estimate | None:
        q = self.d.get(addr)
        if not q:
            return None
        return estimate((b, r, v) for t, b, r, v in q if since_ns is None or t >= since_ns)

    def busiest(self, n: int = 10) -> list[tuple[str, int]]:
        return sorted(((a, len(q)) for a, q in self.d.items()), key=lambda x: -x[1])[:n]
