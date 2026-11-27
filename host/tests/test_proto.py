import base64

import pytest

from sss import proto
from sss.proto import (Ack, BleAdv, Burst, Carrier, Channel, Counters, Encoder, Err, Frame154, Hello,
                       IsmBins, Probe, ProtoError, Ssid, Tick, WifiTx, format_command, parse, parse_strict)


def test_hello():
    r = parse("H,1234,wifi,esp32c5,v0.1.0-3-gabc,AA:BB:CC:DD:EE:FF\r\n")
    assert r == Hello(1234, "wifi", "esp32c5", "v0.1.0-3-gabc", "aa:bb:cc:dd:ee:ff")
    assert r.type == "H"


def test_tick():
    assert parse("T,18446744073709551615") == Tick(2**64 - 1)


def test_ack_err():
    assert parse("ACK,5,HOP,200,ALL") == Ack(5, "HOP", ("200", "ALL"))
    assert parse("ACK,5,PING") == Ack(5, "PING", ())
    assert parse("ERR,6,HOP,dwell") == Err(6, "HOP", "dwell")
    assert parse("ERR,6,TUNE,36") == Err(6, "TUNE", "36")


def test_counters():
    r = parse("N,10,lines=5,odrop=0,cmds=1,heap=123456,rx=99,qdrop=2,fw=x")
    assert isinstance(r, Counters)
    assert r.values == {"lines": 5, "odrop": 0, "cmds": 1, "heap": 123456, "rx": 99, "qdrop": 2, "fw": "x"}
    assert parse("N,10").values == {}


def test_wifi():
    r = parse("W,100,6,-41,-45,3,-96,BD,12:34:56:78:9a:bc,12:34:56:78:9a:bc")
    assert r == WifiTx(100, 6, -41, -45, 3, -96, "BD", "12:34:56:78:9a:bc", "12:34:56:78:9a:bc")


def test_ssid_hex_and_utf8():
    r = parse("S,1,aa:bb:cc:dd:ee:ff," + "café,net".encode().hex())
    assert r == Ssid(1, "aa:bb:cc:dd:ee:ff", "café,net", "café,net".encode())
    hidden = parse("S,1,aa:bb:cc:dd:ee:ff,")
    assert hidden.ssid == "" and hidden.ssid_raw == b""
    bad_utf8 = parse("S,1,aa:bb:cc:dd:ee:ff,ff41")
    assert bad_utf8.ssid == "�A"


def test_channel():
    assert parse("K,7,149") == Channel(7, 149)


def test_ble():
    r = parse("B,9,-70,c0:11:22:33:44:55,1,0,004c,fe2c," + "Buds".encode().hex())
    assert r == BleAdv(9, -70, "c0:11:22:33:44:55", 1, 0, 0x004C, 0xFE2C, "Buds")
    r = parse("B,9,-70,c0:11:22:33:44:55,0,3,,,")
    assert r.company_id is None and r.svc16 is None and r.name is None


def test_unimplemented_types():
    assert parse("Z,1,15,-60,200,abcd,0001,data") == Frame154(1, 15, -60, 200, "abcd", "0001", "data")
    assert parse("C,1,806000,200,-23.5,12,0") == Carrier(1, 806000, 200, -23.5, 12, False)
    assert parse("E,1,902000,1000,2,0a0b,1112,0001") == IsmBins(1, 902000, 1000, 2, b"\x0a\x0b",
                                                               b"\x11\x12", b"\x00\x01")
    iq = base64.b64encode(b"\x01\x02\x03").decode()
    assert parse(f"R,1,806000,1920,5,{iq}") == Burst(1, 806000, 1920, 5, b"\x01\x02\x03")
    assert parse("A,1,1234,7") == Encoder(1, 1234, 7)
    assert parse("X,1,6,100,200") == Probe(1, 6, 100, 200)


@pytest.mark.parametrize("line", [
    "ESP-ROM:esp32c5-20240415",
    "I (25) boot: ESP-IDF v5.5 2nd stage bootloader",
    "W (1234) wifi: something",  # log line starting with a record letter
    "",
    "H",
    "Hello,world",                # unknown type
    "rst:0x1 (POWERON),boot:0xc (SPI_FAST_FLASH_BOOT)",
])
def test_non_records(line):
    assert parse(line) is None
    assert parse_strict(line) is None


@pytest.mark.parametrize("line", [
    "T,",                                               # empty t_us
    "T,abc",                                            # bad t_us
    "T,1,2",                                            # extra field
    "H,1,wifi,esp32c5,v1",                              # missing mac
    "H,1,wifi,esp32c5,v1,not-a-mac",
    "W,1,6,-41,-45,3,-96,BD,12:34:56:78:9a:bc",         # missing bssid
    "W,1,6,-41,-45,3,-96,BX,12:34:56:78:9a:bc,12:34:56:78:9a:bc",  # bad kind
    "W,1,6,x,-45,3,-96,B,12:34:56:78:9a:bc,12:34:56:78:9a:bc",
    "S,1,aa:bb:cc:dd:ee:ff,abc",                        # odd hex
    "B,1,-70,c0:11:22:33:44:55,1,0,4c,,",               # company id not 4 digits
    "B,1,-70,c0:11:22:33:44:55,1,0,,,zz",               # bad name hex
    "N,1,lines",                                        # not key=value
    "ACK,1",                                            # no command
    "R,1,1,1,1,!!!",                                    # bad base64
    "K,1," + "1" * 300,                                 # too long
])
def test_malformed(line):
    assert parse(line) is None
    with pytest.raises(ProtoError):
        parse_strict(line)


def test_format_command():
    assert format_command("HOP", 200, "ALL") == "HOP,200,ALL\n"
    assert format_command("VER") == "VER\n"
    with pytest.raises(ValueError):
        format_command("CH", "1,2")
    with pytest.raises(ValueError):
        format_command()


def test_locally_administered():
    assert proto.is_locally_administered("da:a1:19:00:00:01")
    assert not proto.is_locally_administered("00:1a:2b:3c:4d:5e")


def test_fake_board_lines_all_parse():
    from sss.fake import fake_session
    lines = fake_session(12.0)
    types = {}
    for _, _, line in lines:
        r = parse_strict(line)
        key = r.type if r else "log"
        types[key] = types.get(key, 0) + 1
    for t in ("H", "T", "N", "W", "S", "K", "B", "log"):
        assert types.get(t, 0) > 0, t
