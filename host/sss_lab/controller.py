"""The task loop: rules propose short tasks for a board, the scheduler decides which run.

    rules propose ──> Scheduler.offer ──> start commands ... hold_s ... end commands ──> rule.finish
                         │ one task per board, cooldown per (rule, key), budget per board

Every task ends by putting its board back the way the start-up left it (Proposal.end), on its timer, or
when the program stops. Rules only read the live state; only the scheduler sends.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Protocol

NS = 1_000_000_000


@dataclass
class Proposal:
    rule: str
    board: str
    key: str                              # what it's about (a channel, a band piece): cooldowns are per key
    start: list[tuple]                    # commands, each (cmd, *args)
    end: list[tuple]                      # commands that undo `start`
    hold_s: float
    reason: str
    cooldown_s: float = 60.0
    collect: tuple[str, ...] = ()         # record types (line prefixes like "P,") the task keeps from its board


@dataclass
class Task:
    id: int
    p: Proposal
    start_ns: int
    end_ns: int
    lines: list = field(default_factory=list)    # (host_ns, rx_id, line) of the collected types
    result: str | None = None


@dataclass
class Decision:
    """One line of what the controller did (or would have done, dry run)."""
    t_ns: int
    what: str                             # start | end | skip | result
    rule: str
    board: str
    text: str


class Rule(Protocol):
    name: str

    def propose(self, now_ns: int, live, boards: set[str]) -> list[Proposal]: ...

    def finish(self, task: Task, now_ns: int, live) -> str | None: ...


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
            self.log(Decision(now_ns, "skip", p.rule, p.board, f"{p.key}: {why}"))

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
        cmds = "; ".join(",".join(str(x) for x in c) for c in p.start)
        self.log(Decision(now_ns, "start", p.rule, p.board, f"#{t.id} {p.reason} -> {cmds} for {p.hold_s:g} s"))
        return t

    def due(self, now_ns: int) -> list[Task]:
        return [t for t in self.active.values() if now_ns >= t.end_ns]

    def end(self, t: Task, now_ns: int, why: str = "done") -> None:
        if self.active.get(t.p.board) is not t:
            return
        del self.active[t.p.board]
        self._send_all(t.p.board, t.p.end)
        self.cool_until[(t.p.rule, t.p.key)] = now_ns + int(t.p.cooldown_s * NS)
        cmds = "; ".join(",".join(str(x) for x in c) for c in t.p.end)
        self.log(Decision(now_ns, "end", t.p.rule, t.p.board, f"#{t.id} {why} -> {cmds or 'nothing to undo'}"))


class Controller:
    """Runs the rules every `every_s` and keeps the scheduler's tasks moving. Feed it every board line
    (`on_line`) so tasks can collect what they asked for, and call `tick` often."""

    def __init__(self, rules: list, scheduler: Scheduler, every_s: float = 1.0):
        self.rules = {r.name: r for r in rules}
        self.sched = scheduler
        self.every_ns = int(every_s * NS)
        self.next_ns: int | None = None

    def on_line(self, host_ns: int, rx_id: str, line: str) -> None:
        t = self.sched.active.get(rx_id)
        if t is not None and t.p.collect and line.startswith(t.p.collect):
            t.lines.append((host_ns, rx_id, line))

    def boards(self, live) -> set[str]:
        return set(live.boards)

    def tick(self, now_ns: int, live) -> None:
        for t in self.sched.due(now_ns):
            self._finish(t, now_ns, live, "done")
        if self.next_ns is not None and now_ns < self.next_ns:
            return
        self.next_ns = now_ns + self.every_ns
        boards = self.boards(live)
        for rule in self.rules.values():
            for p in rule.propose(now_ns, live, boards):
                if p.board in boards:
                    self.sched.offer(p, now_ns)

    def _finish(self, t: Task, now_ns: int, live, why: str) -> None:
        self.sched.end(t, now_ns, why)
        rule = self.rules.get(t.p.rule)
        if rule is not None:
            t.result = rule.finish(t, now_ns, live)
            if t.result and self.sched.dry_run:
                t.result += " (dry run: the board wasn't moved)"
            if t.result:
                self.sched.log(Decision(now_ns, "result", t.p.rule, t.p.board, f"#{t.id} {t.result}"))

    def stop(self, now_ns: int, live) -> None:
        """End every running task (its board goes back to normal) before the program exits."""
        for t in list(self.sched.active.values()):
            self._finish(t, now_ns, live, "stopped")
