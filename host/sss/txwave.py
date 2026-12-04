"""Custom transmit waveforms for the cell boards (dfsweep firmware 0.3+, `TXW` / `TX,custom`).

A waveform is one period of complex baseband samples at 80 MS/s, looped gapless by the board.
Its length is a power of two from 256 to 4096 (3.2 to 51.2 us). The board refuses it with
`ERR,TX,oob=<dB>` if more than -30 dBc of its power lies beyond the offset the band lock allows at
the chosen LO; `oob_dbc()` makes the same check here before uploading.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

FS = 80e6
N_MIN, N_MAX = 256, 4096
PER_LINE = 23          # 5 hex digits per sample: "TXW,4095," + 115 + "\n" stays within 127 bytes
FULL_SCALE = 511
ISM_LO_KHZ, ISM_HI_KHZ = 2_400_000, 2_483_500


def load(path: str | Path) -> np.ndarray:
    """Complex samples from a .npy (complex, or N x 2 I/Q) or a two-column text file (I Q)."""
    path = Path(path)
    if path.suffix == ".npy":
        a = np.asarray(np.load(path))
    else:
        a = np.loadtxt(path, delimiter="," if path.suffix == ".csv" else None)
    if np.iscomplexobj(a):
        return a.ravel()
    if a.ndim == 2 and a.shape[1] == 2:
        return a[:, 0] + 1j * a[:, 1]
    raise ValueError("expected complex samples or two columns (I, Q)")


def to_words(samples, peak: float = 400.0) -> list[int]:
    """Raw DAC words (Q << 10 | I, 10-bit two's complement each).

    Samples with |I|, |Q| <= 1 are taken as normalised and scaled so the largest reaches `peak`;
    anything larger must already be DAC units within +-511.
    """
    x = np.asarray(samples, dtype=complex).ravel()
    n = len(x)
    if n < N_MIN or n > N_MAX or n & (n - 1):
        raise ValueError(f"length must be a power of two from {N_MIN} to {N_MAX}, not {n}")
    m = max(np.abs(x.real).max(), np.abs(x.imag).max())
    if m == 0:
        raise ValueError("waveform is all zero")
    if m <= 1.0:
        if not 0 < peak <= FULL_SCALE:
            raise ValueError(f"peak must be 1 to {FULL_SCALE}")
        x = x * (peak / m)
    i = np.round(x.real).astype(int)
    q = np.round(x.imag).astype(int)
    if max(np.abs(i).max(), np.abs(q).max()) > FULL_SCALE:
        raise ValueError(f"samples beyond +-{FULL_SCALE} (scale them to |I|, |Q| <= 1 instead)")
    return [int(v) for v in ((q & 0x3FF) << 10) | (i & 0x3FF)]


def from_words(words) -> np.ndarray:
    w = np.asarray(words, dtype=np.int64)
    i = ((w & 0x3FF) ^ 0x200) - 0x200
    q = (((w >> 10) & 0x3FF) ^ 0x200) - 0x200
    return i + 1j * q


def txw_lines(words) -> list[tuple[str, int, str]]:
    """("TXW", index, hex) per command line."""
    return [("TXW", s, "".join(f"{v:05x}" for v in words[s:s + PER_LINE])) for s in range(0, len(words), PER_LINE)]


def fmax_hz(lo_mhz: int, guard_khz: int = 500, max_offset_khz: int = 20000) -> float:
    """Largest |offset| whose signal and IQ image stay in band at this LO (firmware defaults), < 0 if none."""
    if not ISM_LO_KHZ // 1000 <= lo_mhz <= ISM_HI_KHZ // 1000:
        return -1.0
    room = min(lo_mhz * 1000 - ISM_LO_KHZ, ISM_HI_KHZ - lo_mhz * 1000) - guard_khz
    room = min(room, max_offset_khz)
    return -1.0 if room < 0 else room * 1000.0


def oob_dbc(words, lo_mhz: int, **band) -> float:
    """Power beyond the band lock relative to the total, dB (as the board computes it)."""
    fmax = fmax_hz(lo_mhz, **band)
    if fmax < 0:
        return 0.0
    x = from_words(words)
    n = len(x)
    p = np.abs(np.fft.fft(x)) ** 2
    f = np.abs(np.fft.fftfreq(n, 1 / FS))
    out = (f > fmax) | (np.arange(n) == n // 2)
    total = p.sum()
    if total == 0:
        raise ValueError("waveform is all zero")
    oob = p[out].sum()
    return max(-99.9, 10 * math.log10(oob / total)) if oob > 0 else -99.9
