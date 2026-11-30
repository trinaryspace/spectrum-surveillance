"""The rules. Each one reads the live state (sss.live.LiveState) and proposes short tasks; the thresholds
are first guesses, meant to be tuned with `sss-lab eval <recording>`.

uplink-dwell  The PCS uplink watcher (cell-lo) sees one 5 MHz piece of 1850-1915 MHz well above its usual
              busy level: dwell there 20 s, then label the dwell call / data / idle with sss.dwell.
wifi-cue      The S3 sees a 2.4 GHz channel surge (the dashboard's surge event): park the Wi-Fi C5 on that
              channel 8 s to name who is transmitting, then put its hopping back.
"""
from __future__ import annotations

from collections import Counter

from sss.dwell import analyze
from sss.live import MIN_BASE_WINDOWS
from sss.proto import WifiTx, parse

from .controller import Proposal, Task

PCS_UPLINK = (1850, 1915)          # US bands 2 and 25: what the watcher scans by default


class UplinkDwell:
    name = "uplink-dwell"

    def __init__(self, board: str = "cell-lo", band: tuple[int, int] = PCS_UPLINK, block_mhz: int = 5,
                 bw_mhz: int = 20, hold_s: float = 20.0, cooldown_s: float = 60.0, min_busy: float = 0.02,
                 min_x: float = 3.0, base_floor: float = 0.005, min_windows: int = MIN_BASE_WINDOWS,
                 require_two: bool = True):
        self.board, self.band, self.block, self.require_two = board, band, block_mhz, require_two
        self.bw, self.hold_s, self.cooldown_s = bw_mhz, hold_s, cooldown_s
        self.min_busy, self.min_x, self.base_floor, self.min_windows = min_busy, min_x, base_floor, min_windows

    def hottest(self, now_ns: int, live) -> tuple[int, int, float, float, float] | None:
        """(lo, hi, x, busy, base) of the piece of the band furthest above its own baseline, if any is
        above both thresholds."""
        act = live.act
        if act.base_duty is None or len(act.hist_duty) < self.min_windows:
            return None                    # baselines not trusted yet (first ~30 s)
        w = act.spec_window(now_ns)
        if w is None:
            return None
        best = None
        lo0, hi0 = self.band
        for lo in range(lo0, hi0, self.block):
            hi = min(lo + self.block, hi0)
            busy, base = act.band(w[0], lo, hi)
            if busy is None or base is None:
                continue
            x = busy / max(base, self.base_floor)
            if busy >= self.min_busy and x >= self.min_x and (best is None or x > best[2]):
                best = (lo, hi, x, busy, base)
        return best

    def propose(self, now_ns: int, live, boards: set[str]) -> list[Proposal]:
        # Only with two S3s: dwelling the only one would stop the whole scan (`require_two=False` for eval).
        if self.board not in boards or (self.require_two and sum(b.startswith("cell") for b in boards) < 2):
            return []
        hot = self.hottest(now_ns, live)
        if hot is None:
            return []
        lo, hi, x, busy, base = hot
        half = self.bw / 2
        f = int(round(min(max((lo + hi) / 2, self.band[0] + half), self.band[1] - half)))
        return [Proposal(
            self.name, self.board, "pcs", start=[("DWELL", f, self.bw, int(self.hold_s))], end=[("DWELL", "off")],
            hold_s=self.hold_s, cooldown_s=self.cooldown_s, collect=("P,",),
            reason=f"PCS uplink {lo}-{hi} MHz {100 * busy:.1f}% busy, x{x:.1f} its usual {100 * base:.1f}%")]

    def finish(self, task: Task, now_ns: int, live) -> str | None:
        wins = analyze(task.lines)
        if not wins:
            return "no dwell captures came back"
        labels = Counter(w.label for w in wins)
        top, n = labels.most_common(1)[0]
        parts = ", ".join(f"{k} {v}" for k, v in labels.most_common())
        return f"{wins[0].f_khz // 1000} MHz: {top} ({parts} of {len(wins)} windows of 2 s)"


class WifiCue:
    name = "wifi-cue"

    def __init__(self, restore: tuple = ("AHOP", 100, 1000, "ALL"), board: str = "wifi", hold_s: float = 8.0,
                 cooldown_s: float = 45.0, top: int = 3):
        self.restore, self.board, self.hold_s, self.cooldown_s, self.top = restore, board, hold_s, cooldown_s, top

    def propose(self, now_ns: int, live, boards: set[str]) -> list[Proposal]:
        if self.board not in boards:
            return []
        surges = [e for e in live.events.open.values() if e.kind == "surge" and e.key.startswith("ch")]
        if not surges:
            return []
        e = max(surges, key=lambda e: e.peak or 0.0)
        ch = int(e.key[2:])
        return [Proposal(
            self.name, self.board, f"ch{ch}", start=[("CH", ch)], end=[self.restore], hold_s=self.hold_s,
            cooldown_s=self.cooldown_s, collect=("W,",),
            reason=f"S3 sees 2.4 GHz channel {ch} surge ({100 * (e.peak or 0):.0f}% busy)")]

    def finish(self, task: Task, now_ns: int, live) -> str | None:
        ch = int(task.p.key[2:])
        frames: Counter = Counter()
        rssi: dict[str, int] = {}
        for _, _, line in task.lines:
            r = parse(line)
            if isinstance(r, WifiTx) and r.ch == ch:
                frames[r.addr2] += r.n
                rssi[r.addr2] = max(rssi.get(r.addr2, -127), r.rssi_max)
        if not frames:
            return f"ch {ch}: nothing heard"
        secs = max(1e-3, (task.end_ns - task.start_ns) / 1e9)
        who = []
        for addr, n in frames.most_common(self.top):
            label, _ = live.act.label(addr)
            name = label if label and label != addr else addr
            who.append(f"{name} ({addr}) {n / secs:.1f} frames/s, {rssi[addr]} dBm")
        return f"ch {ch}: " + "; ".join(who)
