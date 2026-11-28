from sss.emitters import AP, CLIENT, EmitterTable, ble_label, wifi_freq_mhz
from sss.pipeline import Pipeline
from sss.proto import parse

S = 1_000_000_000
AP_MAC = "00:11:22:33:44:55"
CLI_MAC = "da:a1:19:00:00:01"   # locally administered
CLI2_MAC = "00:aa:bb:cc:dd:ee"


def feed(table, line, t_s):
    table.update(parse(line), int(t_s * S))


def test_freq():
    assert wifi_freq_mhz(1) == 2412
    assert wifi_freq_mhz(6) == 2437
    assert wifi_freq_mhz(14) == 2484
    assert wifi_freq_mhz(36) == 5180
    assert wifi_freq_mhz(165) == 5825


def test_ap_vs_client_and_ssid_join():
    t = EmitterTable()
    feed(t, f"S,1,{AP_MAC},{'HomeNet'.encode().hex()}", 0)
    feed(t, f"W,1,6,-40,-42,2,-95,B,{AP_MAC},{AP_MAC}", 1)
    feed(t, f"W,2,7,-55,-57,1,-95,B,{AP_MAC},{AP_MAC}", 1.1)   # adjacent-channel leak
    feed(t, f"W,3,6,-60,-61,4,-95,D,{CLI_MAC},{AP_MAC}", 1.2)
    feed(t, f"W,4,11,-70,-70,1,-95,Q,{CLI2_MAC},00:00:00:00:00:00", 1.3)
    aps, clients = t.wifi_rows(int(2 * S))
    assert len(aps) == 1
    ap = aps[0]
    assert ap.cls == AP and ap.label == "HomeNet" and ap.ch == 6 and ap.channels == [6, 7]
    assert ap.freq_mhz == 2437 and ap.rssi_max == -40 and ap.count == 3
    assert not ap.randomized
    by_addr = {c.addr: c for c in clients}
    assert by_addr[CLI_MAC].cls == CLIENT
    assert by_addr[CLI_MAC].label == "-> HomeNet"
    assert by_addr[CLI_MAC].randomized
    assert by_addr[CLI2_MAC].label == "(probing)"
    assert not by_addr[CLI2_MAC].randomized


def test_client_becomes_ap_when_beacon_seen():
    t = EmitterTable()
    feed(t, f"W,1,6,-40,-42,1,-95,D,{AP_MAC},{AP_MAC}", 0)
    assert t.wifi_rows(0)[1][0].addr == AP_MAC
    feed(t, f"W,2,6,-40,-42,1,-95,R,{AP_MAC},{AP_MAC}", 1)
    aps, clients = t.wifi_rows(S)
    assert [a.addr for a in aps] == [AP_MAC] and not clients


def test_hidden_ssid():
    t = EmitterTable()
    feed(t, f"S,1,{AP_MAC},", 0)
    feed(t, f"W,1,36,-50,-50,1,-95,B,{AP_MAC},{AP_MAC}", 0)
    assert t.wifi_rows(0)[0][0].label == "(hidden)"


def test_all_nul_ssid_is_hidden():
    t = EmitterTable()
    feed(t, f"S,1,{AP_MAC},{'00' * 8}", 0)
    feed(t, f"W,1,36,-50,-50,1,-95,B,{AP_MAC},{AP_MAC}", 0)
    feed(t, f"W,1,36,-60,-60,2,-95,D,{CLI_MAC},{AP_MAC}", 0)
    aps, clients = t.wifi_rows(0)
    assert aps[0].label == "(hidden)"
    assert clients[0].label == f"-> {AP_MAC}"


def test_bogus_transmitters_ignored():
    t = EmitterTable()
    feed(t, "W,1,8,-60,-60,3,-95,DQ,ff:ff:ff:ff:ff:ff,00:00:00:00:00:00", 0)
    feed(t, "W,1,8,-60,-60,3,-95,D,00:00:00:00:00:00,00:00:00:00:00:00", 0)
    feed(t, "W,1,8,-60,-60,3,-95,D,01:00:5e:00:00:01,00:11:22:33:44:55", 0)
    assert t.wifi_rows(0) == ([], [])
    p = Pipeline()
    p.feed(S, "wifi", "W,1,8,-60,-60,3,-95,DQ,ff:ff:ff:ff:ff:ff,00:00:00:00:00:00")
    assert not p.table.entries and not p.activity.txs


def test_ble_label_and_random():
    t = EmitterTable()
    feed(t, "B,1,-60,c0:11:22:33:44:55,1,3,004c,,", 0)
    feed(t, "B,2,-50,c0:11:22:33:44:55,1,4,,," + "iPhone".encode().hex(), 0.1)  # scan response
    feed(t, "B,3,-80,00:1b:dc:00:00:01,0,0,,fe2c,", 0.2)
    rows = {e.addr: e for e in t.ble_rows()}
    a = rows["c0:11:22:33:44:55"]
    assert a.randomized and a.label == "iPhone" and a.company_id == 0x004C and a.count == 2
    assert a.rssi_max == -50 and a.rssi_last == -50
    b = rows["00:1b:dc:00:00:01"]
    assert not b.randomized and b.label == "[Google Fast Pair]"
    assert ble_label(None, 0x004C, 0xFD6F) == "Apple [Exposure Notification]"
    assert ble_label(None, 0x1234, None) == "company 0x1234"


def test_aging():
    t = EmitterTable(age_s=60)
    feed(t, "B,1,-60,c0:11:22:33:44:55,1,3,004c,,", 0)
    feed(t, f"W,1,6,-40,-42,1,-95,B,{AP_MAC},{AP_MAC}", 30)
    assert t.expire(int(59 * S)) == 0
    assert t.expire(int(61 * S)) == 1
    assert len(t.ble_rows()) == 0 and len(t.wifi_rows(0)[0]) == 1
    feed(t, f"W,1,6,-40,-42,1,-95,B,{AP_MAC},{AP_MAC}", 80)   # heard again: stays
    assert t.expire(int(100 * S)) == 0
    assert t.expire(int(141 * S)) == 1
    assert not t.entries


def test_memory_cap_evicts_oldest():
    t = EmitterTable(max_entries=10)
    for i in range(25):
        feed(t, f"B,{i},-60,c0:00:00:00:00:{i:02x},1,3,,,", i)
    assert len(t.entries) == 10
    assert t.evicted == 15
    assert {e.addr for e in t.ble_rows()} == {f"c0:00:00:00:00:{i:02x}" for i in range(15, 25)}


def test_pipeline_with_fake_session():
    from sss.fake import fake_session
    pipe = Pipeline(EmitterTable(age_s=None))
    seen = []
    pipe.detection_sinks.append(lambda rx, rec, t, bearing: seen.append(bearing))
    for host_ns, rx_id, line in fake_session(30.0):
        pipe.feed(host_ns, rx_id, line)
    aps, clients = pipe.table.wifi_rows(pipe.now_ns)
    assert aps and pipe.table.ble_rows()
    assert any(a.label for a in aps)
    wifi = pipe.boards["wifi"]
    assert wifi.channel is not None and wifi.counters and wifi.logs > 0 and wifi.malformed == 0
    assert abs(wifi.clock.drift_ppm - 25.0) < 15
    assert abs(pipe.boards["ble"].clock.drift_ppm + 12.0) < 15
    assert seen and all(b is None for b in seen)  # no angle source attached yet


def test_hidden_ssid_does_not_overwrite_known_name():
    from sss.activity import Activity
    t = EmitterTable()
    act = Activity()
    lines = [f"S,1,{AP_MAC},{'NETGEAR01'.encode().hex()}", f"S,2,{AP_MAC},", f"S,3,{AP_MAC},{'00' * 9}"]
    for i, line in enumerate(lines):
        feed(t, line, i)
        act.feed("wifi", parse(line), i * S)
    feed(t, f"W,4,149,-36,-36,1,-95,B,{AP_MAC},{AP_MAC}", 4)
    assert t.ssid_of(AP_MAC) == "NETGEAR01" and act.ssids[AP_MAC] == "NETGEAR01"
    assert t.wifi_rows(5 * S)[0][0].label == "NETGEAR01"
    feed(t, f"S,5,{AP_MAC},{'Renamed'.encode().hex()}", 5)       # a real new name still replaces it
    assert t.ssid_of(AP_MAC) == "Renamed"
    t2 = EmitterTable()
    feed(t2, f"S,1,{AP_MAC},", 0)                                  # hidden first: kept as hidden
    assert t2.ssid_of(AP_MAC) == ""


def test_control_frame_kind_in_tables():
    t = EmitterTable()
    ap, cli = "28:94:01:0f:18:35", "38:fc:98:5c:b9:94"
    t.update(parse(f"W,1,149,-35,-35,2,-97,BD,{ap},{ap},1,300,g,0"), 1_000_000)
    t.update(parse(f"W,2,149,-34,-34,1,-97,D,{cli},{ap},0,0,g,0"), 2_000_000)
    t.update(parse(f"W,3,149,-34,-34,9,-97,C,{cli},00:00:00:00:00:00,0,0,g,9"), 3_000_000)
    aps, clients = t.wifi_rows(4_000_000)
    assert any(r for r in aps + clients)
