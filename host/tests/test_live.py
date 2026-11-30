import pytest

from sss.live import LiveState

NS = 1_000_000_000
MS = 1_000_000


def _e_lines(t_us, busy_ch8):
    """S3 E records over 2400-2484 MHz: channel 8 (2437-2457) at busy_ch8, the rest at 3%."""
    out = []
    for lo in range(2400, 2484, 21):
        n = min(21, 2484 - lo)
        mean = "".join(f"{int(2 * (-60 + 128)):02x}" for _ in range(n))
        duty = "".join(f"{round(255 * (busy_ch8 if 2437 <= lo + i < 2457 else 0.03)):02x}" for i in range(n))
        out.append(f"E,{t_us},{lo * 1000},1000,{n},{mean},{mean},{duty}")
    return out


def _run(live, t, seconds, busy):
    end = t + seconds * NS
    while t < end:
        for line in _e_lines(t // 1000, busy):
            live.feed(t, "cell-hi", line)
        t += 200 * MS
    return t


def test_surge_event_opens_and_closes():
    live = LiveState(window_s=5, baseline_s=60)
    t = _run(live, NS, 60, 0.10)                       # a minute of idle: baseline 10%
    assert not [e for e in live.events.events if e.kind == "surge"]
    t = _run(live, t, 10, 0.90)                        # a speed test on channel 8
    surges = [e for e in live.events.events if e.kind == "surge"]
    assert surges and surges[0].end_ns is None
    assert surges[0].key in ("ch7", "ch8", "ch9") and surges[0].peak >= 0.8
    t = _run(live, t, 10, 0.10)                        # back to idle: the event closes
    assert surges[0].end_ns is not None
    snap = live.snapshot(t, wall_off_ns=0)
    ev = [e for e in snap["events"] if e["kind"] == "surge"][0]
    assert not ev["active"] and 8 <= ev["dur_s"] <= 14
    ism = [s for s in snap["spans"] if s["lo"] <= 2412 and s["hi"] >= 2462]
    assert ism and len(ism[0]["duty"]) == ism[0]["hi"] - ism[0]["lo"]
    assert snap["spectrum"]["channels"][7]["busy"] == pytest.approx(0.10, abs=0.03)


def test_silent_board_event():
    live = LiveState()
    live.feed(NS, "wifi", "K,1000,6")
    live.tick(6 * NS)
    ev = [e for e in live.events.events if e.kind == "board"]
    assert ev and ev[0].severity == "critical" and "silent" in ev[0].title
    snap = live.snapshot(6 * NS, None)
    assert snap["boards"][0]["state"] == "silent"


def test_restart_event_from_counters_not_from_hello():
    live = LiveState()
    live.feed(NS, "wifi", "H,1000,wifi,xiao-c5,abc,10:bd:a3:cc:75:d0")
    live.feed(2 * NS, "wifi", "N,2000,rx=500,odrop=3")
    live.feed(13 * NS, "wifi", "H,13000,wifi,xiao-c5,abc,10:bd:a3:cc:75:d0")   # answered VER again
    assert not [e for e in live.events.events if e.kind == "board" and "restarted" in e.title]
    live.feed(14 * NS, "wifi", "N,1000,rx=20,odrop=0")
    ev = [e for e in live.events.events if e.kind == "board" and "restarted" in e.title]
    assert ev and "rx" in ev[0].detail


def test_wifi_channels_5ghz_traffic_and_typical():
    live = LiveState(window_s=5, baseline_s=120)
    t = NS
    live.feed(t, "wifi", "K,1000,149")
    end = t + 60 * NS
    i = 0
    while t < end:                                     # a laptop on ch 149: 20 control frames per 100 ms
        live.feed(t, "wifi", f"W,{t // 1000},149,-40,-42,25,-95,DC,38:fc:98:5c:b9:94,28:94:01:0f:18:35,4,200,a,20")
        live.feed(t, "wifi", f"W,{t // 1000},149,-35,-36,1,-95,B,28:94:01:0f:18:35,28:94:01:0f:18:35,0,0,a,0")
        t += 100 * MS
        i += 1
    snap = live.snapshot(t, wall_off_ns=0)
    ch = {c["ch"]: c for c in snap["wifi_channels"]}
    c = ch[149]
    assert c["band"] == "5" and c["devices"] == 2
    assert c["ctl"] == pytest.approx(200, rel=0.15) and c["data"] == pytest.approx(40, rel=0.15)
    assert c["top"]["addr"] == "38:fc:98:5c:b9:94"
    assert c["base"] == pytest.approx(240, rel=0.15) and c["x"] == pytest.approx(1, rel=0.2)
    assert snap["wifi_board"]["channel"] == 149 and snap["wifi_board"]["visited"] == [149]
