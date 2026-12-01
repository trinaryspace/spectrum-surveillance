"""The rules, bearing-aware. Each one reads the Context and proposes short tasks; the thresholds are first
guesses, meant to be tuned with `sss-lab eval <recording>`.

uplink-dwell  In one direction sector, a 5 MHz piece of the PCS uplink (1850-1915 MHz) is well above that
              sector's usual busy level. The watcher (cell-lo) dwells on it for at least 2 revolutions, so
              the beam crosses the phone at least once. Result: the dwell's power against bearing gives the
              phone's direction; only the captures taken while facing it are labelled call / data / idle.
wifi-cue      In one direction sector, a 2.4 GHz Wi-Fi channel is far busier than usual there. The Wi-Fi C5
              parks on that channel for at least a revolution. Result: the top transmitters on it, each with
              the direction it's loudest in (signal strength against bearing over the revolution).
"""
from __future__ import annotations

from collections import Counter

from sss.dwell import analyze
from sss.proto import Dwell, WifiTx, parse

from .bearing import ang_diff
from .controller import Context, Proposal, Task
from .sky import estimate

PCS_UPLINK = (1850, 1915)          # US bands 2 and 25: what the watcher scans by default
BEAM_DEG = 60.0                    # assumed -3 dB beamwidth of the log-periodic


def _two_s3s(boards: set[str]) -> bool:
    return sum(b.startswith("cell") for b in boards) >= 2


class UplinkDwell:
    name = "uplink-dwell"

    def __init__(self, board: str = "cell-lo", band: tuple[int, int] = PCS_UPLINK, block_mhz: int = 5,
                 bw_mhz: int = 20, hold_s: float = 20.0, revs: float = 2.0, cooldown_s: float = 60.0,
                 min_busy: float = 0.02, min_x: float = 3.0, require_two: bool = True, beam_deg: float = BEAM_DEG):
        self.board, self.band, self.block, self.bw = board, band, block_mhz, bw_mhz
        self.hold_s, self.revs, self.cooldown_s = hold_s, revs, cooldown_s
        self.min_busy, self.min_x, self.require_two, self.beam = min_busy, min_x, require_two, beam_deg

    def propose(self, now_ns: int, ctx: Context, boards: set[str]) -> list[Proposal]:
        # Only with two S3s: dwelling the only one would stop the whole scan (`require_two=False` for eval).
        if self.board not in boards or (self.require_two and not _two_s3s(boards)):
            return []
        lo0, hi0 = self.band
        ranges = [(lo, min(lo + self.block, hi0)) for lo in range(lo0, hi0, self.block)]
        hot = ctx.sky.hottest(ranges, now_ns, self.min_busy, self.min_x)
        if hot is None:
            return []
        s, lo, hi, x, busy, usual = hot
        b = ctx.sky.centre(s)
        half = self.bw / 2
        f = int(round(min(max((lo + hi) / 2, lo0 + half), hi0 - half)))
        hold = ctx.hold(self.hold_s, self.revs)
        return [Proposal(
            self.name, self.board, "pcs", start=[("DWELL", f, self.bw, int(-(-hold // 1)))], end=[("DWELL", "off")],
            hold_s=hold, cooldown_s=self.cooldown_s, collect=("P,",), bearing=b,
            reason=(f"PCS uplink {lo}-{hi} MHz toward {b:.0f} deg: {100 * busy:.1f}% busy, x{x:.1f} its usual "
                    f"{100 * usual:.1f}% there"))]

    def finish(self, task: Task, now_ns: int, ctx: Context) -> str | None:
        caps = []
        for t, rx, line, b, rev in task.lines:
            r = parse(line)
            if isinstance(r, Dwell):
                pw = [p for p in r.pow if p is not None]
                if pw:
                    caps.append((t, rx, line, b, max(pw), rev))
        if not caps:
            return "no dwell captures came back"
        f_mhz = parse(caps[0][2]).f_khz // 1000
        est = estimate((b, p, rev) for _, _, _, b, p, rev in caps) if ctx.rev_s() else None
        if est is not None and est.trusted:
            facing = [c for c in caps if abs(ang_diff(c[3], est.bearing)) <= self.beam / 2]
            where = f"phone {est.text()}; while facing it"
        else:
            facing = caps
            where = ("antenna not turning, no bearing from the dwell; all captures" if est is None
                     else f"{est.text()}; all captures")
        wins = analyze((t, rx, line) for t, rx, line, *_ in facing)
        if not wins:
            return f"{f_mhz} MHz: {where}: too few captures to label"
        labels = Counter(w.label for w in wins)
        top = labels.most_common(1)[0][0]
        parts = ", ".join(f"{k} {v}" for k, v in labels.most_common())
        return f"{f_mhz} MHz: {where}: {top} ({parts} of {len(wins)} windows)"


def wifi_ch_range(ch: int) -> tuple[int, int]:
    c = 2407 + 5 * ch
    return c - 10, c + 10


class WifiCue:
    name = "wifi-cue"

    def __init__(self, restore: tuple = ("AHOP", 100, 1000, "ALL"), board: str = "wifi", hold_s: float = 8.0,
                 revs: float = 1.0, cooldown_s: float = 45.0, min_busy: float = 0.30, min_x: float = 3.0,
                 top: int = 3, channels=range(1, 14)):
        self.restore, self.board, self.hold_s, self.revs = restore, board, hold_s, revs
        self.cooldown_s, self.min_busy, self.min_x, self.top = cooldown_s, min_busy, min_x, top
        self.ranges = {wifi_ch_range(ch): ch for ch in channels}

    def propose(self, now_ns: int, ctx: Context, boards: set[str]) -> list[Proposal]:
        if self.board not in boards:
            return []
        hot = ctx.sky.hottest(list(self.ranges), now_ns, self.min_busy, self.min_x, floor=0.05)
        if hot is None:
            return []
        s, lo, hi, x, busy, usual = hot
        ch, b = self.ranges[(lo, hi)], ctx.sky.centre(s)
        return [Proposal(
            self.name, self.board, f"ch{ch}", start=[("CH", ch)], end=[self.restore],
            hold_s=ctx.hold(self.hold_s, self.revs), cooldown_s=self.cooldown_s, collect=("W,",), bearing=b,
            reason=f"2.4 GHz channel {ch} toward {b:.0f} deg: {100 * busy:.0f}% busy, x{x:.1f} its usual there")]

    def finish(self, task: Task, now_ns: int, ctx: Context) -> str | None:
        ch = int(task.p.key[2:])
        frames: Counter = Counter()
        samples: dict[str, list] = {}
        for _, _, line, b, rev in task.lines:
            r = parse(line)
            if isinstance(r, WifiTx) and r.ch == ch:
                frames[r.addr2] += r.n
                samples.setdefault(r.addr2, []).append((b, r.rssi_max, rev))
        if not frames:
            return f"ch {ch}: nothing heard"
        secs = max(1e-3, (task.end_ns - task.start_ns) / 1e9)
        who = []
        for addr, n in frames.most_common(self.top):
            label, _ = ctx.live.act.label(addr)
            name = label if label and label != addr else addr
            e = estimate(samples[addr]) if ctx.rev_s() else None
            where = e.text() if e is not None else "antenna not turning"
            peak = max(s[1] for s in samples[addr])
            who.append(f"{name} ({addr}) {n / secs:.1f} frames/s, peak {peak} dBm, {where}")
        return f"ch {ch}: " + "; ".join(who)
