"""sss_lab: the experimental bearing-aware controller."""
import argparse

import pytest

from sss.proto import Encoder, IsmBins, Tick, parse
from sss_lab.bearing import Clocks, EncoderBearing, FixedBearing, SimBearing, ang_diff, parse_source
from sss_lab.cli import build_parser, build_rules, restore_hop
from sss_lab.controller import Context, Controller, Proposal, Scheduler, Task
from sss_lab.rules import UplinkDwell, WifiCue
from sss_lab.sky import BearingMap, estimate

NS = 1_000_000_000


# ---------------------------------------------------------------- scheduler

def sched(dry=False, budget=(6, 600.0)):
    sent, log = [], []
    s = Scheduler(lambda board, *c: sent.append((board,) + c), log.append, dry_run=dry, budget=budget)
    return s, sent, log


def prop(board="cell-lo", key="pcs", hold=10.0, cool=60.0):
    return Proposal("r", board, key, start=[("DWELL", 1880, 20, 10)], end=[("DWELL", "off")], hold_s=hold,
                    reason="test", cooldown_s=cool, bearing=120.0)


def test_one_task_per_board_then_end_restores_and_cools_down():
    s, sent, log = sched()
    t = s.offer(prop(), 0)
    assert t is not None and s.offer(prop(key="other"), 1 * NS) is None
    assert s.offer(prop(board="wifi", key="ch6"), 1 * NS) is not None
    assert s.due(9 * NS) == [] and s.due(10 * NS) == [t]
    s.end(t, 10 * NS)
    assert sent[-1] == ("cell-lo", "DWELL", "off") and log[0].bearing == 120.0
    assert s.offer(prop(), 30 * NS) is None
    assert s.offer(prop(), 70 * NS) is not None


def test_budget_caps_tasks_per_board():
    s, _, log = sched(budget=(2, 600.0))
    for i in range(2):
        t = s.offer(prop(key=f"k{i}", cool=0), i * 20 * NS)
        s.end(t, i * 20 * NS + 10 * NS)
    assert s.offer(prop(key="k2"), 60 * NS) is None
    assert log[-1].what == "skip" and "budget" in log[-1].text
    assert s.offer(prop(key="k2"), 601 * NS) is not None


def test_dry_run_sends_nothing_but_logs():
    s, sent, log = sched(dry=True)
    s.end(s.offer(prop(), 0), 10 * NS)
    assert sent == [] and [d.what for d in log] == ["start", "end"]


# ---------------------------------------------------------------- bearing

def test_sim_and_fixed_bearing():
    b = SimBearing(6, offset_deg=90)            # 10 s per revolution
    b.feed("x", None, 0)
    assert b.bearing_at(0) == 90 and b.bearing_at(5 * NS) == pytest.approx(270) and b.rev_s() == 10
    assert b.bearing_at(10 * NS) == pytest.approx(90) and b.unwrapped_at(10 * NS) == pytest.approx(450)
    f = FixedBearing(370)
    assert f.bearing_at(123) == 10 and f.rev_s() is None


def test_encoder_interpolates_across_the_index_and_measures_speed():
    e = EncoderBearing(cpr=1000, north_deg=10)
    e.feed("base", Encoder(0, 900, 0), 0)                 # 324 deg + 10
    e.feed("base", Encoder(0, 100, 1), 1 * NS)            # next revolution, 36 deg + 10
    assert e.bearing_at(0) == pytest.approx(334)
    assert e.bearing_at(NS // 2) == pytest.approx(10)     # half way: 334 -> 406 = 370 = 10 deg
    assert e.rev_s() == pytest.approx(5.0)                # 72 deg/s
    assert e.bearing_at(NS + NS // 4) is not None and e.bearing_at(3 * NS) is None   # brief extrapolation only
    e.feed("cell-hi", Encoder(0, 0, 0), 2 * NS)           # other boards are ignored
    assert len(e.t) == 2


def test_parse_source():
    assert isinstance(parse_source("encoder"), EncoderBearing)
    assert parse_source("fixed:45").bearing_at(0) == 45
    assert parse_source("sim:6:30").rev_s() == 10
    with pytest.raises(ValueError):
        parse_source("compass")


def test_clocks_use_capture_time_from_heartbeats():
    c = Clocks()
    for i in range(5):                                    # board time t_us, arriving 3 ms late
        c.host_time("wifi", Tick(i * 100_000), 1_000 * NS + i * 100_000_000 + 3_000_000)
    rec = Tick(450_000)
    t = c.host_time("wifi", rec, 1_000 * NS + 450_000_000 + 40_000_000)     # this one arrived 40 ms late
    assert abs(t - (1_000 * NS + 450_000_000 + 3_000_000)) < 1_000_000


def test_ang_diff():
    assert ang_diff(10, 350) == 20 and ang_diff(350, 10) == -20


# ---------------------------------------------------------------- per-direction map and estimates

def test_estimate_finds_the_loud_direction():
    samples = [(b, -40 if abs(ang_diff(b, 120)) <= 20 else -60) for b in range(0, 360, 2)]
    e = estimate(samples)
    assert abs(ang_diff(e.bearing, 120)) < 6 and e.contrast_db == pytest.approx(20, abs=1) and e.trusted
    flat = estimate([(b, -50) for b in range(0, 360, 5)])
    assert not flat.trusted
    half = estimate([(b, -40) for b in range(0, 90, 5)])
    assert half.coverage == pytest.approx(0.25) and not half.trusted


def test_estimate_needs_revolutions_to_agree():
    loud = lambda b, at: -40 if abs(ang_diff(b, at)) <= 20 else -60  # noqa: E731
    same = [(b, loud(b, 120), rev) for rev in range(3) for b in range(0, 360, 5)]
    e = estimate(same)
    assert e.revs == 3 and e.agree == 1.0 and e.trusted
    # A level that changed over time: loud at 40 deg on one revolution, 160 and 280 on the others.
    moving = [(b, loud(b, at), rev) for rev, at in enumerate((40, 160, 280)) for b in range(0, 360, 5)]
    e = estimate(moving)
    assert e.revs == 3 and e.agree < 0.6 and not e.trusted and "revolutions agree" in e.text()


def e_record(f0_mhz, n, duty):
    return IsmBins(0, f0_mhz * 1000, 1000, n, bytes([100] * n), bytes([100] * n), bytes([int(duty * 255)] * n))


def run_map(m, bearing, seconds, phone_from=None, phone_deg=125, rec_every=0.05):
    """Feed PCS uplink E records as the antenna turns; a phone at phone_deg lights 1875-1880 MHz from
    `phone_from` seconds on, only while the beam faces it."""
    t = 0.0
    while t < seconds:
        ns = int(t * NS)
        b = bearing.bearing_at(ns)
        on = phone_from is not None and t >= phone_from and abs(ang_diff(b, phone_deg)) <= 30
        m.feed(e_record(1850, 25, 0.01), b, bearing.unwrapped_at(ns), ns, bearing.rev_s())
        m.feed(e_record(1875, 5, 0.25 if on else 0.01), b, bearing.unwrapped_at(ns), ns, bearing.rev_s())
        m.feed(e_record(1880, 35, 0.01), b, bearing.unwrapped_at(ns), ns, bearing.rev_s())
        t += rec_every
    m.tick(int(seconds * NS) + NS)


def test_bearing_map_compares_each_direction_with_its_own_usual():
    b = SimBearing(6)                                     # 10 s per revolution
    b.feed("x", None, 0)
    m = BearingMap()
    run_map(m, b, 90)                                     # 9 quiet revolutions: baselines
    assert m.hottest([(1875, 1880)], 90 * NS, 0.02, 3.0) is None
    m2 = BearingMap()
    run_map(m2, b, 100, phone_from=90)
    s, lo, hi, x, busy, usual = m2.hottest([(lo, lo + 5) for lo in range(1850, 1915, 5)], 100 * NS, 0.02, 3.0)
    assert (lo, hi) == (1875, 1880) and abs(ang_diff(m2.centre(s), 125)) <= 30 and x >= 3


class FakeLive:
    def __init__(self, boards=()):
        self.boards = {b: None for b in boards}
        self.act = argparse.Namespace(label=lambda addr: ("Phone", False))


def ctx_with(bearing, boards=()):
    return Context(FakeLive(boards), bearing)


def test_uplink_dwell_points_at_the_phone_and_holds_two_revolutions():
    b = SimBearing(6)
    b.feed("x", None, 0)
    ctx = ctx_with(b)
    run_map(ctx.sky, b, 100, phone_from=90)
    r = UplinkDwell()
    assert r.propose(100 * NS, ctx, {"cell-lo"}) == []                    # one S3: no dwell
    (p,) = r.propose(100 * NS, ctx, {"cell-hi", "cell-lo"})
    assert p.board == "cell-lo" and p.start[0][:3] == ("DWELL", 1878, 20) and p.end == [("DWELL", "off")]
    assert p.hold_s == 20 and abs(ang_diff(p.bearing, 125)) <= 30
    ctx.bearing = SimBearing(2)                                            # 30 s per revolution
    assert ctx.hold(20, 2) == 60 and ctx_with(FixedBearing(0)).hold(20, 2) == 20


def p_line(t_us, dbfs):
    v = int(round(2 * (dbfs + 128)))
    return f"P,{t_us},1878000,20000,25000,{bytes([v] * 16).hex()},3,0"


def test_uplink_dwell_result_gives_the_phone_bearing_and_labels_only_facing_captures():
    assert parse(p_line(0, -40)) is not None
    b = SimBearing(6)
    b.feed("x", None, 0)
    ctx = ctx_with(b)
    task = Task(1, Proposal("uplink-dwell", "cell-lo", "pcs", [], [], 20.0, "t"), 0, 20 * NS)
    for i in range(20 * 200):                                              # 200 captures/s for 20 s
        t = i * NS // 200
        bb = b.bearing_at(t)
        level = -40 if abs(ang_diff(bb, 200)) <= 25 else -70
        task.lines.append((t, "cell-lo", p_line(t // 1000, level), bb, int(b.unwrapped_at(t) // 360)))
    res = UplinkDwell().finish(task, 20 * NS, ctx)
    assert "toward" in res and "while facing it" in res
    deg = float(res.split("toward ")[1].split(" deg")[0])
    assert abs(ang_diff(deg, 200)) < 10


def test_wifi_cue_reports_each_transmitter_with_its_bearing():
    b = SimBearing(6)
    b.feed("x", None, 0)
    ctx = ctx_with(b, ["wifi"])
    task = Task(1, Proposal("wifi-cue", "wifi", "ch6", [("CH", 6)], [("AHOP", 100, 1000, "ALL")], 10.0, "t"),
                0, 10 * NS)
    w = "W,{t},6,{r},-45,5,-95,D,aa:bb:cc:dd:ee:ff,11:22:33:44:55:66"
    for i in range(200):                                                   # every 50 ms for one revolution
        t = i * NS // 20
        bb = b.bearing_at(t)
        task.lines.append((t, "wifi", w.format(t=t // 1000, r=-35 if abs(ang_diff(bb, 300)) <= 20 else -60), bb, 0))
    res = WifiCue().finish(task, 10 * NS, ctx)
    assert res.startswith("ch 6: Phone (aa:bb:cc:dd:ee:ff) 100.0 frames/s, peak -35 dBm, toward")
    deg = float(res.split("toward ")[1].split(" deg")[0])
    assert abs(ang_diff(deg, 300)) < 10


def test_controller_decides_nothing_without_a_bearing_and_tags_lines():
    s, sent, log = sched()
    e = EncoderBearing(cpr=1000)
    ctl = Controller([WifiCue()], s, ctx_with(e, ["wifi", "base"]))
    ctl.tick(0)
    assert log == [] and not ctl.had_bearing
    ctl.on_line(NS, "base", "A,1000000,0,0")
    ctl.on_line(NS + NS // 10, "base", "A,1100000,100,0")
    ctl.tick(NS + NS // 10)
    assert ctl.had_bearing and log[0].what == "info" and "encoder" in log[0].text
    ctl.on_line(NS + NS // 10, "wifi", "W,1100000,6,-40,-45,5,-95,D,aa:bb:cc:dd:ee:ff,11:22:33:44:55:66")
    assert ctl.ctx.profiles.d["aa:bb:cc:dd:ee:ff"][0][1:] == (pytest.approx(36), -40, 0)


def test_stop_puts_every_board_back():
    s, sent, _ = sched()
    ctl = Controller([], s, ctx_with(FixedBearing(0), ["wifi"]))
    s.offer(Proposal("wifi-cue", "wifi", "ch1", [("CH", 1)], [("HOP", 200, "1:6:11")], 30.0, "t"), 0)
    ctl.stop(2 * NS)
    assert sent == [("wifi", "CH", 1), ("wifi", "HOP", 200, "1:6:11")] and not s.active


# ---------------------------------------------------------------- CLI

def test_restore_hop_follows_the_start_up_options():
    ns = lambda **kw: argparse.Namespace(**{"wifi_ch": None, "ahop": None, "hop": None, "channels": "ALL", **kw})  # noqa: E731
    assert restore_hop(ns()) == ("AHOP", 100, 1000, "ALL")
    assert restore_hop(ns(ahop="100:500", channels="24")) == ("AHOP", "100", "500", "24")
    assert restore_hop(ns(hop=200, channels="1:6:11")) == ("HOP", 200, "1:6:11")
    assert restore_hop(ns(wifi_ch=149)) is None


def test_cli_parses_serve_and_eval():
    p = build_parser()
    a = p.parse_args(["serve", "--dry-run", "--wifi-ch", "6", "--bearing", "fixed:90"])
    assert a.dry_run and a.watch and a.bearing == "fixed:90" and a.rules == "uplink-dwell,wifi-cue"
    warned = []
    rules = build_rules(a, warn=warned.append)
    assert [r.name for r in rules] == ["uplink-dwell"] and warned
    a = p.parse_args(["eval", "x.sss.zst", "--watcher", "cell-hi", "--rules", "uplink-dwell", "--bearing", "sim:6"])
    (r,) = build_rules(a)
    assert r.board == "cell-hi" and not r.require_two and a.bearing == "sim:6"


def test_sparse_records_are_cross_checked_between_even_and_odd_revolutions():
    loud = lambda b, at: -40 if abs(ang_diff(b, at)) <= 20 else -60  # noqa: E731
    # A hopping board: 3 records per revolution, at different bearings each time, over 24 revolutions.
    steady = [(((rev * 37 + k * 120) % 360), None, rev) for rev in range(24) for k in range(3)]
    e = estimate([(b, loud(b, 200), rev) for b, _, rev in steady])
    assert e.check == "halves" and e.agree == 1 and e.trusted
    # The same sparse sampling of a level that jumps around over time: the halves disagree.
    jumpy = [(b, loud(b, 40 if rev % 2 else 220), rev) for b, _, rev in steady]
    e = estimate(jumpy)
    assert e.check == "halves" and not e.trusted and "disagree" in e.text()
    # Two revolutions with only a handful of records: can't cross-check, so not trusted.
    few = estimate([(0, -40, 0), (90, -60, 0), (180, -60, 1), (270, -60, 1)])
    assert few.check == "none" and not few.trusted
