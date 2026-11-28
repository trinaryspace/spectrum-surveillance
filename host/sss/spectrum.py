"""Band power state from the cell/ISM receivers (E and C records)."""
from __future__ import annotations

from dataclasses import dataclass

from .proto import Carrier, IsmBins

NS = 1_000_000_000

# (name, start MHz, stop MHz). US bands the S3 can tune (PCS uplink: a nearby phone transmitting), plus ISM.
BANDS = [
    ("PCS uplink (phones)", 1850, 1910),
    ("PCS downlink", 1930, 1995),
    ("AWS downlink", 2110, 2200),
    ("2.4 GHz ISM", 2400, 2483),
    ("n41 / B41 (TDD)", 2496, 2690),
]


@dataclass(slots=True)
class Bin:
    mean: float          # dBFS, exponentially averaged
    peak: float          # dBFS, decaying maximum
    duty: float          # 0..1, exponentially averaged
    last_ns: int


@dataclass(slots=True)
class CarrierState:
    f_khz: int
    bw_khz: int
    p_dbfs: float
    gain_idx: int
    clipped: bool
    last_ns: int


class Spectrum:
    """Per-MHz power, peak and duty, updated from E records; carrier powers from C records."""

    def __init__(self, alpha: float = 0.25, stale_s: float = 30.0):
        self.alpha = alpha
        self.stale_ns = int(stale_s * NS)
        self.bins: dict[int, Bin] = {}
        self.carriers: dict[tuple[int, int], CarrierState] = {}

    def update(self, rec, now_ns: int) -> None:
        if isinstance(rec, IsmBins):
            for i in range(rec.n):
                if i >= len(rec.p_mean) or rec.p_mean[i] == 0:
                    continue                       # no data for this bin
                f = (rec.f0_khz + i * rec.bin_khz) // 1000
                mean = rec.p_mean[i] / 2 - 128
                peak = rec.p_peak[i] / 2 - 128 if i < len(rec.p_peak) and rec.p_peak[i] else mean
                duty = rec.duty[i] / 255 if i < len(rec.duty) else 0.0
                b = self.bins.get(f)
                if b is None or now_ns - b.last_ns > self.stale_ns:
                    self.bins[f] = Bin(mean, peak, duty, now_ns)
                else:
                    a = self.alpha
                    b.mean += a * (mean - b.mean)
                    b.duty += a * (duty - b.duty)
                    b.peak = max(peak, b.peak - 0.5)
                    b.last_ns = now_ns
        elif isinstance(rec, Carrier):
            self.carriers[(rec.f_khz, rec.bw_khz)] = CarrierState(
                rec.f_khz, rec.bw_khz, rec.p_dbfs, rec.gain_idx, bool(rec.clipped), now_ns)

    def fresh(self, now_ns: int) -> dict[int, Bin]:
        return {f: b for f, b in self.bins.items() if now_ns - b.last_ns <= self.stale_ns}

    def floor(self, now_ns: int) -> float | None:
        """Noise-floor estimate: 10th percentile of all fresh per-MHz means."""
        vals = sorted(b.mean for b in self.fresh(now_ns).values())
        if not vals:
            return None
        return vals[len(vals) // 10]

    def band_rows(self, now_ns: int, block_mhz: int = 5):
        """Per band: blocks of (start MHz, mean dB above floor or None), plus summary numbers."""
        fresh = self.fresh(now_ns)
        fl = self.floor(now_ns)
        rows = []
        if fl is None:
            return rows, None
        for name, lo, hi in BANDS:
            have = {f: b for f, b in fresh.items() if lo <= f < hi}
            if not have:
                continue
            blocks = []
            for start in range(lo, hi, block_mhz):
                vals = [have[f].mean for f in range(start, start + block_mhz) if f in have]
                blocks.append((start, (sum(vals) / len(vals) - fl) if vals else None))
            best_f = max(have, key=lambda f: have[f].mean)
            rows.append({
                "name": name, "lo": lo, "hi": hi, "blocks": blocks,
                "median": sorted(b.mean for b in have.values())[len(have) // 2],
                "best_f": best_f, "best": have[best_f].mean, "peak": max(b.peak for b in have.values()),
                "duty": sum(b.duty for b in have.values()) / len(have),
                "coverage": len(have) / (hi - lo),
            })
        return rows, fl
