"""Live table of detected emitters: Wi-Fi transmitters (per addr2 and channel) and BLE devices.

Times are host monotonic nanoseconds. The table is memory-bounded: at most `max_entries` entries,
evicting the least recently heard one, plus an SSID cache of `max_ssids` BSSIDs.
"""
from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass, field

from .proto import (WIFI_KINDS, ZERO_MAC, BleAdv, Ssid, WifiTx, is_bogus_transmitter, is_hidden_ssid,
                    is_locally_administered)

NS = 1_000_000_000

COMPANIES = {
    0x0006: "Microsoft",
    0x004C: "Apple",
    0x0075: "Samsung",
    0x0087: "Garmin",
    0x00E0: "Google",
    0x02E5: "Espressif",
    0x038F: "Xiaomi",
    0x0059: "Nordic",
    0x000F: "Broadcom",
    0x0157: "Huami",
    0x0171: "Amazon",
}

SVC16 = {
    0xFE2C: "Google Fast Pair",
    0xFD6F: "Exposure Notification",
    0xFEED: "Tile",
    0xFE9F: "Google",
    0xFEAA: "Eddystone",
    0x180F: "Battery",
    0x180D: "Heart Rate",
    0x1812: "HID",
    0xFD5A: "Samsung SmartTag",
    0xFE07: "Sonos",
}

AP, CLIENT, BLE = "Wi-Fi AP", "Wi-Fi client", "BLE device"


def wifi_freq_mhz(ch: int) -> int | None:
    if 1 <= ch <= 13:
        return 2407 + 5 * ch
    if ch == 14:
        return 2484
    if 32 <= ch <= 177:
        return 5000 + 5 * ch
    return None


def ble_label(name: str | None, company_id: int | None, svc16: int | None) -> str:
    parts = []
    if name:
        parts.append(name)
    elif company_id is not None:
        parts.append(COMPANIES.get(company_id, f"company 0x{company_id:04X}"))
    if svc16 is not None and svc16 in SVC16:
        parts.append(f"[{SVC16[svc16]}]")
    return " ".join(parts)


class _Rate:
    """Exponentially decaying event rate (events/s) with time constant `tau_s`."""

    __slots__ = ("value", "t_ns")

    def __init__(self):
        self.value = 0.0
        self.t_ns = 0

    def add(self, now_ns: int, n: float, tau_s: float) -> None:
        if self.t_ns:
            self.value *= math.exp(-max(0, now_ns - self.t_ns) / NS / tau_s)
        self.value += n / tau_s
        self.t_ns = now_ns

    def at(self, now_ns: int, tau_s: float) -> float:
        if not self.t_ns:
            return 0.0
        return self.value * math.exp(-max(0, now_ns - self.t_ns) / NS / tau_s)


@dataclass(slots=True)
class Emitter:
    addr: str
    first_ns: int
    last_ns: int
    rssi_last: int
    rssi_max: int
    rssi_ewma: float
    count: int = 0
    randomized: bool = False
    rate: _Rate = field(default_factory=_Rate)

    def _hear(self, now_ns: int, rssi: int, n: int, alpha: float, tau_s: float) -> None:
        self.last_ns = max(self.last_ns, now_ns)
        self.rssi_last = rssi
        self.rssi_max = max(self.rssi_max, rssi)
        self.rssi_ewma += alpha * (rssi - self.rssi_ewma)
        self.count += n
        self.rate.add(now_ns, n, tau_s)


@dataclass(slots=True)
class WifiEmitter(Emitter):
    ch: int = 0
    kinds: str = ""
    bssid: str = ZERO_MAC
    noise: int = 0

    @property
    def is_ap(self) -> bool:
        return "B" in self.kinds or "R" in self.kinds


@dataclass(slots=True)
class BleEmitter(Emitter):
    addr_type: int = 0
    adv_type: int = 0
    company_id: int | None = None
    svc16: int | None = None
    name: str | None = None

    @property
    def label(self) -> str:
        return ble_label(self.name, self.company_id, self.svc16)


@dataclass
class WifiRow:
    """One Wi-Fi transmitter for display: all its per-channel entries merged."""
    cls: str
    addr: str
    label: str
    ch: int  # channel with the strongest signal
    channels: list[int]
    freq_mhz: int | None
    bssid: str
    rssi_last: int
    rssi_max: int
    rssi_ewma: float
    count: int
    rate: float
    first_ns: int
    last_ns: int
    randomized: bool
    kinds: str


class EmitterTable:
    def __init__(self, age_s: float | None = 60.0, max_entries: int = 4000, max_ssids: int = 2000,
                 ewma_alpha: float = 0.2, rate_tau_s: float = 10.0):
        self.age_s = age_s
        self.max_entries = max_entries
        self.max_ssids = max_ssids
        self.alpha = ewma_alpha
        self.tau_s = rate_tau_s
        self.entries: OrderedDict[tuple, Emitter] = OrderedDict()  # least recently heard first
        self.ssids: OrderedDict[str, str] = OrderedDict()
        self.evicted = 0

    # ------------------------------------------------------------ updates

    def update(self, rec, now_ns: int) -> Emitter | None:
        if isinstance(rec, WifiTx):
            return self._wifi(rec, now_ns)
        if isinstance(rec, BleAdv):
            return self._ble(rec, now_ns)
        if isinstance(rec, Ssid):
            # Some APs alternate between their name and an empty / all-NUL one (e.g. in probe
            # responses): a hidden SSID never replaces a known name.
            old = self.ssids.get(rec.bssid)
            if not (is_hidden_ssid(rec.ssid) and old and not is_hidden_ssid(old)):
                self.ssids[rec.bssid] = rec.ssid
            self.ssids.move_to_end(rec.bssid)
            while len(self.ssids) > self.max_ssids:
                self.ssids.popitem(last=False)
        return None

    def _touch(self, key: tuple, e: Emitter) -> None:
        self.entries[key] = e
        self.entries.move_to_end(key)
        while len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)
            self.evicted += 1

    def _wifi(self, w: WifiTx, now_ns: int) -> WifiEmitter | None:
        if is_bogus_transmitter(w.addr2):
            return None
        key = ("wifi", w.addr2, w.ch)
        e = self.entries.get(key)
        if e is None:
            e = WifiEmitter(addr=w.addr2, first_ns=now_ns, last_ns=now_ns, rssi_last=w.rssi_max,
                            rssi_max=w.rssi_max, rssi_ewma=float(w.rssi_max),
                            randomized=is_locally_administered(w.addr2), ch=w.ch)
        e._hear(now_ns, w.rssi_max, w.n, self.alpha, self.tau_s)
        for k in w.kinds:
            if k not in e.kinds:
                e.kinds += k
        if w.bssid != ZERO_MAC:
            e.bssid = w.bssid
        e.noise = w.noise
        self._touch(key, e)
        return e

    def _ble(self, b: BleAdv, now_ns: int) -> BleEmitter:
        key = ("ble", b.addr)
        e = self.entries.get(key)
        if e is None:
            e = BleEmitter(addr=b.addr, first_ns=now_ns, last_ns=now_ns, rssi_last=b.rssi,
                           rssi_max=b.rssi, rssi_ewma=float(b.rssi),
                           randomized=b.addr_type in (1, 3), addr_type=b.addr_type)
        e._hear(now_ns, b.rssi, 1, self.alpha, self.tau_s)
        e.addr_type = b.addr_type
        e.randomized = b.addr_type in (1, 3)
        e.adv_type = b.adv_type
        # Scan responses often carry only the name; keep the last non-empty value of each field.
        if b.company_id is not None:
            e.company_id = b.company_id
        if b.svc16 is not None:
            e.svc16 = b.svc16
        if b.name:
            e.name = b.name
        self._touch(key, e)
        return e

    def expire(self, now_ns: int) -> int:
        """Drop entries not heard for `age_s`. Returns how many were dropped."""
        if self.age_s is None:
            return 0
        limit = now_ns - int(self.age_s * NS)
        n = 0
        # Entries are in least-recently-heard order (approximately, if times are mapped).
        while self.entries:
            key, e = next(iter(self.entries.items()))
            if e.last_ns >= limit:
                break
            del self.entries[key]
            n += 1
        return n

    # ------------------------------------------------------------ views

    def ssid_of(self, bssid: str) -> str | None:
        return self.ssids.get(bssid)

    def wifi_rows(self, now_ns: int) -> tuple[list[WifiRow], list[WifiRow]]:
        """(APs, clients), each sorted by max RSSI, strongest first."""
        by_addr: dict[str, list[WifiEmitter]] = {}
        for e in self.entries.values():
            if isinstance(e, WifiEmitter):
                by_addr.setdefault(e.addr, []).append(e)
        aps, clients = [], []
        for addr, es in by_addr.items():
            best = max(es, key=lambda e: (e.rssi_max, e.count))
            latest = max(es, key=lambda e: e.last_ns)
            kinds = "".join(sorted({k for e in es for k in e.kinds}, key=WIFI_KINDS.index))
            is_ap = "B" in kinds or "R" in kinds
            bssid = next((e.bssid for e in sorted(es, key=lambda e: -e.last_ns) if e.bssid != ZERO_MAC),
                         ZERO_MAC)
            if is_ap:
                ssid = self.ssids.get(addr)
                label = "(hidden)" if is_hidden_ssid(ssid) else (ssid or "")
            else:
                ssid = self.ssids.get(bssid) if bssid != ZERO_MAC else None
                if ssid and not is_hidden_ssid(ssid):
                    label = f"-> {ssid}"
                elif bssid != ZERO_MAC:
                    label = f"-> {bssid}"
                else:
                    label = "(probing)" if "Q" in kinds else ""
            row = WifiRow(
                cls=AP if is_ap else CLIENT, addr=addr, label=label, ch=best.ch,
                channels=sorted(e.ch for e in es), freq_mhz=wifi_freq_mhz(best.ch), bssid=bssid,
                rssi_last=latest.rssi_last, rssi_max=best.rssi_max, rssi_ewma=best.rssi_ewma,
                count=sum(e.count for e in es), rate=sum(e.rate.at(now_ns, self.tau_s) for e in es),
                first_ns=min(e.first_ns for e in es), last_ns=latest.last_ns,
                randomized=es[0].randomized, kinds=kinds)
            (aps if is_ap else clients).append(row)
        key = lambda r: (-r.rssi_max, r.addr)  # noqa: E731
        return sorted(aps, key=key), sorted(clients, key=key)

    def ble_rows(self) -> list[BleEmitter]:
        rows = [e for e in self.entries.values() if isinstance(e, BleEmitter)]
        return sorted(rows, key=lambda e: (-e.rssi_max, e.addr))

    def rate(self, e: Emitter, now_ns: int) -> float:
        return e.rate.at(now_ns, self.tau_s)

    def counts(self) -> dict[str, int]:
        aps, clients = self.wifi_rows(0)
        return {AP: len(aps), CLIENT: len(clients), BLE: len(self.ble_rows())}
