"""Auto-setup at start: find the strongest 2.4 GHz access point and fit the S3's ISM captures around it.

A nearby router dominates the 2.4 GHz band. With fixed capture centres it can sit on the split
between two captures (an artefact at the split, its channel cut in two) and off-centre in a capture
(its IQ image shows up as a false signal on the other side of the centre). So:
  - one capture is centred exactly on the router's channel: its image falls on itself,
  - the other captures cover the rest of 2400-2484 MHz with windows kept clear of the router's
    20 MHz channel where possible, each reporting at most +-18 MHz around its centre.
The plan is sent as ISMPLAN (docs/protocol.md) and written into the recording.
"""
from __future__ import annotations

import threading
import time

from .proto import Ssid, WifiTx, is_hidden_ssid, parse

BAND_LO, BAND_HI = 2400, 2484
OWN = 18           # MHz each capture reports either side of its centre (usable half span is 20)
CLEAR = 30         # a neighbouring capture's centre at least this far from the router: window edge at +-10 MHz
CH_HALF = 10       # half width of a 20 MHz Wi-Fi channel
MAX_PIECES = 4


def ch_centre(ch: int) -> int:
    return 2407 + 5 * ch


def strongest_ap(recs) -> dict | None:
    """Strongest 2.4 GHz beaconing transmitter. Its channel is the tuned channel where it is loudest:
    2.4 GHz channels overlap, so one AP is heard on several neighbouring tuned channels."""
    per: dict[str, dict[int, int]] = {}
    for r in recs:
        if isinstance(r, WifiTx) and 1 <= r.ch <= 13 and ("B" in r.kinds or "R" in r.kinds):
            chs = per.setdefault(r.addr2, {})
            chs[r.ch] = max(chs.get(r.ch, -127), r.rssi_max)
    best = None
    for addr, chs in per.items():
        ch = max(chs, key=lambda c: (chs[c], -abs(c - 6)))
        if best is None or chs[ch] > best["rssi"]:
            best = {"addr": addr, "ch": ch, "rssi": chs[ch]}
    return best


def plan_ism(ch: int | None) -> list[tuple[int, int, int]]:
    """(centre, lo, hi) MHz pieces covering 2400-2484 with one capture centred on channel `ch`.
    None: the firmware's default two-capture plan."""
    if ch is None:
        return []
    r = ch_centre(ch)
    pieces = [(r, max(BAND_LO, r - OWN), min(BAND_HI, r + OWN))]
    hi = pieces[0][1]                       # fill below the router piece, top down
    while hi > BAND_LO and len(pieces) < MAX_PIECES:
        need_lo = max(BAND_LO, hi - 2 * OWN)
        c = min((need_lo + hi) // 2, r - CLEAR)
        c = max(c, hi - OWN)                # must still reach up to `hi`
        lo = max(BAND_LO, c - OWN)
        pieces.insert(0, (c, lo, hi))
        hi = lo
    lo = pieces[-1][2]                      # fill above, bottom up
    while lo < BAND_HI and len(pieces) < MAX_PIECES:
        need_hi = min(BAND_HI, lo + 2 * OWN)
        c = max((lo + need_hi + 1) // 2, r + CLEAR)
        c = min(c, lo + OWN)
        hi = min(BAND_HI, c + OWN)
        pieces.append((c, lo, hi))
        lo = hi
    return pieces


def plan_args(pieces) -> list[str]:
    return [f"{c}:{lo}:{hi}" for c, lo, hi in pieces] if pieces else ["default"]


def collect_wifi(src, seconds: float) -> list:
    """W records from a running SerialSource for `seconds`, via its tap list (the lines still go to
    the queue and the recording as usual)."""
    got: list = []
    lock = threading.Lock()

    def tap(line: str) -> None:
        if line.startswith(("W,", "S,")):
            rec = parse(line)
            if rec is not None:
                with lock:
                    got.append(rec)

    src.taps.append(tap)
    try:
        time.sleep(seconds)
    finally:
        src.taps.remove(tap)
    return got


def run(sources: dict, send, warn=print, seconds: float = 4.5, restore_hop: bool = True) -> dict | None:
    """Hop the wifi board over 2.4 GHz briefly, find the router, send ISMPLAN to the cell boards.
    `send(src, cmd, *args)` sends and records. Returns what was found and planned."""
    wifi = sources.get("wifi")
    cells = [src for rx, src in sources.items() if rx.startswith("cell")]
    if wifi is None or not hasattr(wifi, "taps") or not cells:
        if cells and wifi is None:
            warn("auto-setup: no wifi board, ISM plan left as is")
        return None
    send(wifi, "AHOP", 100, 300, "24")
    recs = collect_wifi(wifi, seconds)
    if restore_hop:
        send(wifi, "AHOP", 100, 1000, "ALL")      # the board's boot default; options sent later still win
    ap = strongest_ap(recs)
    if ap:
        names = [r.ssid for r in recs if isinstance(r, Ssid) and r.bssid == ap["addr"] and not is_hidden_ssid(r.ssid)]
        ap["ssid"] = names[-1] if names else None
    pieces = plan_ism(ap["ch"] if ap else None)
    for src in cells:
        send(src, "ISMPLAN", *plan_args(pieces))
    if ap is None:
        warn("auto-setup: no 2.4 GHz access point heard, default ISM plan")
    return {"ap": ap, "plan": pieces}
