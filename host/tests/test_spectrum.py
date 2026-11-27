from sss.proto import parse
from sss.spectrum import Spectrum

NS = 1_000_000_000


def _e(f0_mhz, levels_dbfs, duty=0.5):
    v = bytes(int(round(2 * (d + 128))) for d in levels_dbfs)
    d = bytes([int(255 * duty)] * len(levels_dbfs))
    return parse(f"E,1,{f0_mhz * 1000},1000,{len(levels_dbfs)},{v.hex()},{v.hex()},{d.hex()}")


def test_floor_and_band_rows():
    s = Spectrum()
    s.update(_e(2700, [-56.0] * 32), 1 * NS)           # quiet reference
    s.update(_e(2496, [-48.0] * 32), 1 * NS)           # carrier-like block in n41
    rows, floor = s.band_rows(2 * NS)
    assert abs(floor - (-56.0)) < 0.6
    n41 = next(r for r in rows if r["name"].startswith("n41"))
    assert 2496 <= n41["best_f"] < 2528
    above = [a for _, a in n41["blocks"] if a is not None]
    assert max(above) > 7


def test_no_data_bins_ignored_and_stale_dropped():
    s = Spectrum(stale_s=5)
    rec = parse("E,1,2400000,1000,2,00a0,00a0,0000")    # first bin: no data
    s.update(rec, 0)
    assert 2400 not in s.bins and 2401 in s.bins
    assert s.fresh(10 * NS) == {}


def test_carrier_kept():
    s = Spectrum()
    s.update(parse("C,5,2593000,100000,-41.5,60,0"), NS)
    assert s.carriers[(2593000, 100000)].p_dbfs == -41.5
