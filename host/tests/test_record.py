import zstandard as zstd

from sss.fake import fake_session
from sss.record import Recorder, read_recording


def test_round_trip(tmp_path):
    lines = fake_session(5.0)
    lines.append((123, "wifi", "I (5) tab\there, and unicode é"))
    with Recorder(data_dir=tmp_path) as rec:
        for host_ns, rx_id, line in lines:
            rec.write(host_ns, rx_id, line)
        rec.meta("board rx_id=wifi port=COM9")
        path = rec.path
    assert path.parent == tmp_path and path.name.endswith(".sss.zst")
    assert list(read_recording(path)) == lines
    meta = [r for r in read_recording(path, include_meta=True) if r[1] == "#"]
    assert len(meta) == 2 and meta[0][2].startswith("start wall_ns=")


def test_truncated_file_still_readable(tmp_path):
    rec = Recorder(path=tmp_path / "x.sss.zst")
    for i in range(1000):
        rec.write(i, "ble", f"T,{i}")
    rec.flush()  # block flush, no frame end: as if the process died here
    rec._fh.close()
    got = list(read_recording(tmp_path / "x.sss.zst"))
    assert got == [(i, "ble", f"T,{i}") for i in range(1000)]


def test_is_plain_zstd(tmp_path):
    with Recorder(path=tmp_path / "y.sss.zst") as rec:
        rec.write(1, "wifi", "T,1")
    data = zstd.ZstdDecompressor().decompress((tmp_path / "y.sss.zst").read_bytes(), max_output_size=1 << 20)
    assert data.decode().splitlines()[-1] == "1\twifi\tT,1"
