import json

from sss.calibrate import gain_metrics, bins_from, pick_knee, quiet_bins, rechoose, spurs, to_markdown
from sss.proto import parse
from sss.startup import calibration_commands


def test_pick_knee_bench_values():
    # Bench run 20261127-203602: idle busy per margin, and ISM full-scale fraction per ISM gain.
    assert pick_knee([6, 8, 10, 12, 14], {6: .073, 8: .041, 10: .0274, 12: .0168, 14: .016}, .015) == 12
    assert pick_knee([52, 48, 44, 40], {52: .00675, 48: .00393, 44: .0024, 40: .00236}, .0005) == 44
    assert pick_knee([60, 54, 48], {60: 0.0, 54: 0.0, 48: 0.0}, .001) == 60
    assert pick_knee([6, 8, 10], {6: .3, 8: .1, 10: .01}, .015) == 10


def test_calibration_commands():
    cal = {"apply": {"cell_gain": 60, "ism_gain": 44, "duty_margin_db": 12}}
    assert calibration_commands(cal) == [("GAIN", ["60"]), ("GAIN", ["44", "ism"]), ("DUTY", ["auto", "12"])]
    assert calibration_commands(None) == [] and calibration_commands({}) == []


def _e(f0, means, peaks=None, duty=None):
    n = len(means)
    enc = lambda xs: bytes(xs).hex()  # noqa: E731
    return parse(f"E,1,{f0 * 1000},1000,{n},{enc(means)},{enc(peaks or means)},{enc(duty or [0] * n)}")


def test_metrics_quiet_bins_and_spurs():
    noise = [2 * (128 - 60)] * 20                        # -60 dBFS, 20 bins (line <= 255 B)
    spur = list(noise); spur[11] = spur[12] = 2 * (128 - 50)
    ism = [2 * (128 - 45)] * 20
    recs = [_e(1840, spur), _e(1860, noise), _e(1880, noise), _e(2420, ism, peaks=[255] + ism[1:])] * 6
    assert all(r is not None for r in recs)
    b = bins_from(recs)
    m = gain_metrics(b)
    assert round(m["floor_dbfs"]) == -60 and m["ism_fullscale"] > 0 and m["cell_fullscale"] == 0
    assert m["bands"]["PCS uplink"] == 0.0
    assert {s["mhz"] for s in spurs(b)} == {1851, 1852}
    assert all(not (2400 <= f < 2484) for f in quiet_bins(b))


def test_rechoose_and_markdown():
    res = {"id": "x", "setup": "bench", "time": "t", "boards": {}, "params": {"scan": "1840:2700:40"},
           "apply": {"cell_gain": 60, "ism_gain": 40, "duty_margin_db": 14},
           "steps": {"ism_gain": {"sweep": {"52": {"ism_fullscale": .00675}, "48": {"ism_fullscale": .00393},
                                            "44": {"ism_fullscale": .0024}, "40": {"ism_fullscale": .00236}}},
                     "duty_margin": {"sweep": {"10": {"quiet_busy": .0274}, "12": {"quiet_busy": .0168},
                                               "14": {"quiet_busy": .016}}}}}
    for v in res["steps"]["ism_gain"]["sweep"].values():
        v.update(ism_max_peak_dbfs=-0.5, ism_above_floor_db=10)
    r = rechoose(json.loads(json.dumps(res)))
    assert r["apply"] == {"cell_gain": 60, "ism_gain": 44, "duty_margin_db": 12}
    md = to_markdown(r)
    assert "Chosen: **44**" in md and "Chosen: **12**" in md
