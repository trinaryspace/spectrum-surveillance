"""sss_lab: the experimental controller (scheduler guardrails, rules, CLI)."""
import argparse

import numpy as np

from sss.activity import F_HI_MHZ, F_LO_MHZ
from sss_lab.cli import build_parser, build_rules, restore_hop
from sss_lab.controller import Controller, Proposal, Scheduler
from sss_lab.rules import UplinkDwell, WifiCue

NS = 1_000_000_000


def sched(dry=False, budget=(6, 600.0)):
    sent, log = [], []
    s = Scheduler(lambda board, *c: sent.append((board,) + c), log.append, dry_run=dry, budget=budget)
    return s, sent, log


def prop(board="cell-lo", key="pcs", hold=10.0, cool=60.0):
    return Proposal("r", board, key, start=[("DWELL", 1880, 20, 10)], end=[("DWELL", "off")], hold_s=hold,
                    reason="test", cooldown_s=cool)


def test_one_task_per_board_then_end_restores_and_cools_down():
    s, sent, _ = sched()
    t = s.offer(prop(), 0)
    assert t is not None and s.offer(prop(key="other"), 1 * NS) is None      # board busy
    assert s.offer(prop(board="wifi", key="ch6"), 1 * NS) is not None        # another board is free
    assert s.due(9 * NS) == [] and s.due(10 * NS) == [t]
    s.end(t, 10 * NS)
    assert sent[-1] == ("cell-lo", "DWELL", "off")
    assert s.offer(prop(), 30 * NS) is None                                  # same key cooling down
    assert s.offer(prop(), 70 * NS) is not None


def test_budget_caps_tasks_per_board():
    s, _, log = sched(budget=(2, 600.0))
    for i in range(2):
        t = s.offer(prop(key=f"k{i}", cool=0), i * 20 * NS)
        s.end(t, i * 20 * NS + 10 * NS)
    assert s.offer(prop(key="k2"), 60 * NS) is None
    assert log[-1].what == "skip" and "budget" in log[-1].text
    assert s.offer(prop(key="k2"), 601 * NS) is not None                     # the window moved on


def test_dry_run_sends_nothing_but_logs():
    s, sent, log = sched(dry=True)
    t = s.offer(prop(), 0)
    s.end(t, 10 * NS)
    assert sent == [] and [d.what for d in log] == ["start", "end"]


class FakeAct:
    """The parts of sss.activity.Activity the uplink rule reads."""

    def __init__(self, busy: dict, base: float = 0.01, windows: int = 10):
        n = F_HI_MHZ - F_LO_MHZ
        self.duty = np.full(n, base)
        for (lo, hi), v in busy.items():
            self.duty[lo - F_LO_MHZ:hi - F_LO_MHZ] = v
        self.base_duty = np.full(n, base)
        self.hist_duty = [None] * windows

    def spec_window(self, now_ns):
        return self.duty, None, None

    def band(self, duty, lo, hi):
        sl = slice(lo - F_LO_MHZ, hi - F_LO_MHZ)
        return float(duty[sl].mean()), float(self.base_duty[sl].mean())

    def label(self, addr):
        return "Phone", False


class FakeLive:
    def __init__(self, act=None, events=None):
        self.act = act or FakeAct({})
        self.events = argparse.Namespace(open=events or {})
        self.boards = {}


def test_uplink_dwell_picks_the_hottest_piece_and_needs_two_s3s():
    live = FakeLive(FakeAct({(1875, 1880): 0.15, (1900, 1905): 0.05}))
    r = UplinkDwell()
    assert r.propose(0, live, {"cell-lo"}) == []                             # only one S3: no dwell
    (p,) = r.propose(0, live, {"cell-hi", "cell-lo"})
    assert p.board == "cell-lo" and p.start == [("DWELL", 1878, 20, 20)] and p.end == [("DWELL", "off")]
    # At the band edge the 20 MHz dwell is pulled inside the band.
    (p,) = r.propose(0, FakeLive(FakeAct({(1850, 1855): 0.2})), {"cell-hi", "cell-lo"})
    assert p.start[0][1] == 1860


def test_uplink_dwell_waits_for_baselines_and_ignores_quiet_bands():
    two = {"cell-hi", "cell-lo"}
    assert UplinkDwell().propose(0, FakeLive(FakeAct({(1875, 1880): 0.15}, windows=2)), two) == []
    assert UplinkDwell().propose(0, FakeLive(FakeAct({(1875, 1880): 0.015})), two) == []


def test_wifi_cue_parks_on_the_surging_channel_and_names_who_it_heard():
    ev = argparse.Namespace(kind="surge", key="ch6", peak=0.45)
    live = FakeLive(events={"surge:ch6": ev})
    r = WifiCue(hold_s=8)
    (p,) = r.propose(0, live, {"wifi"})
    assert p.start == [("CH", 6)] and p.end == [("AHOP", 100, 1000, "ALL")]
    s, sent, log = sched()
    ctl = Controller([r], s)
    ctl.tick(0, live_with_boards(live, "wifi"))
    assert sent == [("wifi", "CH", 6)]
    w = "W,{t},6,-40,-45,{n},-95,D,aa:bb:cc:dd:ee:ff,11:22:33:44:55:66"
    for i in range(4):
        ctl.on_line(i * NS, "wifi", w.format(t=i * 1_000_000, n=20))
    ctl.on_line(NS, "ble", w.format(t=0, n=999))                             # other boards aren't collected
    live.events.open = {}
    ctl.tick(8 * NS, live)
    assert sent[-1] == ("wifi", "AHOP", 100, 1000, "ALL")
    assert "ch 6: Phone (aa:bb:cc:dd:ee:ff) 10.0 frames/s, -40 dBm" in log[-1].text


def live_with_boards(live, *boards):
    live.boards = {b: None for b in boards}
    return live


def test_stop_puts_every_board_back():
    ev = argparse.Namespace(kind="surge", key="ch1", peak=0.4)
    live = live_with_boards(FakeLive(events={"surge:ch1": ev}), "wifi")
    s, sent, _ = sched()
    ctl = Controller([WifiCue(restore=("HOP", 200, "1:6:11"))], s)
    ctl.tick(0, live)
    ctl.stop(2 * NS, live)
    assert sent == [("wifi", "CH", 1), ("wifi", "HOP", 200, "1:6:11")] and not s.active


def test_restore_hop_follows_the_start_up_options():
    ns = lambda **kw: argparse.Namespace(**{"wifi_ch": None, "ahop": None, "hop": None, "channels": "ALL", **kw})  # noqa: E731
    assert restore_hop(ns()) == ("AHOP", 100, 1000, "ALL")
    assert restore_hop(ns(ahop="100:500", channels="24")) == ("AHOP", "100", "500", "24")
    assert restore_hop(ns(hop=200, channels="1:6:11")) == ("HOP", 200, "1:6:11")
    assert restore_hop(ns(wifi_ch=149)) is None


def test_cli_parses_serve_and_eval():
    p = build_parser()
    a = p.parse_args(["serve", "--dry-run", "--wifi-ch", "6"])
    assert a.dry_run and a.watch and a.rules == "uplink-dwell,wifi-cue"
    warned = []
    rules = build_rules(a, warn=warned.append)
    assert [r.name for r in rules] == ["uplink-dwell"] and warned               # --wifi-ch turns the cue off
    a = p.parse_args(["eval", "x.sss.zst", "--watcher", "cell-hi", "--rules", "uplink-dwell"])
    (r,) = build_rules(a)
    assert r.board == "cell-hi" and not r.require_two
