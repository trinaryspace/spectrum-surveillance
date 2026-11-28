import random

import pytest

from sss import dwell
from sss.proto import Dwell, ProtoError, parse, parse_strict

NS = 1_000_000_000
SLICES = 16
SLICE_NS = 25_000              # 16 x 25 us = one 400 us capture, as 16000 samples at 40 MS/s
CAP_EVERY_US = 2_500           # 400 captures/s


def _enc(db):
    return max(1, min(255, round(2 * (db + 128))))


def _recording(seconds, busy_at, occ_busy, seed=1, marks=()):
    """(host_ns, rx_id, line) for a DWELL at 1872.5/20 MHz: noise at -60 dBFS, busy slices at -35."""
    rnd = random.Random(seed)
    out = [(0, "#", "start wall_ns=1700000000000000000 mono_ns=0")]
    for t_ns, key in marks:
        out.append((t_ns, "#", f"mark {key} 00:00:00"))
    t_us = 1_000_000
    while t_us < 1_000_000 + seconds * 1_000_000:
        pw, any_busy = [], False
        for k in range(SLICES):
            ts = t_us + k * SLICE_NS / 1000
            b = busy_at(ts, rnd)
            any_busy |= b
            pw.append(_enc((-35.0 if b else -60.0) + rnd.gauss(0, 0.7)))
        occ = occ_busy if any_busy else 0
        line = f"P,{t_us},1872000,20000,{SLICE_NS},{bytes(pw).hex()},{occ},0"
        out.append((t_us * 1000 + 3_000_000, "cell-hi", line))
        t_us += CAP_EVERY_US + rnd.randint(-300, 300)
    out.sort(key=lambda x: x[0])
    return out


def test_p_record_parse():
    r = parse(f"P,10,1872000,20000,25000,{'5a' * 15}00,3,7")
    assert isinstance(r, Dwell)
    assert (r.f_khz, r.bw_khz, r.slice_us, r.occ, r.clipped) == (1872000, 20000, 25.0, 3, 7)
    assert r.pow[0] == pytest.approx(0x5a / 2 - 128) and r.pow[-1] is None and len(r.pow) == 16
    with pytest.raises(ProtoError):
        parse_strict("P,10,1872000,20000,25000,,3,0")      # no slices
    with pytest.raises(ProtoError):
        parse_strict("P,10,1872000,20000,25000,5a5a,3")    # missing field


def _labels(rec, window_s=2.0):
    ws = dwell.analyze(rec, window_s=window_s)
    assert ws
    return ws, [w.label for w in ws]


def test_voice_20ms_narrow_periodic():
    # 1 ms uplink transmission every 20 ms (one voice frame per TTI-bundle-less grant).
    rec = _recording(10, lambda ts, r: (ts % 20_000) < 1_000, occ_busy=2)
    ws, labels = _labels(rec)
    assert labels.count("voice") >= len(labels) - 1
    mid = ws[len(ws) // 2]
    assert mid.period_ms == pytest.approx(20, abs=2)
    assert mid.strength > 0.5
    assert 0.02 < mid.busy < 0.15


def test_voice_silence_sid_160ms():
    rec = _recording(10, lambda ts, r: (ts % 160_000) < 1_000, occ_busy=1, seed=3)
    ws, labels = _labels(rec, window_s=4.0)
    # SID frames are sparse: at least the middle windows find the 160 ms period.
    assert any(w.label == "voice" and w.period_ms == pytest.approx(160, abs=10) for w in ws)


def _data_busy():
    state = {"until": 0.0, "on": False}

    def busy(ts, r):
        if ts >= state["until"]:
            state["on"] = not state["on"]
            state["until"] = ts + (r.uniform(5_000, 60_000) if state["on"] else r.uniform(2_000, 40_000))
        return state["on"]
    return busy


def test_data_random_wide_bursts():
    rec = _recording(10, _data_busy(), occ_busy=16, seed=5)
    ws, labels = _labels(rec)
    assert labels.count("data") >= len(labels) - 1
    assert all(w.occ_mhz and w.occ_mhz > 10 for w in ws if w.label == "data")


def test_idle_noise():
    rec = _recording(6, lambda ts, r: False, occ_busy=0, seed=7)
    ws, labels = _labels(rec)
    assert set(labels) == {"idle"}
    assert all(w.busy < 0.01 for w in ws)


def test_marks_land_in_their_window():
    rec = _recording(6, lambda ts, r: False, occ_busy=0, seed=9, marks=[(4_500 * 1_000_000, "5")])
    ws = dwell.analyze(rec, window_s=2.0)
    hit = [w for w in ws if w.marks]
    assert len(hit) == 1 and hit[0].marks == ["5"]
    assert "[5]" in dwell.format_window(hit[0])


def test_sparse_random_spikes_are_not_voice():
    # Rare unrelated spikes (another phone far away, interference): no period, so not voice.
    rec = _recording(10, lambda ts, r: r.random() < 0.002, occ_busy=1, seed=11)
    ws, labels = _labels(rec)
    assert "voice" not in labels
