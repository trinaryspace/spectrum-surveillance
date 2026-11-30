"""Two S3 boards: cell-hi the analyzer, cell-lo the PCS uplink watcher."""
import argparse

import pytest

from sss.cli import build_parser
from sss.ports import BoardInfo, assign_cell_roles
from sss.startup import WATCH_DEFAULT, send_startup


def info(rx, serial):
    return BoardInfo(rx, f"COM{serial}", serial, "0.2.0", "aa")


class Stub:
    def __init__(self, i: BoardInfo):
        self.info = i
        self.rx_id = i.rx_id
        self.sent = []

    def send(self, *args):
        self.sent.append(",".join(str(a) for a in args))


def args(**kw):
    base = dict(no_cal=True, no_auto=True, ahop=None, hop=None, wifi_ch=None, channels="ALL", cell_gain=None,
                cell_duty=None, cell_scan=None, cell_dwell=None, watch=WATCH_DEFAULT)
    base.update(kw)
    return argparse.Namespace(**base)


def test_two_s3s_booting_as_cell_hi_get_both_roles_by_serial():
    found = {"wifi": info("wifi", "W"), "cell-hi": info("cell-hi", "B"), "cell-hi@A": info("cell-hi", "A")}
    out = assign_cell_roles(found)
    assert set(out) == {"wifi", "cell-hi", "cell-lo"}
    assert out["cell-hi"].serial_number == "A" and out["cell-lo"].serial_number == "B"


def test_a_board_already_called_cell_lo_stays_the_watcher():
    found = {"cell-lo": info("cell-lo", "A"), "cell-hi": info("cell-hi", "B")}
    out = assign_cell_roles(found)
    assert out["cell-lo"].serial_number == "A" and out["cell-hi"].serial_number == "B"


def test_one_s3_is_left_alone():
    found = {"cell-lo": info("cell-lo", "A"), "wifi": info("wifi", "W")}
    assert assign_cell_roles(found) == found


def test_third_s3_keeps_a_suffixed_key():
    found = {"cell-hi": info("cell-hi", "C"), "cell-hi@A": info("cell-hi", "A"), "cell-hi@B": info("cell-hi", "B")}
    out = assign_cell_roles(found)
    assert [out[k].serial_number for k in ("cell-hi", "cell-lo", "cell-hi@C")] == ["A", "B", "C"]


def sources_for(found):
    return {k: Stub(i) for k, i in assign_cell_roles(found).items()}


def test_watcher_is_renamed_and_parked_on_the_pcs_uplink():
    src = sources_for({"cell-hi": info("cell-hi", "A"), "cell-hi@B": info("cell-hi", "B")})
    sent = send_startup(args(cell_gain="60", cell_scan="1840:2700:40", cell_dwell="1880:20:120"), src, None)
    assert src["cell-lo"].sent == ["ROLE,cell-lo", "ISM,off", "SWEEP,off", "SCAN,1850,1915,40",
                                   "GAIN,60", "DWELL,1880,20,120"]
    # The analyzer keeps scanning: it gets the scan range, not the dwell.
    assert src["cell-hi"].sent == ["GAIN,60", "SCAN,1840,2700,40"]
    assert sent[0] == "cell-lo ROLE,cell-lo"


def test_watch_off_keeps_both_s3s_identical():
    src = sources_for({"cell-hi": info("cell-hi", "A"), "cell-lo": info("cell-lo", "B")})
    send_startup(args(watch="off", cell_scan="1840:2700", cell_dwell="1880:20"), src, None)
    assert src["cell-hi"].sent == src["cell-lo"].sent == ["SCAN,1840,2700", "DWELL,1880,20"]


def test_single_s3_does_everything_as_before():
    src = {"cell-hi": Stub(info("cell-hi", "A"))}
    send_startup(args(cell_scan="2496:2690", cell_dwell="1880:20"), src, None)
    assert src["cell-hi"].sent == ["SCAN,2496,2690", "DWELL,1880,20"]


def test_autosetup_ism_plan_skips_the_watcher(monkeypatch):
    from sss import autosetup
    seen = {}

    def fake_run(sources, send, warn):
        seen["keys"] = sorted(sources)
        return None

    monkeypatch.setattr(autosetup, "run", fake_run)
    src = sources_for({"cell-hi": info("cell-hi", "A"), "cell-hi@B": info("cell-hi", "B")})
    send_startup(args(no_auto=False), src, None)
    assert seen["keys"] == ["cell-hi"]


@pytest.mark.parametrize("cmd", ["monitor", "serve"])
def test_watch_option(cmd):
    p = build_parser()
    assert p.parse_args([cmd]).watch == WATCH_DEFAULT
    assert p.parse_args([cmd, "--watch", "off"]).watch == "off"
    assert p.parse_args([cmd, "--watch", "1850:1880"]).watch == "1850:1880"
    with pytest.raises(SystemExit):
        p.parse_args([cmd, "--watch", "pcs"])
