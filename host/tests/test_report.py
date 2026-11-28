import json
import re

import zstandard

from sss.cli import main
from sss.report import Binner, build_report, page_html

NS = 1_000_000_000
AP = "28:94:01:0f:18:35"
LAP = "38:fc:98:5c:b9:94"
BLE = "c0:50:2d:17:45:1d"


def _hex(s: str) -> str:
    return s.encode().hex()


def _e(t_us: int, f0_mhz: int, n: int, mean: int, duty: int) -> list[str]:
    """E records for n MHz from f0, split like the firmware does (lines stay under 255 bytes)."""
    out = []
    for a in range(0, n, 30):
        m = min(30, n - a)
        out.append(f"E,{t_us},{(f0_mhz + a) * 1000},1000,{m},{bytes([mean] * m).hex()},"
                   f"{bytes([mean + 4] * m).hex()},{bytes([duty] * m).hex()}")
    return out


def write_recording(path, seconds=120, ssid="HomeNet"):
    """2 s heartbeat-ish synthetic recording: wifi parked on 149 with a busy client from 40 to 80 s,
    BLE adverts, E records for ISM and the PCS uplink (busy 60-90 s), marks 1 and 2."""
    t0 = 5_000 * NS
    lines = [(t0, "#", f"start wall_ns={1_795_824_844 * NS} mono_ns={t0}"),
             (t0, "#", "board rx_id=wifi port=COM12 serial=x fw=abc123 mac=10:bd:a3:cc:75:d0"),
             (t0, "#", "board rx_id=cell-hi port=COM6 serial=y fw=0.1.0 mac=28:84:85:46:84:c4"),
             (t0, "#", "sent wifi CH,149")]
    for k in range(seconds * 10):                    # every 100 ms
        t = t0 + k * NS // 10
        us = k * 100_000
        lines.append((t, "wifi", f"T,{us}"))
        if k == 0:
            lines.append((t, "wifi", f"K,{us},149"))
            lines.append((t, "wifi", f"S,{us},{AP},{_hex(ssid)}"))
        busy = 40 <= k / 10 < 80
        lines.append((t, "wifi", f"W,{us},149,-35,-35,2,-97,BD,{AP},{AP},1,300,g,0"))
        n = 70 if busy else 1
        lines.append((t, "wifi", f"W,{us},149,-34,-34,{n},-97,CD,{LAP},{AP},0,0,g,{n - 1 if busy else 0}"))
        if k % 5 == 0:
            lines.append((t, "ble", f"B,{us},-60,{BLE},0,0,,,{_hex('P04F_451D') + '00'}"))
        if k % 2 == 0:
            phone = 60 <= k / 10 < 90
            lines += [(t, "cell-hi", e) for e in _e(us, 2401, 82, 2 * (-45 + 128), 60)]
            lines += [(t, "cell-hi", e) for e in _e(us, 1850, 60, 2 * (-60 + 128), 20 if phone else 0)]
        if k % 50 == 0:
            lines.append((t, "wifi", f"N,{us},lines={k},odrop=0,rx={k * 3},ctrl={k}"))
    lines.append((t0 + 40 * NS, "#", "mark 1 19:00:40"))
    lines.append((t0 + 80 * NS, "#", "mark 2 19:01:20"))
    lines.sort(key=lambda x: x[0])
    with open(path, "wb") as fh, zstandard.ZstdCompressor().stream_writer(fh) as w:
        for t, rx, line in lines:
            w.write(f"{t}\t{rx}\t{line}\n".encode())
    return path


def test_report_model(tmp_path):
    rec = write_recording(tmp_path / "x.sss.zst")
    d = build_report(str(rec))
    assert 110 <= d["nrows"] <= 121 and d["bin_ms"] == 1000
    assert [(s["lo"], s["hi"]) for s in d["spans"]] == [(1850, 1910), (2401, 2483)]
    assert [b["name"] for b in d["spans"][0]["bands"]] == ["PCS uplink (phones)"]
    assert [m["key"] for m in d["marks"]] == ["1", "2"] and abs(d["marks"][0]["t"] - 40_000) < 1
    assert d["sent"] == ["wifi CH,149"]
    lanes = {l["addr"]: l for l in d["wifi"]}
    lap = lanes[LAP]
    assert lap["label"] == "client of HomeNet" and lap["ch"] == 149
    busy = [v for v in lap["cps"][45:75] if v is not None]
    idle = [v for v in lap["cps"][5:35] if v is not None]
    assert min(busy) > 500 and max(idle) == 0
    assert all(v is not None for v in lap["kbps"][5:100])
    assert lanes[AP]["label"] == "HomeNet"
    assert d["ble"][0]["label"] == "P04F_451D"           # NUL padding stripped
    assert d["ble"][0]["aps"][50] == 2
    inv = d["inventory"]
    assert inv["aps"][0]["ssid"] == "HomeNet" and inv["clients"][0]["addr"] == LAP
    h = {x["rx_id"]: x for x in d["health"]}
    assert h["wifi"]["fw"] == "abc123" and h["wifi"]["deltas"]["ctrl"] > 0 and h["wifi"]["n_gaps"] == 0


def test_report_html_embeds_data_safely(tmp_path):
    rec = write_recording(tmp_path / "x.sss.zst", seconds=20, ssid="</script><b>x")
    d = build_report(str(rec))
    html = page_html(d, "report", "t")
    m = re.search(r'<script id="sss-data" type="application/json">(.*?)</script>', html, re.S)
    back = json.loads(m.group(1))
    assert back["inventory"]["aps"][0]["ssid"] == "</script><b>x"
    assert "const MODE = 'report'" in html and "__SSS_" not in html


def test_bins_double_to_stay_under_max_rows(tmp_path):
    rec = write_recording(tmp_path / "x.sss.zst", seconds=100)
    b = Binner(bin_s=1.0, max_rows=10)
    from sss.record import read_recording
    for t, rx, line in read_recording(str(rec), include_meta=True):
        b.feed(t, rx, line)
    d = b.to_dict()
    assert d["nrows"] <= 10 and d["bin_ms"] >= 10_000
    total = sum(v * d["bin_ms"] / 1000 for v in d["ble"][0]["aps"])
    assert abs(total - 200) < 1e-6                       # 2 adverts/s for 100 s, nothing lost in merges


def test_rolling_window_drops_old_bins():
    b = Binner(bin_s=1.0, window_s=10)
    for k in range(300):
        b.feed(k * NS // 10, "ble", f"B,{k * 100_000},-60,{BLE},0,0,,,")
    d = b.to_dict()
    # 10 bins kept; the newest is still filling and is not shown, so 9 complete bins of 10 adverts/s.
    assert d["nrows"] == 9 and all(abs(v - 10) < 1e-6 for v in d["ble"][0]["aps"])


def test_cli_report(tmp_path):
    rec = write_recording(tmp_path / "x.sss.zst", seconds=10)
    out = tmp_path / "x.html"
    assert main(["report", str(rec), "-o", str(out)]) == 0
    assert out.stat().st_size > 10_000
    assert main(["report", str(rec)]) == 0 and (tmp_path / "x.html").exists()
