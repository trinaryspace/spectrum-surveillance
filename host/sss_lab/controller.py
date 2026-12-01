"""The task loop, bearing-aware throughout.

    board line ──> capture time (Clocks) ──> bearing then ──> BearingMap (S3 busy per direction)
                                                         └──> Profiles (Wi-Fi / BLE level vs bearing)
                                                         └──> the running task's records, with bearing
    once a second: rules read the Context ──> proposals ──> Scheduler ──> start ... hold ... undo ──> result

Rules propose short tasks (a board, start commands, a hold, undo commands, the direction it's about);
the scheduler allows one task per board, a cooldown per (rule, key), a budget per board, and always puts
the board back (on its timer or when the program stops). Rules only read; only the scheduler sends.
Nothing runs without a bearing.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Protocol

from sss.proto import BleAdv, IsmBins, WifiTx, parse

from .bearing import BearingSource, Clocks
from .sky import BearingMap, Profiles

NS = 1_000_000_000


@dataclass
class Context:
    """Everything a rule may read."""
    live: object                          # sss.live.LiveState (boards, events, baselines)
    bearing: BearingSource
    sky: BearingMap = field(default_factory=BearingMap)
    profiles: Profiles = field(default_factory=Profiles)
    clocks: Clocks = field(default_factory=Clocks)

    def rev_s(self) -> float | None:
        return self.bearing.rev_s()

    def hold(self, hold_s: float, revs: float, max_s: float = 120.0) -> float:
        """At least `revs` revolutions, so the beam crosses every direction during the task."""
        r = self.rev_s()
        return min(max_s, hold_s if r is None else max(hold_s, revs * r))


@dataclass
class Proposal:
    rule: str
    board: str
    key: str                              # what it's about (a channel, a band): cooldowns are per key
    start: list[tuple]                    # commands, each (cmd, *args)
    end: list[tuple]                      # commands that undo `start`
    hold_s: float
    reason: str
    bearing: float | None = None          # the direction the trigger came from
    cooldown_s: float = 60.0
    collect: tuple[str, ...] = ()         # record types (line prefixes like "P,") the task keeps from its board


@dataclass
class Task:
    id: int
    p: Proposal
    start_ns: int
    end_ns: int
    lines: list = field(default_factory=list)    # (capture_ns, rx_id, line, bearing, revolution) of the collected types
    result: str | None = None


@dataclass
class Decision:
    """One line of what the controller did (or would have done, dry run)."""
    t_ns: int
    what: str                             # start | end | skip | result | info
    rule: str
    board: str
    text: str
    bearing: float | None = None


class Rule(Protocol):
    name: str

    def propose(self, now_ns: int, ctx: Context, boards: set[str]) -> list[Proposal]: ...

    def finish(self, task: Task, now_ns: int, ctx: Context) -> str | None: ...


def _cmds(cmds: list[tuple]) -> str:
    return "; ".join(",".join(str(x) for x in c) for c in cmds)


class Scheduler:
    """Guardrails: one task per board, a cooldown per (rule, key) after a task ends, at most `budget[0]`
    tasks per board in `budget[1]` seconds. `send(board, cmd, *args)` is skipped in a dry run."""

    def __init__(self, send: Callable, log: Callable[[Decision], None], dry_run: bool = False,
                 budget: tuple[int, float] = (6, 600.0)):
        self.send, self.log, self.dry_run = send, log, dry_run
        self.budget_n, self.budget_ns = budget[0], int(budget[1] * NS)
        self.active: dict[str, Task] = {}
        self.cool_until: dict[tuple[str, str], int] = {}
        self.started: dict[str, deque] = {}
        self.next_id = 1
        self.skipped: dict[tuple[str, str, str], int] = {}   # last time a reason was logged, to keep the log short

    def _send_all(self, board: str, cmds: list[tuple]) -> None:
        if self.dry_run:
            return
        for c in cmds:
            self.send(board, *c)

    def _skip(self, p: Proposal, now_ns: int, why: str) -> None:
        k = (p.rule, p.key, why)
        if now_ns - self.skipped.get(k, -10 ** 18) >= 30 * NS:
            self.skipped[k] = now_ns
            self.log(Decision(now_ns, "skip", p.rule, p.board, f"{p.key}: {why}", p.bearing))

    def offer(self, p: Proposal, now_ns: int) -> Task | None:
        if p.board in self.active:
            return None                    # busy: the common case, not worth a log line
        if now_ns < self.cool_until.get((p.rule, p.key), 0):
            return None
        recent = self.started.setdefault(p.board, deque())
        while recent and now_ns - recent[0] > self.budget_ns:
            recent.popleft()
        if len(recent) >= self.budget_n:
            self._skip(p, now_ns, f"budget used ({self.budget_n} tasks in {self.budget_ns // NS} s)")
            return None
        t = Task(self.next_id, p, now_ns, now_ns + int(p.hold_s * NS))
        self.next_id += 1
        recent.append(now_ns)
        self.active[p.board] = t
        self._send_all(p.board, p.start)
        self.log(Decision(now_ns, "start", p.rule, p.board,
                          f"#{t.id} {p.reason} -> {_cmds(p.start)} for {p.hold_s:.0f} s", p.bearing))
        return t

    def due(self, now_ns: int) -> list[Task]:
        return [t for t in self.active.values() if now_ns >= t.end_ns]

    def end(self, t: Task, now_ns: int, why: str = "done") -> None:
        if self.active.get(t.p.board) is not t:
            return
        del self.active[t.p.board]
        self._send_all(t.p.board, t.p.end)
        self.cool_until[(t.p.rule, t.p.key)] = now_ns + int(t.p.cooldown_s * NS)
        self.log(Decision(now_ns, "end", t.p.rule, t.p.board,
                          f"#{t.id} {why} -> {_cmds(t.p.end) or 'nothing to undo'}", t.p.bearing))


class Controller:
    """Feed it every board line (`on_line`) and call `tick` often."""

    def __init__(self, rules: list, scheduler: Scheduler, ctx: Context, every_s: float = 1.0):
        self.rules = {r.name: r for r in rules}
        self.sched = scheduler
        self.ctx = ctx
        self.every_ns = int(every_s * NS)
        self.next_ns: int | None = None
        self.had_bearing = False
        self.lines_without_bearing = 0

    def on_line(self, host_ns: int, rx_id: str, line: str) -> None:
        rec = parse(line)
        if rec is None:
            return
        ctx = self.ctx
        t = ctx.clocks.host_time(rx_id, rec, host_ns)
        ctx.bearing.feed(rx_id, rec, t)
        b = ctx.bearing.bearing_at(t)
        if b is None:
            self.lines_without_bearing += 1
            return
        u = ctx.bearing.unwrapped_at(t)
        rev = int(u // 360) if u is not None and ctx.bearing.rev_s() else None
        if isinstance(rec, IsmBins):
            ctx.sky.feed(rec, b, u, t, ctx.bearing.rev_s())
        elif isinstance(rec, WifiTx):
            ctx.profiles.add(rec.addr2, rec.rssi_max, b, t, "wifi", rev)
        elif isinstance(rec, BleAdv):
            ctx.profiles.add(rec.addr, rec.rssi, b, t, "ble", rev)
        task = self.sched.active.get(rx_id)
        if task is not None and task.p.collect and line.startswith(task.p.collect):
            task.lines.append((t, rx_id, line, b, rev))

    def tick(self, now_ns: int) -> None:
        live = self.ctx.live
        for t in self.sched.due(now_ns):
            self._finish(t, now_ns, "done")
        if self.next_ns is not None and now_ns < self.next_ns:
            return
        self.next_ns = now_ns + self.every_ns
        self.ctx.sky.tick(now_ns)
        b = self.ctx.bearing.bearing_at(now_ns)
        if b is None:
            return                         # nothing is decided without knowing where the antenna points
        if not self.had_bearing:
            self.had_bearing = True
            r = self.ctx.rev_s()
            self.sched.log(Decision(now_ns, "info", "bearing", "-",
                                    f"{self.ctx.bearing.describe()}; "
                                    + (f"{r:.1f} s per revolution" if r else "not turning"), b))
        boards = set(live.boards)
        for rule in self.rules.values():
            for p in rule.propose(now_ns, self.ctx, boards):
                if p.board in boards:
                    self.sched.offer(p, now_ns)

    def _finish(self, t: Task, now_ns: int, why: str) -> None:
        self.sched.end(t, now_ns, why)
        rule = self.rules.get(t.p.rule)
        if rule is not None:
            t.result = rule.finish(t, now_ns, self.ctx)
            if t.result and self.sched.dry_run:
                t.result += " (dry run: the board wasn't moved)"
            if t.result:
                self.sched.log(Decision(now_ns, "result", t.p.rule, t.p.board, f"#{t.id} {t.result}", t.p.bearing))

    def stop(self, now_ns: int) -> None:
        """End every running task (its board goes back to normal) before the program exits."""
        for t in list(self.sched.active.values()):
            self._finish(t, now_ns, "stopped")

    def bearing_table(self, n: int = 12) -> list[str]:
        """The busiest transmitters with the direction they're loudest in."""
        live, prof = self.ctx.live, self.ctx.profiles
        out = []
        for addr, cnt in prof.busiest(n):
            e = prof.estimate(addr)
            if e is None:
                continue
            kind = prof.kind.get(addr, "?")
            label = ""
            if kind == "wifi" and hasattr(live, "act"):
                lab, _ = live.act.label(addr)
                label = "" if lab == addr else f" {lab}"
            out.append(f"{kind:<4} {addr}{label}: peak {e.peak_db:.0f} dBm, {e.text()} [{cnt} records]")
        return out
