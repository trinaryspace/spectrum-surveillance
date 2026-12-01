"""Where the antenna points, at any host time. Everything in the lab is tagged with this.

Sources (all give `bearing_at(host_ns)` in degrees 0..360, `unwrapped_at` as a continuous angle, and
`rev_s()` the current seconds per revolution, None when the antenna isn't turning):

  EncoderBearing  `A,t_us,count,index_count` records from the base board (docs/protocol.md). Assumed
                  contract, since the base firmware isn't written yet: `count` runs 0..cpr-1 and resets
                  at the index pulse, `index_count` adds one per revolution, so the continuous angle is
                  (index_count + count / cpr) * 360 + north. Board time goes to host time through the
                  board's own `T` heartbeats (Clocks).
  FixedBearing    The antenna doesn't turn (bench): always `deg`.
  SimBearing      A steady `rpm` from the first time asked, for trying the lab without the base board.

Board records are timed by when they were captured, not when they arrived: Clocks fits each board's
`T` heartbeats (sss.clock.ClockFit) and maps its `t_us` onto host time. USB delivery jitter (several
ms) would otherwise smear bearings by ~0.4 degrees per 10 ms at 10 s per revolution.
"""
from __future__ import annotations

import bisect
from collections import deque
from typing import Protocol

from sss.clock import ClockFit
from sss.proto import Encoder, Tick

NS = 1_000_000_000


def wrap(deg: float) -> float:
    return deg % 360.0


def ang_diff(a: float, b: float) -> float:
    """a - b in -180..180."""
    return (a - b + 180.0) % 360.0 - 180.0


class Clocks:
    """Capture time on the host clock for every board record (arrival time until a board's heartbeats
    have been seen)."""

    def __init__(self):
        self.fits: dict[str, ClockFit] = {}

    def host_time(self, rx_id: str, rec, arrival_ns: int) -> int:
        fit = self.fits.get(rx_id)
        if fit is None:
            fit = self.fits[rx_id] = ClockFit()
        if isinstance(rec, Tick):
            fit.add(rec.t_us, arrival_ns)
        t_us = getattr(rec, "t_us", None)
        if t_us is None or not fit.ready:
            return arrival_ns
        t = fit.to_host_ns(t_us)
        # A capture can't be in the future, and a fit gone wrong (reboot) mustn't move it by seconds.
        return arrival_ns if t is None or t > arrival_ns or arrival_ns - t > 2 * NS else t


class BearingSource(Protocol):
    def feed(self, rx_id: str, rec, host_ns: int) -> None: ...

    def bearing_at(self, host_ns: int) -> float | None: ...

    def unwrapped_at(self, host_ns: int) -> float | None: ...

    def rev_s(self) -> float | None: ...

    def describe(self) -> str: ...


class FixedBearing:
    def __init__(self, deg: float):
        self.deg = wrap(deg)

    def feed(self, rx_id, rec, host_ns) -> None:
        pass

    def bearing_at(self, host_ns):
        return self.deg

    def unwrapped_at(self, host_ns):
        return self.deg

    def rev_s(self):
        return None

    def describe(self) -> str:
        return f"fixed at {self.deg:g} deg (antenna not turning)"


class SimBearing:
    def __init__(self, rpm: float, offset_deg: float = 0.0):
        self.rpm, self.offset = float(rpm), float(offset_deg)
        self.t0: int | None = None

    def feed(self, rx_id, rec, host_ns) -> None:
        if self.t0 is None:
            self.t0 = host_ns

    def unwrapped_at(self, host_ns):
        if self.t0 is None:
            self.t0 = host_ns
        return self.offset + 360.0 * self.rpm / 60.0 * (host_ns - self.t0) / NS

    def bearing_at(self, host_ns):
        return wrap(self.unwrapped_at(host_ns))

    def rev_s(self):
        return 60.0 / abs(self.rpm) if self.rpm else None

    def describe(self) -> str:
        return f"simulated {self.rpm:g} rpm from {self.offset:g} deg (not the real antenna)"


class EncoderBearing:
    """Angle samples from the base board, interpolated between samples and extrapolated at most
    `max_extrap_s` past the newest one (after that the bearing is unknown: None)."""

    def __init__(self, cpr: int, north_deg: float = 0.0, board: str = "base", keep_s: float = 600.0,
                 max_extrap_s: float = 0.5):
        self.cpr, self.north, self.board = int(cpr), float(north_deg), board
        self.keep_ns, self.max_extrap_ns = int(keep_s * NS), int(max_extrap_s * NS)
        self.t: deque[int] = deque()
        self.a: deque[float] = deque()

    def feed(self, rx_id, rec, host_ns) -> None:
        if rx_id != self.board or not isinstance(rec, Encoder):
            return
        if self.t and host_ns <= self.t[-1]:
            return                         # out of order or duplicate
        self.t.append(host_ns)
        self.a.append((rec.index_count + rec.count / self.cpr) * 360.0 + self.north)
        while self.t and host_ns - self.t[0] > self.keep_ns:
            self.t.popleft()
            self.a.popleft()

    def unwrapped_at(self, host_ns):
        n = len(self.t)
        if n == 0:
            return None
        if n == 1:
            return self.a[0] if abs(host_ns - self.t[0]) <= self.max_extrap_ns else None
        if host_ns < self.t[0]:
            return None
        i = bisect.bisect_right(self.t, host_ns)
        if i >= n:                          # past the newest sample: carry on at the recent speed, briefly
            if host_ns - self.t[-1] > self.max_extrap_ns:
                return None
            i = n - 1
        t0, t1, a0, a1 = self.t[i - 1], self.t[i], self.a[i - 1], self.a[i]
        return a0 + (a1 - a0) * (host_ns - t0) / max(1, t1 - t0)

    def bearing_at(self, host_ns):
        u = self.unwrapped_at(host_ns)
        return None if u is None else wrap(u)

    def rev_s(self, span_s: float = 2.0):
        if len(self.t) < 2:
            return None
        t1, a1 = self.t[-1], self.a[-1]
        j = max(0, bisect.bisect_left(self.t, t1 - int(span_s * NS)) - 1)
        dt = (t1 - self.t[j]) / NS
        if dt <= 0:
            return None
        speed = (a1 - self.a[j]) / dt       # deg/s
        return 360.0 / abs(speed) if abs(speed) >= 1.0 else None

    def describe(self) -> str:
        return f"encoder on '{self.board}', {self.cpr} counts/rev, north {self.north:g} deg"


def parse_source(spec: str, cpr: int = 4096, north: float = 0.0) -> BearingSource:
    """encoder | fixed:DEG | sim:RPM[:OFFSET]"""
    kind, _, rest = spec.partition(":")
    try:
        if kind == "encoder" and not rest:
            return EncoderBearing(cpr, north)
        if kind == "fixed" and rest:
            return FixedBearing(float(rest))
        if kind == "sim" and rest:
            rpm, _, off = rest.partition(":")
            return SimBearing(float(rpm), float(off or 0))
    except ValueError:
        pass
    raise ValueError(f"bearing source {spec!r}: use encoder, fixed:DEG or sim:RPM[:OFFSET]")
