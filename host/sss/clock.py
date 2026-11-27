"""Map a board's `t_us` (microseconds since boot) onto host `time.monotonic_ns()`.

Every `T` heartbeat gives a pair (t_us, host_ns at line arrival). Arrival = send time + USB/OS
latency, and the latency is always positive with a long tail, so within each ~1 s bucket only the
point with the smallest (host_ns - t_us*1000) is kept: that is the least-delayed one. A least-squares
line through those minima over a sliding window (~30 s) gives offset and drift.
"""
from __future__ import annotations

from collections import deque

import numpy as np


class ClockFit:
    def __init__(self, window_s: float = 30.0, bucket_s: float = 1.0, reset_backstep_us: int = 1_000_000):
        self.window_ns = int(window_s * 1e9)
        self.bucket_ns = int(bucket_s * 1e9)
        self.reset_backstep_us = reset_backstep_us
        self._points: deque[tuple[int, int, int]] = deque()  # (bucket, t_us, host_ns), min latency
        self._last_t_us: int | None = None
        self._dirty = False
        # Fit: host_ns = y0 + slope * (t_us - x0), slope in ns per us (1000 = no drift).
        self._x0 = 0
        self._y0 = 0.0
        self._slope = 1000.0
        self._residual_us = float("nan")
        self.resets = 0

    def reset(self) -> None:
        self._points.clear()
        self._last_t_us = None
        self._dirty = False
        self._slope = 1000.0
        self._residual_us = float("nan")

    def add(self, t_us: int, host_ns: int) -> None:
        """Add one heartbeat (board time, host arrival time)."""
        if self._last_t_us is not None and t_us < self._last_t_us - self.reset_backstep_us:
            self.reset()  # board rebooted: its clock restarted
            self.resets += 1
        self._last_t_us = t_us
        bucket = host_ns // self.bucket_ns
        lat = host_ns - t_us * 1000
        pts = self._points
        if pts and pts[-1][0] == bucket:
            _, t0, h0 = pts[-1]
            if lat < h0 - t0 * 1000:
                pts[-1] = (bucket, t_us, host_ns)
                self._dirty = True
        else:
            pts.append((bucket, t_us, host_ns))
            self._dirty = True
        while pts and host_ns - pts[0][2] > self.window_ns:
            pts.popleft()

    def _fit(self) -> None:
        self._dirty = False
        pts = self._points
        if not pts:
            return
        x = np.array([p[1] for p in pts], dtype=np.int64)
        y = np.array([p[2] for p in pts], dtype=np.int64)
        self._x0 = int(x[-1])
        y_ref = int(y[-1])
        dx = (x - self._x0).astype(np.float64)
        dy = (y - y_ref).astype(np.float64)
        if len(pts) < 3 or np.ptp(dx) < 1e6:  # too little span for a slope: offset only
            self._slope = 1000.0
            self._y0 = y_ref + float(np.min(dy - 1000.0 * dx))
            self._residual_us = float("nan")
            return
        slope, intercept = np.polyfit(dx, dy, 1)
        self._slope = float(slope)
        self._y0 = y_ref + float(intercept)
        res = dy - (slope * dx + intercept)
        self._residual_us = float(np.sqrt(np.mean(res * res)) / 1000.0)

    @property
    def ready(self) -> bool:
        return bool(self._points)

    @property
    def n_points(self) -> int:
        return len(self._points)

    def to_host_ns(self, t_us: int) -> int | None:
        """Host monotonic_ns corresponding to board time `t_us`; None before the first heartbeat."""
        if self._dirty:
            self._fit()
        if not self._points:
            return None
        return int(self._y0 + self._slope * (t_us - self._x0))

    @property
    def drift_ppm(self) -> float:
        """How fast the board clock runs slow (+) or fast (-) relative to the host, in ppm.

        Positive means host time advances more than board time over the same interval.
        """
        if self._dirty:
            self._fit()
        return (self._slope / 1000.0 - 1.0) * 1e6

    @property
    def residual_us(self) -> float:
        """RMS residual of the fitted minima, microseconds (nan until a slope is fitted)."""
        if self._dirty:
            self._fit()
        return self._residual_us
