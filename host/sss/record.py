"""Raw recordings: every line as `host_ns<TAB>rx_id<TAB>line<LF>`, zstandard-compressed.

`host_ns` is `time.monotonic_ns()` at line arrival. Lines with rx_id `#` are recorder metadata
(start wall-clock time, board identities); the pipeline ignores them.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Iterator

import zstandard as zstd

META = "#"
SUFFIX = ".sss.zst"


def default_data_dir() -> Path:
    """$SSS_DATA, else <repo>/data when running from the repo checkout, else ./data."""
    env = os.environ.get("SSS_DATA")
    if env:
        return Path(env)
    repo = Path(__file__).resolve().parents[2]
    if (repo / "host" / "pyproject.toml").exists():
        return repo / "data"
    return Path.cwd() / "data"


class Recorder:
    def __init__(self, data_dir: str | os.PathLike | None = None, path: str | os.PathLike | None = None,
                 flush_s: float = 2.0, level: int = 3):
        if path is None:
            d = Path(data_dir) if data_dir else default_data_dir()
            d.mkdir(parents=True, exist_ok=True)
            stem = time.strftime("%Y%m%d-%H%M%S")
            path = d / (stem + SUFFIX)
            for i in range(1, 100):
                if not path.exists():
                    break
                path = d / f"{stem}-{i}{SUFFIX}"
        self.path = Path(path)
        self._fh = open(self.path, "xb")
        self._zw = zstd.ZstdCompressor(level=level).stream_writer(self._fh, closefd=False)
        self.flush_s = flush_s
        self._last_flush = time.monotonic()
        self.lines = 0
        self.closed = False
        self.meta(f"start wall_ns={time.time_ns()} mono_ns={time.monotonic_ns()}")

    def write(self, host_ns: int, rx_id: str, line: str) -> None:
        line = line.rstrip("\r\n").replace("\n", "\\n")
        self._zw.write(f"{host_ns}\t{rx_id}\t{line}\n".encode("utf-8", errors="backslashreplace"))
        self.lines += 1
        self.maybe_flush()

    def meta(self, text: str) -> None:
        self._zw.write(f"{time.monotonic_ns()}\t{META}\t{text}\n".encode("utf-8", errors="backslashreplace"))

    def maybe_flush(self) -> None:
        now = time.monotonic()
        if now - self._last_flush >= self.flush_s:
            self.flush()

    def flush(self) -> None:
        # A block flush makes everything so far decodable even if the process dies later.
        self._zw.flush(zstd.FLUSH_BLOCK)
        self._fh.flush()
        self._last_flush = time.monotonic()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._zw.flush(zstd.FLUSH_FRAME)
        self._zw.close()
        self._fh.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def read_recording(path: str | os.PathLike, include_meta: bool = False) -> Iterator[tuple[int, str, str]]:
    """Yield (host_ns, rx_id, line) from a recording. Tolerates a truncated file (crash mid-write)."""
    with open(path, "rb") as fh:
        reader = zstd.ZstdDecompressor().stream_reader(fh, read_across_frames=True)
        pending = b""
        while True:
            try:
                chunk = reader.read(1 << 16)
            except zstd.ZstdError:
                chunk = b""  # truncated frame: stop after the last complete block
            if not chunk:
                break  # a partial last line (no LF) is dropped
            *lines, pending = (pending + chunk).split(b"\n")
            for raw in lines:
                parts = raw.decode("utf-8", errors="replace").split("\t", 2)
                if len(parts) != 3:
                    continue
                try:
                    host_ns = int(parts[0])
                except ValueError:
                    continue
                if parts[1] == META and not include_meta:
                    continue
                yield host_ns, parts[1], parts[2]
