"""Records sent by the receivers and commands sent to them. Source of truth: docs/protocol.md.

`parse(line)` turns one line into a typed record, or None when the line is not a record
(bootloader / ESP-IDF log output, or a malformed record). `parse_strict(line)` does the same but
raises `ProtoError` for a line that starts like a record yet does not parse, so callers can count
those separately from log lines.
"""
from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Callable, Union

MAX_LINE = 255
ZERO_MAC = "00:00:00:00:00:00"
PHY_LETTERS = "bgnax"   # 11b, 11a/g, HT, VHT, HE
_MAC_RE = re.compile(r"^[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}$")


class ProtoError(ValueError):
    """A line that starts with a known record type but does not follow the protocol."""


# ---------------------------------------------------------------- records (common)


@dataclass(frozen=True, slots=True)
class Hello:
    t_us: int
    rx_id: str
    board: str
    fw_version: str
    mac: str
    type = "H"


@dataclass(frozen=True, slots=True)
class Tick:
    t_us: int
    type = "T"


@dataclass(frozen=True, slots=True)
class Ack:
    t_us: int
    command: str
    args: tuple[str, ...]
    type = "ACK"


@dataclass(frozen=True, slots=True)
class Err:
    t_us: int
    command: str
    reason: str
    type = "ERR"


@dataclass(frozen=True, slots=True)
class Counters:
    t_us: int
    values: dict  # key -> int (or str when the value is not an integer)
    type = "N"


# ---------------------------------------------------------------- R1 Wi-Fi


@dataclass(frozen=True, slots=True)
class WifiTx:
    t_us: int
    ch: int
    rssi_max: int
    rssi_mean: int
    n: int
    noise: int
    kinds: str
    addr2: str
    bssid: str
    nd: int | None = None       # data frames carrying payload (None: old 8-field record)
    dbytes: int | None = None   # their total length in bytes, MAC header to FCS
    phy: str = ""               # PHY formats seen, any of "bgnax"
    nc: int | None = None       # control frames naming this transmitter (BAR, BA, PS-Poll, RTS)
    type = "W"


@dataclass(frozen=True, slots=True)
class Ssid:
    t_us: int
    bssid: str
    ssid: str
    ssid_raw: bytes
    type = "S"


@dataclass(frozen=True, slots=True)
class Channel:
    t_us: int
    ch: int
    type = "K"


# ---------------------------------------------------------------- R2 BLE / 802.15.4


@dataclass(frozen=True, slots=True)
class BleAdv:
    t_us: int
    rssi: int
    addr: str
    addr_type: int
    adv_type: int
    company_id: int | None
    svc16: int | None
    name: str | None
    type = "B"


@dataclass(frozen=True, slots=True)
class Frame154:
    t_us: int
    ch: int
    rssi: int
    lqi: int
    pan: str
    src: str
    frame_type: str
    type = "Z"


# ---------------------------------------------------------------- R3/R4 cell and ISM


@dataclass(frozen=True, slots=True)
class Carrier:
    t_us: int
    f_khz: int
    bw_khz: int
    p_dbfs: float
    gain_idx: int
    clipped: bool
    type = "C"


@dataclass(frozen=True, slots=True)
class IsmBins:
    t_us: int
    f0_khz: int
    bin_khz: int
    n: int
    p_mean: bytes
    p_peak: bytes
    duty: bytes
    type = "E"


@dataclass(frozen=True, slots=True)
class Dwell:
    """One DWELL capture: power per time slice (dBFS, None = no data) and occupied 1 MHz bins."""
    t_us: int           # start of the capture
    f_khz: int
    bw_khz: int
    slice_ns: int
    pow: tuple          # dBFS per slice, float or None
    occ: int            # 1 MHz bins of [f - bw/2, f + bw/2) above the duty threshold
    clipped: int        # samples at ADC full scale
    type = "P"

    @property
    def slice_us(self) -> float:
        return self.slice_ns / 1000.0


@dataclass(frozen=True, slots=True)
class Burst:
    t_us: int
    f_khz: int
    rate: int
    gain_idx: int
    iq: bytes
    type = "R"


# ---------------------------------------------------------------- base and probing


@dataclass(frozen=True, slots=True)
class Encoder:
    t_us: int
    count: int
    index_count: int
    type = "A"


@dataclass(frozen=True, slots=True)
class Probe:
    t_us: int
    ch: int
    tx_start_us: int
    tx_end_us: int
    type = "X"


Record = Union[Hello, Tick, Ack, Err, Counters, WifiTx, Ssid, Channel, BleAdv, Frame154,
               Carrier, IsmBins, Dwell, Burst, Encoder, Probe]

# Records that carry a detection (something heard on the air).
DETECTIONS = (WifiTx, BleAdv, Frame154, Carrier, IsmBins)


# ---------------------------------------------------------------- field decoders


def _int(s: str) -> int:
    try:
        return int(s, 10)
    except ValueError:
        raise ProtoError(f"bad integer {s!r}") from None


def _float(s: str) -> float:
    try:
        return float(s)
    except ValueError:
        raise ProtoError(f"bad number {s!r}") from None


def _mac(s: str) -> str:
    if not _MAC_RE.match(s):
        raise ProtoError(f"bad MAC {s!r}")
    return s.lower()


def _hex(s: str) -> bytes:
    try:
        return bytes.fromhex(s)
    except ValueError:
        raise ProtoError(f"bad hex {s!r}") from None


def _text(s: str) -> str:
    return _hex(s).decode("utf-8", errors="replace")


def _hex16(s: str) -> int | None:
    if s == "":
        return None
    if len(s) != 4:
        raise ProtoError(f"bad 16-bit hex {s!r}")
    try:
        return int(s, 16)
    except ValueError:
        raise ProtoError(f"bad 16-bit hex {s!r}") from None


def _b64(s: str) -> bytes:
    try:
        return base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        raise ProtoError(f"bad base64 {s[:16]!r}") from None


def _counters(fields: list[str]) -> dict:
    out: dict = {}
    for f in fields:
        key, sep, val = f.partition("=")
        if not sep or not key:
            raise ProtoError(f"bad counter {f!r}")
        try:
            out[key] = int(val, 10)
        except ValueError:
            out[key] = val
    return out


# ---------------------------------------------------------------- per-type parsers
# Each takes (t_us, fields after t_us). `None` as field count means "variable" (checked inside).


def _p_hello(t, f):
    return Hello(t, f[0], f[1], f[2], _mac(f[3]))


def _p_ack(t, f):
    if len(f) < 1 or not f[0]:
        raise ProtoError("ACK without command")
    return Ack(t, f[0], tuple(f[1:]))


# W frame kinds, in display order: beacon, probe response, probe request, data, other management, control.
WIFI_KINDS = "BRQDMC"


def _p_wifi(t, f):
    if len(f) not in (8, 11, 12):
        raise ProtoError(f"W: expected 8, 11 or 12 fields after t_us, got {len(f)}")
    kinds = f[5]
    if not kinds or any(c not in WIFI_KINDS for c in kinds):
        raise ProtoError(f"bad kinds {kinds!r}")
    nd = dbytes = nc = None
    phy = ""
    if len(f) == 12:
        nc = _int(f[11])
    if len(f) >= 11:
        nd, dbytes, phy = _int(f[8]), _int(f[9]), f[10]
        if any(c not in PHY_LETTERS for c in phy):
            raise ProtoError(f"bad phy {phy!r}")
    return WifiTx(t, _int(f[0]), _int(f[1]), _int(f[2]), _int(f[3]), _int(f[4]), kinds,
                  _mac(f[6]), _mac(f[7]), nd, dbytes, phy, nc)


def _p_dwell(t, f):
    raw = _hex(f[3])
    if not raw:
        raise ProtoError("P: no slices")
    pw = tuple((b / 2 - 128) if b else None for b in raw)
    return Dwell(t, _int(f[0]), _int(f[1]), _int(f[2]), pw, _int(f[4]), _int(f[5]))


def _p_ssid(t, f):
    raw = _hex(f[1])
    return Ssid(t, _mac(f[0]), raw.decode("utf-8", errors="replace"), raw)


def _p_ble(t, f):
    return BleAdv(t, _int(f[0]), _mac(f[1]), _int(f[2]), _int(f[3]), _hex16(f[4]), _hex16(f[5]),
                  _text(f[6]) if f[6] else None)


def _p_carrier(t, f):
    return Carrier(t, _int(f[0]), _int(f[1]), _float(f[2]), _int(f[3]), _int(f[4]) != 0)


_PARSERS: dict[str, tuple[int | None, Callable]] = {
    "H": (4, _p_hello),
    "T": (0, lambda t, f: Tick(t)),
    "ACK": (None, _p_ack),
    "ERR": (2, lambda t, f: Err(t, f[0], f[1])),
    "N": (None, lambda t, f: Counters(t, _counters(f))),
    "W": (None, _p_wifi),
    "S": (2, _p_ssid),
    "K": (1, lambda t, f: Channel(t, _int(f[0]))),
    "B": (7, _p_ble),
    "Z": (6, lambda t, f: Frame154(t, _int(f[0]), _int(f[1]), _int(f[2]), f[3], f[4], f[5])),
    "C": (5, _p_carrier),
    "E": (6, lambda t, f: IsmBins(t, _int(f[0]), _int(f[1]), _int(f[2]), _hex(f[3]), _hex(f[4]),
                                  _hex(f[5]))),
    "P": (6, lambda t, f: _p_dwell(t, f)),
    "R": (4, lambda t, f: Burst(t, _int(f[0]), _int(f[1]), _int(f[2]), _b64(f[3]))),
    "A": (2, lambda t, f: Encoder(t, _int(f[0]), _int(f[1]))),
    "X": (3, lambda t, f: Probe(t, _int(f[0]), _int(f[1]), _int(f[2]))),
}

RECORD_TYPES = tuple(_PARSERS)


def parse_strict(line: str) -> Record | None:
    """Parse one line. None if it is not a record; ProtoError if it is a broken record."""
    line = line.rstrip("\r\n")
    kind, sep, rest = line.partition(",")
    spec = _PARSERS.get(kind)
    if spec is None or not sep:
        return None
    if len(line) > MAX_LINE:
        raise ProtoError("line too long")
    fields = rest.split(",")
    t_us = _int(fields[0])
    if t_us < 0:
        raise ProtoError("negative t_us")
    fields = fields[1:]
    count, fn = spec
    if count is not None and len(fields) != count:
        raise ProtoError(f"{kind}: expected {count} fields after t_us, got {len(fields)}")
    if kind == "N" and fields == [""]:
        fields = []
    return fn(t_us, fields)


def parse(line: str) -> Record | None:
    """Parse one line; None for anything that is not a valid record."""
    try:
        return parse_strict(line)
    except ProtoError:
        return None


# ---------------------------------------------------------------- commands and MAC helpers


def format_command(*args) -> str:
    """`format_command("HOP", 200, "ALL")` -> "HOP,200,ALL\\n"."""
    if not args:
        raise ValueError("empty command")
    parts = [str(a) for a in args]
    for p in parts:
        if any(c in p for c in ",\r\n"):
            raise ValueError(f"command field {p!r} contains a separator")
    line = ",".join(parts) + "\n"
    if len(line) > 127:  # firmware command buffer is 128 bytes including NUL
        raise ValueError("command too long")
    return line


def is_bogus_transmitter(mac: str) -> bool:
    """A transmitter address can never be group-addressed (bit 0x01 of the first octet) or all zero;
    such W records come from frames without a real addr2 (old firmware sent them)."""
    return mac == ZERO_MAC or bool(int(mac[:2], 16) & 0x01)


def is_hidden_ssid(ssid: str | None) -> bool:
    """Empty or all-NUL SSID: the AP hides its name."""
    return ssid is not None and not ssid.strip("\x00")


def is_locally_administered(mac: str) -> bool:
    """Bit 0x02 of the first octet: set on randomized (locally administered) MACs."""
    return bool(int(mac[:2], 16) & 0x02)
