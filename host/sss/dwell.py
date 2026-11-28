"""Call vs data vs idle from DWELL captures (P records) on one uplink channel.

A cell board in DWELL mode captures one frequency back to back: each P record is one capture
(0.2 to 1 ms) cut into power slices, plus how many 1 MHz bins were occupied. This module turns
a recording of them into per-window features and a rule-based label:

- busy fraction: slices above the dwell's own floor (its FLOOR_PCTL percentile) + BUSY_MARGIN_DB;
- bursts: runs of busy 1 ms grid cells (unsampled cells between two busy ones join the run);
- periodicity: autocorrelation of the busy/idle grid (1 ms, unsampled cells masked out) over lags
  PERIOD_MIN_MS..PERIOD_MAX_MS, its strongest peak (fundamental preferred) and strength 0..1;
- occupancy: mean occupied MHz of the captures that had a busy slice.

Rules, in this order (tune the constants against a labelled recording):
  voice  a strong period near 20 / 40 ms (talking) or 160 ms (silence, SID frames), narrow, not busy,
         at least VOICE_MIN_BURSTS bursts (SID alone is below the idle busy fraction)
  idle   busy < IDLE_MAX_BUSY
  data   busy >= DATA_MIN_BUSY or wide (occupancy >= DATA_MIN_OCC_MHZ)
  ?      anything else

Caveat: a connected but idle phone also sends periodic control (CQI, SRS) every 5-80 ms, which can
look like voice at low busy fractions; check it against the "idle, screen on" case.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from .proto import Dwell, parse
from .record import META

NS = 1_000_000_000

# ---------------------------------------------------------------- thresholds (tune these)
FLOOR_PCTL = 20.0           # percentile of all slice powers of one dwell = its noise floor
BUSY_MARGIN_DB = 6.0        # a slice is busy above floor + this
GRID_MS = 1.0               # time grid for bursts and periodicity
PERIOD_MIN_MS = 5
PERIOD_MAX_MS = 200
FUNDAMENTAL_FRAC = 0.8      # the shortest lag with >= this fraction of the best peak is the period
MIN_PAIRS = 30              # autocorrelation lag needs this many sampled pairs
IDLE_MAX_BUSY = 0.01
VOICE_PERIODS_MS = (20.0, 40.0)
VOICE_SID_MS = 160.0
PERIOD_TOL = 0.12           # +-12 % around a voice period
VOICE_MIN_STRENGTH = 0.3
VOICE_MIN_BURSTS = 4        # per window
VOICE_MAX_BUSY = 0.25
VOICE_MAX_OCC_MHZ = 6.0
DATA_MIN_BUSY = 0.25
DATA_MIN_OCC_MHZ = 8.0
CAP_SPAN_S = 0.0025         # added to a partial last window's span for the captures/s figure


@dataclass
class DwellWindow:
    t0_ns: int                  # host clock, window start
    wall: str
    marks: list[str]
    f_khz: int
    bw_khz: int
    captures: int
    cps: float                  # captures per second
    busy: float                 # fraction of slices
    bursts: int
    burst_ms: float | None      # median burst length
    period_ms: float | None
    strength: float             # 0..1
    occ_mhz: float | None       # mean occupied MHz of captures with a busy slice
    clipped: float              # fraction of captures with clipped samples
    label: str = "?"


@dataclass
class _Cap:
    host_ns: int
    t_us: int
    rec: Dwell


@dataclass
class _Session:
    f_khz: int
    bw_khz: int
    caps: list = field(default_factory=list)


def _match(p: float | None, target: float) -> bool:
    return p is not None and abs(p - target) <= PERIOD_TOL * target


def label(busy: float, period_ms: float | None, strength: float, occ_mhz: float | None,
          n_bursts: int = VOICE_MIN_BURSTS) -> str:
    occ = occ_mhz or 0.0
    periodic = strength >= VOICE_MIN_STRENGTH and (
        any(_match(period_ms, v) for v in VOICE_PERIODS_MS) or _match(period_ms, VOICE_SID_MS))
    if (periodic and n_bursts >= VOICE_MIN_BURSTS and busy <= VOICE_MAX_BUSY
            and occ <= VOICE_MAX_OCC_MHZ):
        return "voice"
    if busy < IDLE_MAX_BUSY:
        return "idle"
    if busy >= DATA_MIN_BUSY or occ >= DATA_MIN_OCC_MHZ:
        return "data"
    return "?"


def _grid(caps: list[_Cap], thr: float, t0_us: int, n_cells: int) -> np.ndarray:
    """Busy grid: 1.0 busy, 0.0 idle, nan unsampled. A cell is busy if any slice in it is busy."""
    g = np.full(n_cells, np.nan)
    cell_us = GRID_MS * 1000.0
    for c in caps:
        s_us = c.rec.slice_ns / 1000.0
        for k, p in enumerate(c.rec.pow):
            if p is None:
                continue
            i = int((c.t_us + k * s_us - t0_us) // cell_us)
            if 0 <= i < n_cells:
                b = 1.0 if p > thr else 0.0
                g[i] = b if np.isnan(g[i]) else max(g[i], b)
    return g


def periodicity(g: np.ndarray) -> tuple[float | None, float]:
    """(period in ms, strength 0..1) from a busy grid with nan for unsampled cells."""
    ok = ~np.isnan(g)
    if ok.sum() < MIN_PAIRS:
        return None, 0.0
    m = np.nanmean(g)
    x = np.where(ok, g - m, 0.0)
    w = ok.astype(float)
    lo = max(1, int(PERIOD_MIN_MS / GRID_MS))
    hi = min(len(g) - 1, int(PERIOD_MAX_MS / GRID_MS))
    r = np.full(hi + 1, np.nan)
    for lag in range(lo, hi + 1):
        a, b = x[:-lag], x[lag:]
        wa, wb = w[:-lag], w[lag:]
        both = wa * wb
        if both.sum() < MIN_PAIRS:
            continue
        num = float((a * b * both).sum())
        den = float(np.sqrt((a * a * both).sum() * (b * b * both).sum()))
        if den > 0:
            r[lag] = num / den
    if np.all(np.isnan(r)):
        return None, 0.0
    best = float(np.nanmax(r))
    if best <= 0:
        return None, 0.0
    # The fundamental: the shortest lag that is a local peak near the best height.
    for lag in range(lo, hi + 1):
        v = r[lag]
        if np.isnan(v) or v < FUNDAMENTAL_FRAC * best:
            continue
        left = r[lag - 1] if lag - 1 >= lo and not np.isnan(r[lag - 1]) else -np.inf
        right = r[lag + 1] if lag + 1 <= hi and not np.isnan(r[lag + 1]) else -np.inf
        if v >= left and v >= right:
            return lag * GRID_MS, min(1.0, v)
    return float(np.nanargmax(r)) * GRID_MS, min(1.0, best)


def bursts(g: np.ndarray) -> tuple[int, float | None]:
    """(number of bursts, median length ms): runs of busy cells, single unsampled gaps joined."""
    runs, cur, gap = [], 0, 0
    for v in g:
        if np.isnan(v):
            if cur:
                gap += 1
                if gap > 1:
                    runs.append(cur)
                    cur, gap = 0, 0
            continue
        if v >= 0.5:
            cur += 1 + gap
            gap = 0
        else:
            if cur:
                runs.append(cur)
            cur, gap = 0, 0
    if cur:
        runs.append(cur)
    if not runs:
        return 0, None
    return len(runs), float(np.median(runs)) * GRID_MS


def window_features(caps: list[_Cap], thr: float, t0_us: int, span_us: int) -> dict:
    n_cells = max(1, int(span_us / (GRID_MS * 1000.0)))
    g = _grid(caps, thr, t0_us, n_cells)
    pw = np.array([p for c in caps for p in c.rec.pow if p is not None])
    busy = float((pw > thr).mean()) if pw.size else 0.0
    period, strength = periodicity(g)
    nb, blen = bursts(g)
    active = [c.rec.occ for c in caps if any(p is not None and p > thr for p in c.rec.pow)]
    occ = float(np.mean(active)) if active else None
    clipped = float(np.mean([c.rec.clipped > 0 for c in caps])) if caps else 0.0
    return dict(busy=busy, period_ms=period, strength=strength, bursts=nb, burst_ms=blen,
                occ_mhz=occ, clipped=clipped)


def analyze(lines: Iterable[tuple[int, str, str]], window_s: float = 2.0) -> list[DwellWindow]:
    """Windows of every dwell session in a recording ((host_ns, rx_id, line) with metadata)."""
    wall_off = None
    marks: list[tuple[int, str]] = []
    sessions: list[_Session] = []
    offset: dict[str, int] = {}          # rx_id -> min(host_ns - t_us * 1000): board to host clock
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
                marks.append((host_ns, parts[1] if len(parts) > 1 else "?"))
            continue
        if not line.startswith("P,"):
            continue
        rec = parse(line)
        if not isinstance(rec, Dwell):
            continue
        d = host_ns - rec.t_us * 1000
        offset[rx_id] = min(offset.get(rx_id, d), d)
        s = sessions[-1] if sessions else None
        # A new session: other frequency/bandwidth, or a gap of more than 2 s.
        if (s is None or (s.f_khz, s.bw_khz) != (rec.f_khz, rec.bw_khz)
                or rec.t_us - s.caps[-1].t_us > 2_000_000):
            s = _Session(rec.f_khz, rec.bw_khz)
            sessions.append(s)
        s.caps.append(_Cap(host_ns, rec.t_us, rec))

    out: list[DwellWindow] = []
    win_us = int(window_s * 1e6)
    for s in sessions:
        pw = np.array([p for c in s.caps for p in c.rec.pow if p is not None])
        if not pw.size:
            continue
        thr = float(np.percentile(pw, FLOOR_PCTL)) + BUSY_MARGIN_DB
        t_start = s.caps[0].t_us
        t_stop = s.caps[-1].t_us
        rx_off = min(offset.values()) if offset else 0
        i = 0
        w0 = t_start
        while w0 <= t_stop:
            w1 = w0 + win_us
            caps = []
            while i < len(s.caps) and s.caps[i].t_us < w1:
                caps.append(s.caps[i])
                i += 1
            if caps:
                f = window_features(caps, thr, w0, win_us)
                h0 = w0 * 1000 + rx_off
                h1 = w1 * 1000 + rx_off
                wall = (time.strftime("%H:%M:%S", time.localtime((h0 + wall_off) / NS))
                        if wall_off is not None else f"+{(w0 - t_start) / 1e6:6.1f}s")
                mk = [m for t, m in marks if h0 <= t < h1]
                span_s = min(window_s, (t_stop - w0) / 1e6 + CAP_SPAN_S)
                dw = DwellWindow(h0, wall, mk, s.f_khz, s.bw_khz, len(caps), len(caps) / span_s,
                                 f["busy"], f["bursts"], f["burst_ms"], f["period_ms"], f["strength"],
                                 f["occ_mhz"], f["clipped"])
                dw.label = label(dw.busy, dw.period_ms, dw.strength, dw.occ_mhz, dw.bursts)
                out.append(dw)
            w0 = w1
    return out


def format_window(w: DwellWindow) -> str:
    mk = f"[{''.join(w.marks)}]" if w.marks else ""
    per = "-" if w.period_ms is None else f"{w.period_ms:4.0f}ms"
    blen = "-" if w.burst_ms is None else f"{w.burst_ms:4.1f}"
    occ = "-" if w.occ_mhz is None else f"{w.occ_mhz:4.1f}"
    return (f"{w.wall} {mk:5} {w.label:5}  busy {100 * w.busy:5.1f}%  bursts {w.bursts:4} med {blen:>4}ms  "
            f"period {per:>6} r={w.strength:.2f}  occ {occ:>4}MHz  clip {100 * w.clipped:3.0f}%  "
            f"{w.cps:4.0f} cap/s  {w.f_khz / 1000:.1f}/{w.bw_khz / 1000:.0f} MHz")
