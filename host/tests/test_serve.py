import argparse
import json
import time
import urllib.error
import urllib.request

import pytest

from sss.cli import _open_sources
from sss.record import Recorder, read_recording
from sss.serve import LiveServer, send_startup


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.read()


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read())


def test_live_server_with_fake_boards(tmp_path):
    sources = _open_sources(argparse.Namespace(fake=True))
    rec = Recorder(data_dir=tmp_path)
    srv = LiveServer(sources, rec, host="127.0.0.1", port=0, window_s=60, bin_s=1)
    srv.start()
    try:
        srv.pump(2.5)
        status, body = _get(srv.url)
        assert status == 200 and b"Spectrum Surveillance" in body and b"now.json" in body
        status, body = _get(srv.url + "history")
        assert status == 200 and b"const MODE = 'live'" in body
        status, body = _get(srv.url + "now.json")
        now = json.loads(body)
        assert status == 200 and {b["rx_id"] for b in now["boards"]} == {"wifi", "ble"}
        assert all(b["state"] == "ok" and b["lps"] > 0 for b in now["boards"])
        assert now["wifi"] and now["ble"] and now["counts"]["ble"] > 0
        status, body = _get(srv.url + "data.json")
        d = json.loads(body)
        assert status == 200 and d["nrows"] >= 2 and d["wifi"] and d["ble"]
        status, r = _post(srv.url + "mark", {"key": "1"})
        assert status == 200 and r["key"] == "1"
        with pytest.raises(urllib.error.HTTPError) as e:
            _post(srv.url + "mark", {"key": "<x>"})
        assert e.value.code == 400
        srv.pump(0.3)
        d = json.loads(_get(srv.url + "data.json")[1])
        assert [m["key"] for m in d["marks"]] == ["1"]
        now = json.loads(_get(srv.url + "now.json")[1])
        assert any(e["kind"] == "mark" and e["title"] == "Mark 1" for e in now["events"])
    finally:
        srv.stop()
    metas = [line for _, rx, line in read_recording(rec.path, include_meta=True) if rx == "#"]
    assert any(m.startswith("mark 1 ") for m in metas)
    assert any(m.startswith("board rx_id=wifi") for m in metas)


def test_fast_json_streams_every_rssi_record(tmp_path):
    sources = _open_sources(argparse.Namespace(fake=True))
    srv = LiveServer(sources, None, host="127.0.0.1", port=0, window_s=60, bin_s=1)
    srv.start()
    try:
        srv.pump(1.5)
        d = json.loads(_get(srv.url + "fast.json")[1])
        assert d["wifi"] and d["ble"] and d["trace"] == []
        addr, (rssi, age) = next(iter(d["wifi"].items()))
        assert -127 < rssi < 0 and 0 <= age <= 3
        d = json.loads(_get(srv.url + f"fast.json?addr={addr}")[1])
        assert d["trace"] and d["cursor"] is not None
        assert all(a[0] <= b[0] for a, b in zip(d["trace"], d["trace"][1:]))
        first = d["trace"]
        srv.pump(0.5)
        d2 = json.loads(_get(srv.url + f"fast.json?addr={addr}&since={d['cursor']}")[1])
        assert all(t > first[-1][0] for t, _ in d2["trace"])          # only what's new
        assert d2["cursor"] >= d["cursor"]
        assert json.loads(_get(srv.url + "fast.json?addr=nope&since=x")[1])["trace"] == []
    finally:
        srv.stop()


def test_send_startup_mirrors_monitor_options():
    sources = _open_sources(argparse.Namespace(fake=True))
    warnings = []
    args = argparse.Namespace(ahop="100:500", hop=None, wifi_ch=None, channels="ALL",
                              cell_gain=None, cell_duty="-42", cell_scan="1840:2000")
    sent = send_startup(args, sources, None, warn=warnings.append)
    assert sent == ["wifi AHOP,100,500,ALL"]
    assert warnings == ["--cell-duty given but no cell board found", "--cell-scan given but no cell board found"]
    args = argparse.Namespace(ahop=None, hop=None, wifi_ch=149, channels="ALL",
                              cell_gain=None, cell_duty=None, cell_scan=None)
    assert send_startup(args, sources, None) == ["wifi CH,149"]


def test_second_server_on_same_port_is_refused():
    # Windows' default SO_REUSEADDR let a second `sss serve` share the port while the first answered.
    a = LiveServer({}, None, host="127.0.0.1", port=0)
    try:
        port = a.httpd.server_address[1]
        with pytest.raises(OSError):
            LiveServer({}, None, host="127.0.0.1", port=port)
    finally:
        a.httpd.server_close()


def test_replay_feeds_the_dashboard(tmp_path):
    from sss.serve import ReplayFeed
    rec = Recorder(data_dir=tmp_path)
    rec.meta("board rx_id=wifi port=COM9 serial=X fw=1.2.3 mac=aa")
    for i in range(20):
        rec.write(1_000_000_000 + i * 50_000_000, "wifi", f"W,{i * 50000},6,-40,-41,3,-95,D,aa:bb:cc:dd:ee:01,02:00:00:00:00:01,3,1500,n,0")
    rec.meta("mark 7 12:00:00")
    rec.close()
    feed = ReplayFeed(rec.path, speed=20)
    assert set(feed.infos) == {"wifi"} and feed.infos["wifi"].fw_version == "1.2.3"
    srv = LiveServer(feed.sources(), None, host="127.0.0.1", port=0, clock=feed.now, name="replay")
    srv.start()
    try:
        for _ in range(20):
            srv.pump(0.1)
            if feed.done:
                break
        srv.pump(0.2)
        now = srv.now_snapshot()
        assert now["replay"] and now["lines"] == 20
        assert any(e["kind"] == "mark" and e["title"] == "Mark 7" for e in now["events"])
        assert [b["rx_id"] for b in now["boards"]] == ["wifi"]
    finally:
        srv.stop()
