"""Synthetic boards producing realistic protocol lines, for tests and `sss monitor --fake`."""
from __future__ import annotations

import random


CH_24 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
CH_5 = [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140,
        144, 149, 153, 157, 161, 165]

_SSIDS = ["HomeNet", "NETGEAR42", "xfinitywifi", "Linksys_5G", "café wifi", "", "DIRECT-printer",
          "IoT,devices", "Guest", "TP-Link_A1B2"]
_BLE_KINDS = [  # (company_id, svc16, name)
    (0x004C, None, None), (0x004C, None, None), (0x0006, None, None), (0x0075, None, "Galaxy Buds"),
    (None, 0xFE2C, None), (None, 0xFD6F, None), (None, 0xFEED, None), (0x0087, None, "Forerunner"),
    (0x038F, None, "Mi Band"), (0x02E5, None, "ESP32"), (None, None, "LE-Bose"), (None, None, None),
]


def _mac(rng: random.Random, local: bool) -> str:
    b = [rng.randrange(256) for _ in range(6)]
    b[0] = (b[0] & 0xFC) | (0x02 if local else 0)
    return ":".join(f"{x:02x}" for x in b)


class FakeBoard:
    """A board with its own clock (offset and drift). Call `advance(dt_s)` to get the lines it
    emitted during that interval as (t_us, line) pairs, in time order."""

    def __init__(self, rx_id: str, seed: int = 1, drift_ppm: float = 20.0, boot_t_us: int = 3_000_000,
                 n_aps: int = 12, n_clients: int = 10, n_ble: int = 25, dwell_ms: int = 200,
                 channels: list[int] | None = None, log_lines: bool = True):
        self.rx_id = rx_id
        self.rng = random.Random(seed)
        self.mac = _mac(self.rng, False)
        self.drift = drift_ppm * 1e-6
        self.t_us = boot_t_us
        self._t_exact = float(boot_t_us)  # avoids rounding drift over many small advance() calls
        self.dwell_us = dwell_ms * 1000
        self.channels = channels or CH_24 + CH_5
        self.log_lines = log_lines
        self.lines = 0
        self._next = {"T": self.t_us, "H": self.t_us, "N": self.t_us + 5_000_000,
                      "hop": self.t_us, "agg": self.t_us + 50_000}
        self.ch_idx = -1
        self.ch = self.channels[0]
        self._pending: list[tuple[int, str]] = [(self.t_us, "ESP-ROM:esp32c5-20240415"),
                                                (self.t_us, "I (25) boot: ESP-IDF v5.5 2nd stage bootloader")]
        rng = self.rng
        self.aps = []
        for i in range(n_aps):
            ch = rng.choice(CH_24[:: 5] + [36, 44, 149, 157]) if i % 3 else rng.choice([1, 6, 11])
            self.aps.append(dict(addr=_mac(rng, i % 4 == 3), ssid=_SSIDS[i % len(_SSIDS)], ch=ch,
                                 rssi=rng.randint(-90, -40), last_s=-1e9))
        self.clients = []
        for _ in range(n_clients):
            ap = rng.choice(self.aps + [None, None])
            self.clients.append(dict(addr=_mac(rng, rng.random() < 0.7), ap=ap, rssi=rng.randint(-92, -50)))
        self.ble = []
        for _ in range(n_ble):
            cid, svc, name = rng.choice(_BLE_KINDS)
            self.ble.append(dict(addr=_mac(rng, rng.random() < 0.8), addr_type=rng.choice([0, 1, 1, 1]),
                                 cid=cid, svc=svc, name=name, rssi=rng.randint(-95, -45),
                                 period_us=rng.choice([100_000, 200_000, 500_000, 1_000_000]),
                                 next_us=self.t_us + rng.randrange(1_000_000)))
        self.counters = {"rx": 0, "qdrop": 0, "odrop": 0}

    # ------------------------------------------------------------ commands

    def command(self, line: str) -> None:
        """Handle one host command the way the firmware does."""
        argv = line.strip().split(",")
        name = argv[0]
        t = self.t_us
        if name == "PING":
            self._pending.append((t, ",".join(["ACK", str(t)] + argv)))
        elif name == "VER":
            self._pending.append((t, self._hello()))
        elif name == "STAT":
            self._pending.append((t, self._stat()))
        elif name == "CH" and self.rx_id == "wifi" and len(argv) == 2:
            self.channels = [int(argv[1])]
            self.ch_idx = -1
            self._next["hop"] = t
            self._pending.append((t, ",".join(["ACK", str(t)] + argv)))
        elif name == "HOP" and self.rx_id == "wifi" and len(argv) == 3:
            dwell, lst = int(argv[1]), argv[2]
            chans = {"ALL": CH_24 + CH_5, "24": CH_24, "5": CH_5}.get(lst)
            if chans is None:
                chans = [int(c) for c in lst.split(":") if c.isdigit()]
            if not chans or not 20 <= dwell <= 60000:
                self._pending.append((t, f"ERR,{t},HOP,list"))
                return
            self.channels, self.dwell_us, self.ch_idx = chans, dwell * 1000, -1
            self._next["hop"] = t
            self._pending.append((t, ",".join(["ACK", str(t)] + argv)))
        else:
            self._pending.append((t, f"ERR,{t},{name},unknown"))

    # ------------------------------------------------------------ line generation

    def _hello(self) -> str:
        board = "esp32c5" if self.rx_id == "wifi" else "esp32s3"
        return f"H,{self.t_us},{self.rx_id},{board},v0.1.0-fake,{self.mac}"

    def _stat(self) -> str:
        c = self.counters
        return (f"N,{self.t_us},lines={self.lines},odrop={c['odrop']},cmds=0,heap=180000,"
                f"rx={c['rx']},qdrop={c['qdrop']}")

    def advance(self, dt_s: float) -> list[tuple[int, str]]:
        self._t_exact += dt_s * 1e6 / (1 + self.drift)
        end = int(self._t_exact)
        out = self._pending
        self._pending = []
        nx = self._next
        while True:
            t = min(nx.values())
            if self.rx_id == "ble":
                t = min(t, min(d["next_us"] for d in self.ble) if self.ble else t)
            if t > end:
                break
            self.t_us = t
            if nx["T"] == t:
                out.append((t, f"T,{t}"))
                nx["T"] += 100_000
            elif nx["H"] == t:
                out.append((t, self._hello()))
                nx["H"] += 10_000_000
            elif nx["N"] == t:
                out.append((t, self._stat()))
                nx["N"] += 5_000_000
                if self.log_lines and self.rng.random() < 0.3:
                    out.append((t, f"W ({t // 1000}) wifi: fake log line, ignore me"))
            elif nx["hop"] == t:
                nx["hop"] += self.dwell_us
                if self.rx_id == "wifi":
                    self.ch_idx = (self.ch_idx + 1) % len(self.channels)
                    self.ch = self.channels[self.ch_idx]
                    out.append((t, f"K,{t},{self.ch}"))
            elif nx["agg"] == t:
                nx["agg"] += 50_000
                if self.rx_id == "wifi":
                    out.extend(self._wifi_window(t))
            else:
                for d in self.ble:
                    if d["next_us"] == t:
                        out.append((t, self._ble_adv(t, d)))
                        d["next_us"] += d["period_us"] + self.rng.randrange(10_000)
        self.t_us = end
        out.sort(key=lambda p: p[0])
        self.lines += len(out)
        return out

    def _wifi_window(self, t: int) -> list[tuple[int, str]]:
        rng, ch = self.rng, self.ch
        out = []
        for ap in self.aps:
            sep = abs(ap["ch"] - ch) if ch <= 14 and ap["ch"] <= 14 else (0 if ap["ch"] == ch else 99)
            if sep > 2 or rng.random() > 0.55:  # ~10 beacons/s, 50 ms windows
                continue
            rssi = ap["rssi"] - 8 * sep + rng.randint(-4, 3)
            kinds = "B" if rng.random() < 0.8 else rng.choice(["BD", "R", "D"])
            nd = 1 if "D" in kinds else 0
            db = rng.randint(80, 1500) * nd
            phy = rng.choice("bg") if ch <= 14 and "D" not in kinds else ("g" if "D" not in kinds else "n")
            out.append((t, f"W,{t},{ch},{rssi},{rssi - 2},1,-95,{kinds},{ap['addr']},{ap['addr']},"
                           f"{nd},{db},{phy}"))
            self.counters["rx"] += 1
            if "B" in kinds and t / 1e6 - ap["last_s"] > 30:
                ap["last_s"] = t / 1e6
                out.append((t, f"S,{t},{ap['addr']},{ap['ssid'].encode().hex()}"))
        for i, c in enumerate(self.clients):
            ap = c["ap"]
            busy = i == 0  # one client streams: many large frames whenever its channel is heard
            if ap is not None and ap["ch"] == ch and (busy or rng.random() < 0.3):
                n = rng.randint(20, 60) if busy else rng.randint(1, 6)
                nd = n if busy else rng.randint(0, n)          # the rest: Null / QoS Null
                db = sum(rng.randint(1200, 1560) if busy else rng.randint(60, 400) for _ in range(nd))
                rssi = c["rssi"] + rng.randint(-3, 3)
                out.append((t, f"W,{t},{ch},{rssi},{rssi - 3},{n},-95,D,{c['addr']},{ap['addr']},"
                               f"{nd},{db},{rng.choice(['n', 'x'])}"))
            elif rng.random() < 0.02:
                rssi = c["rssi"] + rng.randint(-3, 3)
                out.append((t, f"W,{t},{ch},{rssi},{rssi},1,-95,Q,{c['addr']},00:00:00:00:00:00,0,0,b"))
        return out

    def _ble_adv(self, t: int, d: dict) -> str:
        rssi = d["rssi"] + self.rng.randint(-5, 5)
        cid = f"{d['cid']:04x}" if d["cid"] is not None else ""
        svc = f"{d['svc']:04x}" if d["svc"] is not None else ""
        name = d["name"].encode().hex() if d["name"] else ""
        adv = 0 if d["name"] else 3
        return f"B,{t},{rssi},{d['addr']},{d['addr_type']},{adv},{cid},{svc},{name}"


def fake_session(duration_s: float, seed: int = 1, latency_us: tuple[float, float] = (150.0, 400.0),
                 start_host_ns: int = 10**12) -> list[tuple[int, str, str]]:
    """Deterministic `(host_ns, rx_id, line)` list from a fake wifi and ble board, as if recorded.

    Arrival latency per line: `latency_us[0]` + exponential with mean `latency_us[1]`, plus a rare
    20 ms stall, like a busy USB host."""
    base_us, mean_us = latency_us
    rng = random.Random(seed)
    boards = [FakeBoard("wifi", seed=seed, drift_ppm=25.0), FakeBoard("ble", seed=seed + 1, drift_ppm=-12.0)]
    out = []
    for b in boards:
        boot = b.t_us
        for t_us, line in b.advance(duration_s):
            true_ns = start_host_ns + int((t_us - boot) * 1000 * (1 + b.drift))
            lat_us = base_us + rng.expovariate(1 / mean_us) + (20_000 if rng.random() < 0.01 else 0)
            out.append((true_ns + int(lat_us * 1000), b.rx_id, line))
    out.sort(key=lambda p: p[0])
    return out
