import numpy as np
import pytest

from sss import txwave
from sss.cli import build_parser
from sss.proto import format_command


def tone(cycles, n=1024):
    return np.exp(2j * np.pi * cycles * np.arange(n) / n)


def test_words_round_trip_and_scaling():
    x = tone(64)
    w = txwave.to_words(x, peak=400)
    back = txwave.from_words(w)
    assert max(np.abs(back.real).max(), np.abs(back.imag).max()) == 400
    assert np.allclose(back, np.round(400 * x.real) + 1j * np.round(400 * x.imag))


def test_negative_samples_are_twos_complement():
    w = txwave.to_words(np.array([-511 - 1j] + [0] * 255))
    assert w[0] == (0x3FF << 10) | 0x201


@pytest.mark.parametrize("n", [100, 255, 300, 8192])
def test_length_must_be_power_of_two_in_range(n):
    with pytest.raises(ValueError):
        txwave.to_words(np.ones(n))


def test_rejects_out_of_range_and_empty():
    with pytest.raises(ValueError):
        txwave.to_words(np.full(256, 600.0))
    with pytest.raises(ValueError):
        txwave.to_words(np.zeros(256))


def test_lines_fit_the_command_limit_and_cover_every_sample():
    w = txwave.to_words(tone(64, 4096))
    lines = txwave.txw_lines(w)
    assert all(len(format_command(*cmd)) <= 127 for cmd in lines)
    got = [int(h[i:i + 5], 16) for _, _, h in lines for i in range(0, len(h), 5)]
    assert got == w
    assert [idx for _, idx, _ in lines] == list(range(0, 4096, txwave.PER_LINE))


def test_band_lock_matches_firmware_rule():
    assert txwave.fmax_hz(2399) < 0 and txwave.fmax_hz(2484) < 0
    assert txwave.fmax_hz(2401) == 500e3          # 1 MHz to the edge less the 0.5 MHz guard
    assert txwave.fmax_hz(2442) == 20e6           # capped at the 20 MHz offset limit
    five_mhz = txwave.to_words(tone(64))          # 64/1024 x 80 MS/s = 5 MHz
    assert txwave.oob_dbc(five_mhz, 2441) < -50
    assert txwave.oob_dbc(five_mhz, 2403) > -1    # only 2.5 MHz allowed there
    thirty = txwave.to_words(tone(384))           # 30 MHz: beyond the offset limit anywhere
    assert txwave.oob_dbc(thirty, 2442) > -1


def test_load_two_column_text(tmp_path):
    x = tone(8, 256)
    p = tmp_path / "w.csv"
    np.savetxt(p, np.column_stack([x.real, x.imag]), delimiter=",")
    assert np.allclose(txwave.load(p), x)
    q = tmp_path / "w.npy"
    np.save(q, x)
    assert np.allclose(txwave.load(q), x)


def test_txload_parser():
    a = build_parser().parse_args(["txload", "cell-hi", "w.npy", "--lo", "2441", "--power", "2"])
    assert (a.rx_id, a.file, a.lo, a.ms, a.power) == ("cell-hi", "w.npy", 2441, 1000, 2)
