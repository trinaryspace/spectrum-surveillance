import pytest

from sss.activity import Activity
from sss.proto import ProtoError, parse, parse_strict
from sss.timeline import format_row, timeline

NS = 1_000_000_000
MS = 1_000_000
AP = "28:94:01:0f:18:32"
CLI = "3c:22:fb:00:00:01"


def test_w_record_8_and_11_fields():
    old = parse(f"W,1,6,-41,-45,3,-96,BD,{AP},{AP}")
    assert old.nd is None and old.dbytes is None and old.phy == ""
    new = parse(f"W,1,149,-36,-38,40,-95,D,{AP},{AP},35,52000,ax")
    assert (new.n, new.nd, new.dbytes, new.phy) == (40, 35, 52000, "ax")
    assert parse(f"W,1,149,-36,-38,1,-95,B,{AP},{AP},0,0,").phy == ""
    with pytest.raises(ProtoError):
        parse_strict(f"W,1,149,-36,-38,1,-95,B,{AP},{AP},0,0,q")      # bad phy letter
    with pytest.raises(ProtoError):
        parse_strict(f"W,1,149,-36,-38,1,-95,B,{AP},{AP},0")          # 9 fields


def _run(act, seconds, channel_at, traffic, t0=0, park=False):
    """Simulate the wifi board: K on every 200 ms hop (or once when parked), T every 100 ms, and
    `traffic(t_ns, ch)` -> list of W lines every 50 ms."""
    t = t0
    end = t0 + int(seconds * NS)
    last_ch = None
    while t < end:
        ch = channel_at(t)
        if ch != last_ch and (not park or last_ch is None):
            act.feed("wifi", parse(f"K,{t // 1000},{ch}"), t)
            last_ch = ch
        if t % (100 * MS) == 0:
            act.feed("wifi", parse(f"T,{t // 1000}"), t)
        for line in traffic(t, ch):
            act.feed("wifi", parse(line), t)
        t += 50 * MS
    return end


def _ap_on_6(nd=10, size=1000):
    def traffic(t, ch):
        if ch != 6:
            return []
        return [f"W,{t // 1000},6,-40,-42,{nd + 1},-95,BD,{AP},{AP},{nd},{nd * size},gn"]
    return traffic


def test_rates_are_per_second_of_listening_hopping_vs_parked():
    hop = Activity(window_s=15)
    end = _run(hop, 15.2, lambda t: 6 if (t // (200 * MS)) % 2 == 0 else 36, _ap_on_6())
    parked = Activity(window_s=15)
    end2 = _run(parked, 15.2, lambda t: 6, _ap_on_6(), park=True)
    r_hop = hop.wifi_rows(end)[0]
    r_park = parked.wifi_rows(end2)[0]
    assert r_hop.addr == AP and r_hop.ch == 6
    assert 6.5 < r_hop.listen_s < 8.5 and 14 < r_park.listen_s <= 15.01
    # 10 data frames per 50 ms window while listening = 200 /s, whether hopping or parked.
    for r in (r_hop, r_park):
        assert r.data_fps == pytest.approx(200, rel=0.1)
        assert r.data_bps == pytest.approx(200_000, rel=0.1)
        assert r.phy == "gn"


def test_old_records_fall_back_to_frame_counts():
    act = Activity(window_s=15)
    end = _run(act, 10, lambda t: 6, lambda t, ch: [f"W,{t // 1000},6,-50,-50,4,-95,D,{CLI},{AP}"],
               park=True)
    r = act.wifi_rows(end)[0]
    assert r.data_bps is None and r.data_fps == pytest.approx(80, rel=0.1)
    assert r.label == f"client of {AP}"
    act.feed("wifi", parse(f"S,1,{AP},{'HomeNet'.encode().hex()}"), end)
    assert act.wifi_rows(end)[0].label == "client of HomeNet"


def test_baseline_and_ratio():
    act = Activity(window_s=15, baseline_s=300)
    t = _run(act, 300, lambda t: 6, _ap_on_6(nd=1), park=True)           # idle: 20 data frames/s
    idle = act.wifi_rows(t)[0]
    assert idle.base_fps == pytest.approx(20, rel=0.15) and idle.x == pytest.approx(1, rel=0.2)
    t = _run(act, 15, lambda t: 6, _ap_on_6(nd=40), t0=t, park=True)    # download: 800 /s
    busy = act.wifi_rows(t)[0]
    assert busy.x > 20
    assert act.wifi_rows(t)[0].base_bps == pytest.approx(20_000, rel=0.15)


def _e(t_ns, f0, levels, duty):
    assert len(levels) <= 24                      # 255-byte line limit
    mean = bytes(int(round(2 * (d + 128))) for d in levels)
    dd = bytes(int(round(255 * x)) for x in duty)
    return parse(f"E,{t_ns // 1000},{f0 * 1000},1000,{len(levels)},{mean.hex()},{mean.hex()},{dd.hex()}")


def _ism(t_ns, bt_duty):
    """2400-2483: Wi-Fi channel 6 (2427-2447) loud and 60 % busy, the rest quiet with `bt_duty`."""
    levels, duty = [], []
    for f in range(2400, 2484):
        wifi = 2427 <= f < 2447
        levels.append(-40.0 if wifi else -56.0)
        duty.append(0.6 if wifi else bt_duty)
    return [_e(t_ns, 2400 + i, levels[i:i + 21], duty[i:i + 21]) for i in range(0, 84, 21)]


def test_spectrum_windows_bt_gap_and_channels():
    act = Activity(window_s=15, baseline_s=300)
    t = 0
    while t < 300 * NS:                                   # 5 min with little Bluetooth
        for e in _ism(t, 0.02):
            act.feed("cell-hi", e, t)
        for f0 in range(2496, 2536, 20):
            act.feed("cell-hi", _e(t, f0, [-52.0] * 20, [0.05] * 20), t)
        t += 300 * MS
    sp = act.spectrum(t)
    assert sp.ch_busy[6] > 0.5 and sp.ch_busy[1] < 0.2
    assert sp.bt_gap == pytest.approx(0.02, abs=0.01) and sp.x_bt_gap == pytest.approx(1, rel=0.2)
    assert sp.bt_gap_bins > 30                            # channel 6 bins are not "quiet"
    assert sp.n41_duty == pytest.approx(0.05, abs=0.01) and sp.n41_peak == pytest.approx(-52, abs=0.5)
    end = t + 15 * NS
    while t < end:                                         # a speaker starts streaming
        for e in _ism(t, 0.12):
            act.feed("cell-hi", e, t)
        t += 300 * MS
    sp = act.spectrum(t)
    assert sp.x_bt_gap > 4
    ism_blocks = [b for b in sp.blocks if b.lo < 2484]
    assert len(ism_blocks) == 17 and all(b.duty is not None for b in ism_blocks)


def test_timeline_rows_marks_and_old_format():
    lines = [(0, "#", "start wall_ns=1700000000000000000 mono_ns=0")]
    t = 1 * NS
    while t < 61 * NS:
        lines.append((t, "wifi", f"T,{t // 1000}"))
        if t % (200 * MS) == 0:
            lines.append((t, "wifi", f"K,{t // 1000},6"))
        busy = 30 * NS <= t < 40 * NS
        n = 40 if busy else 2
        lines.append((t, "wifi", f"W,{t // 1000},6,-40,-42,{n},-95,D,{AP},{AP}"))    # old 8-field form
        lines.append((t, "wifi", f"W,{t // 1000},6,-60,-60,1,-95,D,ff:ff:ff:ff:ff:ff,{AP}"))
        if t == 30 * NS:
            lines.append((t, "#", "mark 1 12:00:30"))
        t += 50 * MS
    rows = list(timeline(lines, step_s=10, top=3))
    assert len(rows) == 6
    assert all(r.wall.count(":") == 2 for r in rows)
    marked = [r for r in rows if r.marks]
    assert len(marked) == 1 and marked[0].marks == ["1"] and 30 <= marked[0].offset_s <= 40
    busy_row = rows[3]
    assert busy_row.wifi[0].addr == AP and busy_row.wifi[0].x > 10
    assert all(w.addr != "ff:ff:ff:ff:ff:ff" for r in rows for w in r.wifi)
    text = format_row(busy_row)
    assert "fr/s" in text and "x" in text


def test_w_record_12_fields_control_frames():
    w = parse(f"W,1,149,-34,-34,12,-97,C,{CLI},00:00:00:00:00:00,0,0,g,12")
    assert (w.kinds, w.nc, w.nd) == ("C", 12, 0)
    assert parse(f"W,1,6,-41,-45,3,-96,BD,{AP},{AP},2,300,b").nc is None


def test_control_frames_show_traffic_the_data_frames_hide():
    """A 2-stream 80 MHz download: no decodable data, only the client's Block Acks."""
    act = Activity(window_s=15, baseline_s=300)
    idle = lambda t, ch: [f"W,{t // 1000},149,-34,-34,1,-97,D,{CLI},{AP},0,0,g,0"]
    end = _run(act, 120, lambda t: 149, idle, park=True)
    busy = lambda t, ch: [f"W,{t // 1000},149,-34,-34,10,-97,C,{CLI},00:00:00:00:00:00,0,0,g,10"]
    end = _run(act, 15, lambda t: 149, busy, t0=end, park=True)
    r = next(r for r in act.wifi_rows(end) if r.addr == CLI)
    assert r.data_bps == 0 and r.ctl_fps == pytest.approx(200, rel=0.1)
    assert r.x is not None and r.x > 50
    assert r.label == f"client of {AP}"


def test_bt_gap_ignores_seconds_when_a_wifi_channel_surges():
    """A phone uploading next to the antenna lifts the whole ISM band with its channel (bench,
    2026-11-28): that must not read as Classic Bluetooth. A real BT rise without a surge still does."""
    def ism(t_ns, wifi_duty, rest_duty):
        duty = [wifi_duty if 2427 <= f < 2447 else rest_duty for f in range(2400, 2484)]
        levels = [-45.0 if 2427 <= f < 2447 else -56.0 for f in range(2400, 2484)]
        return [_e(t_ns, 2400 + i, levels[i:i + 21], duty[i:i + 21]) for i in range(0, 84, 21)]

    act = Activity(window_s=15, baseline_s=300)
    t = 0
    while t < 300 * NS:                                    # idle: ch 6 at 10%, rest at 2%
        for e in ism(t, 0.10, 0.02):
            act.feed("cell-hi", e, t)
        t += 300 * MS
    end = t + 15 * NS
    while t < end:                                         # upload: ch 6 at 90%, rest lifted to 70%
        for e in ism(t, 0.90, 0.70):
            act.feed("cell-hi", e, t)
        t += 300 * MS
    sp = act.spectrum(t)
    assert sp.bt_gap_masked_ch == 6 and sp.bt_gap_masked_s >= 14
    assert sp.bt_gap is None or sp.x_bt_gap < 2

    end = t + 30 * NS
    while t < end:                                         # then a speaker: rest at 12%, Wi-Fi idle
        for e in ism(t, 0.12, 0.12):
            act.feed("cell-hi", e, t)
        t += 300 * MS
    sp = act.spectrum(t)
    assert sp.bt_gap_masked_s == 0 and sp.x_bt_gap > 4


def test_probe_requests_are_not_clients_of_broadcast():
    act = Activity(window_s=15)
    act.feed("wifi", parse("W,1000,6,-60,-61,2,-95,Q,aa:bb:cc:00:11:22,ff:ff:ff:ff:ff:ff,0,0,b,0"), NS)
    assert act.label("aa:bb:cc:00:11:22") == ("probing device", False)
