"""Find the receiver boards among the serial ports and talk to them line by line.

Boards are identified by the `rx_id` in their `H` hello record, never by COM port number.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

import serial
from serial.tools import list_ports

from .proto import Hello, format_command, parse

ESPRESSIF_VID = 0x303A
USB_JTAG_PID = 0x1001      # ESP32-C3/C5/C6/S3 built-in USB-Serial-JTAG
ZEPHYR_VID = 0x2FE3        # Zephyr's default CDC-ACM VID
BOARD_VIDS = {ESPRESSIF_VID, ZEPHYR_VID}


@dataclass(frozen=True)
class BoardInfo:
    rx_id: str
    device: str
    serial_number: str | None
    fw_version: str
    mac: str
    board: str = ""
    vid: int | None = None
    pid: int | None = None


def candidate_ports(all_ports: bool = False) -> list:
    """Serial ports that may be one of our boards (Espressif or Zephyr USB VIDs)."""
    ports = list(list_ports.comports())
    if all_ports:
        return ports
    return [p for p in ports if p.vid in BOARD_VIDS]


class SerialLink:
    """One open board: line reads (bytes split on LF, CR dropped) and command writes."""

    def __init__(self, device: str, vid: int | None = None, pid: int | None = None, timeout: float = 0.05):
        ser = serial.Serial()
        ser.port = device
        ser.baudrate = 115200          # ignored by USB-Serial-JTAG and CDC-ACM, set anyway
        ser.timeout = timeout
        ser.write_timeout = 1.0
        # On the ESP USB-Serial-JTAG, asserting RTS resets the chip: keep it (and DTR) low.
        # Zephyr CDC-ACM consoles often wait for DTR before sending, so assert DTR there.
        jtag = vid == ESPRESSIF_VID and pid == USB_JTAG_PID
        ser.rts = False
        ser.dtr = not jtag
        if os.name == "posix":
            ser.exclusive = True
        ser.open()
        self.ser = ser
        self.device = device
        self._buf = bytearray()
        self._wlock = threading.Lock()

    def readlines(self) -> list[str]:
        """Complete lines received so far (blocks up to `timeout` when nothing is pending)."""
        data = self.ser.read(self.ser.in_waiting or 1)
        if not data:
            return []
        self._buf += data
        if b"\n" not in data:
            if len(self._buf) > 4096:   # no newline for a long time: garbage, drop it
                self._buf.clear()
            return []
        *lines, rest = self._buf.split(b"\n")
        self._buf = bytearray(rest)
        return [ln.rstrip(b"\r").decode("utf-8", errors="backslashreplace") for ln in lines]

    def send(self, *args) -> None:
        line = format_command(*args)
        with self._wlock:
            self.ser.write(line.encode("ascii"))
            self.ser.flush()

    def close(self) -> None:
        try:
            self.ser.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def probe(port, timeout: float = 2.5) -> BoardInfo | None:
    """Open `port` (a list_ports entry), send VER and wait for an H record. None if not a board."""
    try:
        link = SerialLink(port.device, port.vid, port.pid)
    except (serial.SerialException, OSError, ValueError):
        return None  # busy, gone, or no permission
    try:
        link.ser.reset_input_buffer()
        link.send("VER")
        deadline = time.monotonic() + timeout
        resent = False
        while time.monotonic() < deadline:
            for line in link.readlines():
                rec = parse(line)
                if isinstance(rec, Hello):
                    return BoardInfo(rec.rx_id, port.device, port.serial_number, rec.fw_version,
                                     rec.mac, rec.board, port.vid, port.pid)
            if not resent and time.monotonic() > deadline - timeout / 2:
                link.send("VER")  # the first one may have been eaten by a half-received line
                resent = True
    except (serial.SerialException, OSError):
        return None
    finally:
        link.close()
    return None


def discover(timeout: float = 2.5, all_ports: bool = False) -> dict[str, BoardInfo]:
    """Probe all candidate ports in parallel. Returns rx_id -> BoardInfo."""
    ports = candidate_ports(all_ports)
    results: list[BoardInfo | None] = [None] * len(ports)

    def run(i, p):
        results[i] = probe(p, timeout)

    threads = [threading.Thread(target=run, args=(i, p), daemon=True) for i, p in enumerate(ports)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 2.0)
    found: dict[str, BoardInfo] = {}
    for info in results:
        if info is not None:
            if info.rx_id in found:  # two boards claim the same rx_id: keep both, suffix the second
                found[f"{info.rx_id}@{info.serial_number or info.device}"] = info
            else:
                found[info.rx_id] = info
    return assign_cell_roles(found)


# Two S3 boards: cell-hi is the analyzer (n41 survey, 2.4 GHz band, any --cell-scan), cell-lo the PCS
# uplink watcher (sss.startup.WATCH_DEFAULT). Both boot as cell-hi and ROLE is kept in RAM only.
CELL_ANALYZER, CELL_WATCHER = "cell-hi", "cell-lo"


def assign_cell_roles(found: dict[str, BoardInfo]) -> dict[str, BoardInfo]:
    """Key the first two S3 boards as cell-hi and cell-lo, whatever they call themselves.

    A board that already reports cell-lo stays the watcher; otherwise the one with the higher USB serial
    number is, so the same physical board gets the same job on every run. BoardInfo.rx_id keeps what the
    board reported: where it differs from the key, sss.startup sends ROLE. Further cell boards keep a
    serial-suffixed key."""
    cells = [k for k in found if k.startswith("cell")]
    if len(cells) < 2:
        return found
    cells.sort(key=lambda k: (found[k].rx_id == CELL_WATCHER, found[k].serial_number or found[k].device))
    out = {k: v for k, v in found.items() if k not in cells}
    out[CELL_ANALYZER] = found[cells[0]]
    out[CELL_WATCHER] = found[cells[1]]
    for k in cells[2:]:
        i = found[k]
        out[f"{i.rx_id}@{i.serial_number or i.device}"] = i
    return out
