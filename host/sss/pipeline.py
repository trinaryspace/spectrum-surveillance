"""The processing pipeline shared by `monitor` (live) and `replay`: one call per raw line.

    pipe = Pipeline()
    pipe.feed(host_ns, rx_id, line)

It parses the line, keeps per-board state (counters, current channel, clock fit) and pushes every
detection into the emitter table and any extra `detection_sinks`.

Seam for direction finding (not built yet): a bearing module will provide an `AngleSource`
(fed by the base board's `A` encoder records) and register a detection sink that receives the
angle alongside each detection, building per-emitter RSSI-vs-bearing profiles.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .clock import ClockFit
from .emitters import EmitterTable
from .proto import (DETECTIONS, Ack, Channel, Counters, Encoder, Err, Hello, ProtoError, Ssid, Tick,
                    parse_strict)
from .proto import Carrier, IsmBins, WifiTx, is_bogus_transmitter
from .activity import Activity
from .record import META
from .spectrum import Spectrum

NS = 1_000_000_000


class AngleSource(Protocol):
    """Antenna bearing in degrees at a host time, or None when unknown. Implemented later."""

    def bearing_at(self, host_ns: int) -> float | None: ...

    def feed(self, rx_id: str, rec, host_ns: int) -> None: ...


# sink(rx_id, record, host_ns, bearing_deg_or_None)
DetectionSink = Callable[[str, object, int, "float | None"], None]


class _LineRate:
    """Lines per second over the last ~2 s (1 s buckets)."""

    def __init__(self):
        self.buckets: deque[list[int]] = deque(maxlen=3)

    def add(self, host_ns: int) -> None:
        sec = host_ns // NS
        if self.buckets and self.buckets[-1][0] == sec:
            self.buckets[-1][1] += 1
        else:
            self.buckets.append([sec, 1])

    def rate(self, now_ns: int) -> float:
        sec = now_ns // NS
        full = [n for s, n in self.buckets if sec - 3 < s < sec]
        return sum(full) / len(full) if full else 0.0


@dataclass
class BoardState:
    rx_id: str
    hello: Hello | None = None
    port: str = ""
    serial_number: str | None = None
    lines: int = 0
    records: Counter = field(default_factory=Counter)  # per record type
    logs: int = 0            # non-record lines (boot/IDF logs)
    malformed: int = 0
    host_drops: int = 0      # lines dropped on the host (queue full)
    counters: dict = field(default_factory=dict)  # last N record
    channel: int | None = None
    last_ns: int = 0
    last_log: str = ""
    replies: deque = field(default_factory=lambda: deque(maxlen=8))  # recent ACK / ERR
    clock: ClockFit = field(default_factory=ClockFit)
    rate: _LineRate = field(default_factory=_LineRate)


class Pipeline:
    def __init__(self, table: EmitterTable | None = None, angle_source: AngleSource | None = None,
                 use_clock: bool = True):
        self.table = table if table is not None else EmitterTable()
        self.spectrum = Spectrum()
        self.activity = Activity()
        self.boards: dict[str, BoardState] = {}
        self.angle_source = angle_source
        self.detection_sinks: list[DetectionSink] = []
        self.use_clock = use_clock
        self.now_ns = 0

    def board(self, rx_id: str) -> BoardState:
        b = self.boards.get(rx_id)
        if b is None:
            b = self.boards[rx_id] = BoardState(rx_id)
        return b

    def feed(self, host_ns: int, rx_id: str, line: str):
        """Process one raw line. Returns the parsed record or None."""
        if rx_id == META:
            return None
        self.now_ns = max(self.now_ns, host_ns)
        b = self.board(rx_id)
        b.lines += 1
        b.last_ns = host_ns
        b.rate.add(host_ns)
        try:
            rec = parse_strict(line)
        except ProtoError:
            b.malformed += 1
            return None
        if rec is None:
            if line.strip():
                b.logs += 1
                b.last_log = line[:120]
            return None
        b.records[rec.type] += 1
        if isinstance(rec, WifiTx) and is_bogus_transmitter(rec.addr2):
            return None             # no real transmitter address (old firmware)
        self.activity.feed(rx_id, rec, host_ns)

        if isinstance(rec, Tick):
            b.clock.add(rec.t_us, host_ns)
        elif isinstance(rec, Channel):
            b.channel = rec.ch
        elif isinstance(rec, Counters):
            b.counters = rec.values
        elif isinstance(rec, Hello):
            b.hello = rec
        elif isinstance(rec, (Ack, Err)):
            b.replies.append(rec)
        elif isinstance(rec, Ssid):
            self.table.update(rec, host_ns)
        elif isinstance(rec, (IsmBins, Carrier)):
            self.spectrum.update(rec, host_ns)
        elif isinstance(rec, Encoder) and self.angle_source is not None:
            self.angle_source.feed(rx_id, rec, host_ns)

        if isinstance(rec, DETECTIONS):
            t_ns = self.event_ns(b, rec.t_us, host_ns)
            self.table.update(rec, t_ns)
            if self.detection_sinks:
                bearing = self.angle_source.bearing_at(t_ns) if self.angle_source else None
                for sink in self.detection_sinks:
                    sink(rx_id, rec, t_ns, bearing)
        return rec

    def event_ns(self, b: BoardState, t_us: int, host_ns: int) -> int:
        """Host time of a board event: clock-mapped when the fit is ready, else arrival time."""
        if self.use_clock and b.clock.ready:
            t = b.clock.to_host_ns(t_us)
            # Guard against a stale fit (e.g. right after a reboot): trust arrival if far off.
            if t is not None and abs(t - host_ns) < 2 * NS:
                return t
        return host_ns

    def expire(self, now_ns: int | None = None) -> int:
        return self.table.expire(self.now_ns if now_ns is None else now_ns)

    def type_counts(self) -> Counter:
        total = Counter()
        for b in self.boards.values():
            total.update(b.records)
        return total
