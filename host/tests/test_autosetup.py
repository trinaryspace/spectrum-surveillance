from sss.autosetup import BAND_HI, BAND_LO, OWN, ch_centre, plan_args, plan_ism, strongest_ap
from sss.proto import parse

AP = "2a:94:01:0f:18:32"


def _w(ch, rssi, addr=AP, kinds="B"):
    return parse(f"W,1,{ch},{rssi},{rssi},1,-97,{kinds},{addr},{addr}")


def test_strongest_ap_true_channel_is_loudest_tuned_channel():
    recs = [_w(7, -40), _w(8, -36), _w(9, -38), _w(1, -82, addr="94:f7:17:e6:31:b0"),
            _w(8, -30, addr="7c:61:66:7c:8c:ba", kinds="D")]          # a client: not an AP
    ap = strongest_ap(recs)
    assert ap == {"addr": AP, "ch": 8, "rssi": -36}
    assert strongest_ap([]) is None


def _check(pieces, ch):
    assert 1 <= len(pieces) <= 4
    assert pieces[0][1] == BAND_LO and pieces[-1][2] == BAND_HI
    for (c, lo, hi), nxt in zip(pieces, pieces[1:] + [None]):
        assert lo < hi and c - OWN <= lo and hi <= c + OWN + 2       # within the usable +-20 MHz
        if nxt:
            assert hi == nxt[1]                                      # contiguous, no gaps or overlaps
    r = ch_centre(ch)
    assert any(c == r for c, _, _ in pieces)                         # one capture centred on the router


def test_plan_covers_band_with_router_capture_centred():
    for ch in range(1, 14):
        _check(plan_ism(ch), ch)
    assert plan_ism(8) == [(2414, 2400, 2429), (2447, 2429, 2465), (2477, 2465, 2484)]
    assert plan_args(plan_ism(8)) == ["2414:2400:2429", "2447:2429:2465", "2477:2465:2484"]
    assert plan_args(plan_ism(None)) == ["default"]


def test_neighbouring_windows_clear_of_router_channel():
    for ch in (1, 6, 8, 11):
        r = ch_centre(ch)
        for c, lo, hi in plan_ism(ch):
            if c != r:
                assert c + 20 <= r - 10 + 1 or c - 20 >= r + 10 - 1, (ch, c)
