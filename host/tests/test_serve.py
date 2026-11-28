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
        assert status == 200 and b"const MODE = 'live'" in body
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
    finally:
        srv.stop()
    metas = [line for _, rx, line in read_recording(rec.path, include_meta=True) if rx == "#"]
    assert any(m.startswith("mark 1 ") for m in metas)
    assert any(m.startswith("board rx_id=wifi") for m in metas)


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
