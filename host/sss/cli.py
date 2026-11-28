"""`sss` command line: ports, monitor, send, replay, timeline, raw."""
from __future__ import annotations

import argparse
import queue
import re
import sys
import threading
import time

from rich.console import Console
from rich.live import Live
from rich.table import Table

from .emitters import EmitterTable
from .fake import FakeBoard
from .pipeline import NS, Pipeline
from .ports import BoardInfo, SerialLink, candidate_ports, discover
from .proto import format_command, parse
from .record import Recorder, read_recording
from .timeline import format_row, timeline
from .view import monitor_view, summary_view

console = Console()

# ---------------------------------------------------------------- line sources (one thread each)


class SerialSource:
    """Reads one board on its own thread and pushes (host_ns, rx_id, line) into a queue."""

    def __init__(self, rx_id: str, info: BoardInfo):
        self.rx_id = rx_id
        self.info = info
        self.link = SerialLink(info.device, info.vid, info.pid)
        self.drops = 0
        self.error: str | None = None

    # ESP-IDF boards stay silent until the host speaks (docs/protocol.md), and go silent again if
    # nobody read their output, e.g. between discovery closing the port and this reader reopening it.
    WAKE_AFTER_NS = 1_500_000_000

    def run(self, q: queue.Queue, stop: threading.Event) -> None:
        try:
            self.link.send("VER")
            last_rx = last_wake = time.monotonic_ns()
            while not stop.is_set():
                lines = self.link.readlines()
                now = time.monotonic_ns()
                if lines:
                    last_rx = now
                elif now - last_rx > self.WAKE_AFTER_NS and now - last_wake > self.WAKE_AFTER_NS:
                    self.link.send("VER")
                    last_wake = now
                for line in lines:
                    try:
                        q.put_nowait((now, self.rx_id, line))
                    except queue.Full:
                        self.drops += 1
        except Exception as e:  # unplugged, port closed on shutdown
            if not stop.is_set():
                self.error = str(e)

    def send(self, *args) -> None:
        self.link.send(*args)

    def close(self) -> None:
        self.link.close()


class FakeSource:
    """A synthetic board in real time (for `--fake`)."""

    def __init__(self, board: FakeBoard):
        self.rx_id = board.rx_id
        self.board = board
        self.info = BoardInfo(board.rx_id, f"fake:{board.rx_id}", "FAKE0001", "v0.1.0-fake", board.mac)
        self.drops = 0
        self.error = None
        self._lock = threading.Lock()

    def run(self, q: queue.Queue, stop: threading.Event) -> None:
        last = time.monotonic()
        while not stop.is_set():
            time.sleep(0.02)
            now = time.monotonic()
            with self._lock:
                lines = self.board.advance(now - last)
                board_now = self.board.t_us
            last = now
            host_ns = time.monotonic_ns()
            for t_us, line in lines:
                # Stamp each line as if it had arrived when emitted (the batch is ~20 ms coarse).
                arrival = host_ns - (board_now - t_us) * 1000
                try:
                    q.put_nowait((arrival, self.rx_id, line))
                except queue.Full:
                    self.drops += 1

    def send(self, *args) -> None:
        with self._lock:
            self.board.command(format_command(*args))

    def close(self) -> None:
        pass


def _open_sources(args) -> dict:
    if getattr(args, "fake", False):
        return {rx: FakeSource(FakeBoard(rx, seed=i + 1)) for i, rx in enumerate(("wifi", "ble"))}
    boards = _find_boards(args)
    sources = {}
    for rx_id, info in boards.items():
        try:
            sources[rx_id] = SerialSource(rx_id, info)
        except Exception as e:
            console.print(f"[red]cannot open {info.device} ({rx_id}): {e}[/]")
    return sources


def _find_boards(args) -> dict[str, BoardInfo]:
    with console.status("probing serial ports..."):
        return discover(timeout=args.probe_timeout, all_ports=getattr(args, "all_ports", False))


def _one_board(args) -> BoardInfo | None:
    if args.port:
        return BoardInfo(args.rx_id, args.port, None, "?", "?")
    boards = _find_boards(args)
    info = boards.get(args.rx_id)
    if info is None:
        found = ", ".join(boards) or "none"
        console.print(f"[red]no board with rx_id {args.rx_id!r} (found: {found})[/]")
    return info


# ---------------------------------------------------------------- commands


def cmd_ports(args) -> int:
    boards = _find_boards(args)
    if not boards:
        console.print("no boards answered VER with an H record")
        for p in candidate_ports(args.all_ports):
            vid = f"{p.vid:04x}:{p.pid:04x}" if p.vid is not None else "?"
            console.print(f"  silent or busy: {p.device}  usb {vid}  sn={p.serial_number}  {p.description}")
        return 1
    t = Table("rx_id", "port", "usb serial", "board", "fw", "mac")
    for rx_id, b in sorted(boards.items()):
        t.add_row(rx_id, b.device, b.serial_number or "?", b.board, b.fw_version, b.mac)
    console.print(t)
    return 0


_CHANNELS_RE = re.compile(r"^(ALL|24|5|\d+(:\d+)*)$")


def _keys_pressed() -> list[str]:
    """Keys pressed since the last call (Windows console only; empty elsewhere or when not a tty)."""
    if sys.platform != "win32" or not sys.stdin or not sys.stdin.isatty():
        return []
    import msvcrt
    keys = []
    while msvcrt.kbhit():
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):       # function / arrow key: a second code follows
            msvcrt.getwch()
            continue
        keys.append(ch)
    return keys


def _cell_gain(value: str) -> str:
    if value.lower() == "auto":
        return "auto"
    if not value.isdigit():
        raise argparse.ArgumentTypeError("--cell-gain takes a gain index (0, 1, ...) or auto")
    return value


def _cell_duty(value: str) -> str:
    if value.lower() == "auto":
        return "auto"
    try:
        v = int(value)
    except ValueError:
        v = 1
    if not -127 <= v <= 0:
        raise argparse.ArgumentTypeError("--cell-duty takes a threshold in dBFS (e.g. -42) or auto")
    return str(v)


def cmd_monitor(args) -> int:
    if not _CHANNELS_RE.match(args.channels):
        console.print("[red]--channels must be ALL, 24, 5 or a list like 1:6:11[/]")
        return 2
    sources = _open_sources(args)
    if not sources:
        console.print("[red]no boards found[/]")
        return 1
    record = args.record if args.record is not None else not args.fake
    recorder = Recorder(data_dir=args.data) if record else None
    pipe = Pipeline(EmitterTable(age_s=args.age, max_entries=args.max_entries))
    q: queue.Queue = queue.Queue(maxsize=200_000)
    stop = threading.Event()
    for rx_id, s in sources.items():
        b = pipe.board(rx_id)
        b.port, b.serial_number = s.info.device, s.info.serial_number
        if recorder:
            i = s.info
            recorder.meta(f"board rx_id={rx_id} port={i.device} serial={i.serial_number} fw={i.fw_version} mac={i.mac}")
    threads = [threading.Thread(target=s.run, args=(q, stop), daemon=True, name=f"rx-{rx}")
               for rx, s in sources.items()]
    for t in threads:
        t.start()
    if getattr(args, "ahop", None):
        lo, _, hi = args.ahop.partition(":")
        wifi = sources.get("wifi")
        if wifi is None:
            console.print("[yellow]--ahop given but no wifi board found[/]")
        else:
            wifi.send("AHOP", lo, hi or lo, args.channels)
            if recorder:
                recorder.meta(f"sent wifi AHOP,{lo},{hi or lo},{args.channels}")
    if args.hop:
        wifi = sources.get("wifi")
        if wifi is None:
            console.print("[yellow]--hop given but no wifi board found[/]")
        else:
            wifi.send("HOP", args.hop, args.channels)
            if recorder:
                recorder.meta(f"sent wifi HOP,{args.hop},{args.channels}")
    if args.wifi_ch is not None:
        wifi = sources.get("wifi")
        if wifi is None:
            console.print("[yellow]--wifi-ch given but no wifi board found[/]")
        else:
            wifi.send("CH", args.wifi_ch)
            if recorder:
                recorder.meta(f"sent wifi CH,{args.wifi_ch}")
    cell_cmds = []
    if args.cell_gain is not None:
        cell_cmds.append(("--cell-gain", "GAIN", [args.cell_gain]))
    if args.cell_duty is not None:
        cell_cmds.append(("--cell-duty", "DUTY", [args.cell_duty]))
    if args.cell_scan:
        cell_cmds.append(("--cell-scan", "SCAN", args.cell_scan.split(":")))
    if args.cell_dwell:
        cell_cmds.append(("--cell-dwell", "DWELL", args.cell_dwell.split(":")))
    cells = [src for rx, src in sources.items() if rx.startswith("cell")]
    for opt, cmd, parts in cell_cmds:
        if not cells:
            console.print(f"[yellow]{opt} given but no cell board found[/]")
        for src in cells:
            src.send(cmd, *parts)
            if recorder:
                recorder.meta(f"sent {src.info.rx_id} {cmd},{','.join(parts)}")

    footer = f"recording to {recorder.path}" if recorder else "not recording"
    footer += "   press 0-9 or a-z to mark an event   Ctrl-C to quit"
    marks: list[str] = []
    t_end = time.monotonic() + args.duration if args.duration else None
    try:
        with Live(console=console, auto_refresh=False, vertical_overflow="crop") as live:
            while not (t_end and time.monotonic() >= t_end):
                deadline = time.monotonic() + 0.5
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    try:
                        host_ns, rx_id, line = q.get(timeout=left)
                    except queue.Empty:
                        break
                    if recorder:
                        recorder.write(host_ns, rx_id, line)
                    pipe.feed(host_ns, rx_id, line)
                for k in _keys_pressed():
                    if k == "\x03":
                        raise KeyboardInterrupt
                    if len(k) == 1 and k.isascii() and k.isalnum():
                        stamp = time.strftime("%H:%M:%S")
                        if recorder:
                            recorder.meta(f"mark {k} {stamp}")
                        marks.append(f"{k} @ {stamp}")
                now = time.monotonic_ns()
                for rx_id, s in sources.items():
                    pipe.board(rx_id).host_drops = s.drops
                    if s.error:
                        pipe.board(rx_id).last_log = f"reader stopped: {s.error}"
                if recorder:
                    recorder.maybe_flush()
                pipe.expire(now)
                live.update(monitor_view(pipe, now, args.rows, footer, marks), refresh=True)
    except KeyboardInterrupt:
        pass
    finally:
        if not console.is_terminal:
            console.print()
        stop.set()
        for s in sources.values():
            s.close()
        if recorder:
            recorder.close()
            console.print(f"recorded {recorder.lines} lines to {recorder.path}")
    return 0


def cmd_send(args) -> int:
    info = _one_board(args)
    if info is None:
        return 1
    parts = args.command
    if len(parts) == 1 and "," in parts[0]:
        parts = parts[0].split(",")
    with SerialLink(info.device, info.vid, info.pid) as link:
        link.send(*parts)
        deadline = time.monotonic() + args.wait
        while time.monotonic() < deadline:
            for line in link.readlines():
                rec = parse(line)
                if rec is None or rec.type not in ("T", "W", "B") or args.all:
                    console.print(line, markup=False, highlight=False)
    return 0


def cmd_raw(args) -> int:
    info = _one_board(args)
    if info is None:
        return 1
    hide = set(args.hide.split(",")) if args.hide else set()
    t_end = time.monotonic() + args.duration if args.duration else None
    out = sys.stdout
    try:
        with SerialLink(info.device, info.vid, info.pid) as link:
            while not (t_end and time.monotonic() >= t_end):
                for line in link.readlines():
                    if hide and line.split(",", 1)[0] in hide:
                        continue
                    out.write(line + "\n")
                out.flush()
    except KeyboardInterrupt:
        pass
    return 0


def _cell_dwell(value: str) -> str:
    parts = value.split(":")
    if not (2 <= len(parts) <= 3 and all(p.isdigit() for p in parts)):
        raise argparse.ArgumentTypeError("--cell-dwell takes F:BW[:S] in MHz and seconds, e.g. 1872:20:120")
    return value


def cmd_dwell(args) -> int:
    from .dwell import analyze, format_window
    out = sys.stdout
    try:
        for w in analyze(read_recording(args.file, include_meta=True), window_s=args.window):
            out.write(format_window(w) + "\n")
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    return 0


def cmd_timeline(args) -> int:
    out = sys.stdout
    try:
        for row in timeline(read_recording(args.file, include_meta=True), step_s=args.step, top=args.top):
            out.write(format_row(row) + "\n")
            out.flush()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    return 0


def cmd_replay(args) -> int:
    age = args.age if args.age is not None else (None if args.summary else 60.0)
    pipe = Pipeline(EmitterTable(age_s=age, max_entries=args.max_entries))
    lines = read_recording(args.file)
    if args.summary:
        for host_ns, rx_id, line in lines:
            pipe.feed(host_ns, rx_id, line)
        pipe.expire()
        console.print(summary_view(pipe, args.rows))
        return 0
    speed = args.speed
    t0_rec = t0_wall = None
    next_render = 0.0
    try:
        with Live(console=console, auto_refresh=False, vertical_overflow="crop") as live:
            for host_ns, rx_id, line in lines:
                if speed > 0:
                    if t0_rec is None:
                        t0_rec, t0_wall = host_ns, time.monotonic()
                    wait = t0_wall + (host_ns - t0_rec) / NS / speed - time.monotonic()
                    if wait > 0:
                        time.sleep(min(wait, 0.5))
                pipe.feed(host_ns, rx_id, line)
                if time.monotonic() >= next_render:
                    next_render = time.monotonic() + 0.5
                    pipe.expire()
                    live.update(monitor_view(pipe, pipe.now_ns, args.rows, f"replay {args.file} x{speed}"),
                                refresh=True)
            pipe.expire()
            live.update(monitor_view(pipe, pipe.now_ns, args.rows, f"replay {args.file}: end"), refresh=True)
    except KeyboardInterrupt:
        pass
    return 0


# ---------------------------------------------------------------- argument parsing


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sss", description="Spectrum surveillance host tools")
    sub = p.add_subparsers(dest="cmd", required=True)

    def probing(sp):
        sp.add_argument("--probe-timeout", type=float, default=2.5, help="seconds to wait for H per port")
        sp.add_argument("--all-ports", action="store_true", help="probe every serial port, not just ESP/Zephyr VIDs")

    def table_opts(sp, age_default):
        sp.add_argument("--age", type=float, default=age_default, help="drop emitters not heard for S seconds")
        sp.add_argument("--rows", type=int, default=25, help="max rows per table")
        sp.add_argument("--max-entries", type=int, default=4000, help="emitter table size cap")

    sp = sub.add_parser("ports", help="list detected boards")
    probing(sp)
    sp.set_defaults(fn=cmd_ports)

    sp = sub.add_parser("monitor", help="live detection view of all boards")
    probing(sp)
    table_opts(sp, 60.0)
    sp.add_argument("--record", action=argparse.BooleanOptionalAction, default=None,
                    help="write a raw recording (default: on)")
    sp.add_argument("--data", help="recording directory (default: <repo>/data or $SSS_DATA)")
    wg = sp.add_mutually_exclusive_group()
    wg.add_argument("--hop", type=int, metavar="MS", help="send HOP,<MS>,<channels> to the wifi board at start")
    wg.add_argument("--ahop", metavar="MIN:MAX", help="adaptive hop (the board's default is 100:1000): "
                    "send AHOP,<MIN>,<MAX>,<channels> to the wifi board at start")
    wg.add_argument("--wifi-ch", type=int, metavar="N", help="park the wifi board on channel N (sends CH,N)")
    sp.add_argument("--channels", default="ALL", help="ALL, 24, 5 or a list like 1:6:11 (with --hop)")
    sp.add_argument("--cell-scan", metavar="LO:HI[:STEP]",
                    help="send SCAN,<LO>,<HI>[,<STEP>] (MHz) to cell boards at start, e.g. 1920:2700:40")
    sp.add_argument("--cell-gain", type=_cell_gain, metavar="N|auto",
                    help="send GAIN,<N> or GAIN,auto to cell boards at start")
    sp.add_argument("--cell-duty", type=_cell_duty, metavar="DBFS|auto",
                    help="send DUTY,<dBFS> or DUTY,auto to cell boards at start, e.g. -42")
    sp.add_argument("--cell-dwell", type=_cell_dwell, metavar="F:BW[:S]",
                    help="send DWELL,<F>,<BW>[,<S>] (MHz, s) to cell boards at start: capture one "
                         "uplink channel back to back (P records, see sss dwell)")
    sp.add_argument("--duration", type=float, help="exit after S seconds (non-interactive runs)")
    sp.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    sp.set_defaults(fn=cmd_monitor)

    sp = sub.add_parser("send", help="send one command to a board and print its replies")
    probing(sp)
    sp.add_argument("rx_id")
    sp.add_argument("command", nargs="+", help="e.g. HOP 200 ALL  or  HOP,200,ALL")
    sp.add_argument("--port", help="use this serial port instead of discovering")
    sp.add_argument("--wait", type=float, default=1.0, help="seconds to print replies")
    sp.add_argument("--all", action="store_true", help="also print T/W/B lines")
    sp.set_defaults(fn=cmd_send)

    sp = sub.add_parser("replay", help="feed a recording through the pipeline")
    sp.add_argument("file")
    g = sp.add_mutually_exclusive_group()
    g.add_argument("--speed", type=float, default=1.0, help="playback speed (0 = as fast as possible)")
    g.add_argument("--summary", action="store_true", help="print counts and final tables, no live view")
    table_opts(sp, None)
    sp.set_defaults(fn=cmd_replay)

    sp = sub.add_parser("timeline", help="one row per time step of a recording: marks, activity")
    sp.add_argument("file")
    sp.add_argument("--step", type=float, default=10.0, help="seconds per row (default 10)")
    sp.add_argument("--top", type=int, default=5, help="Wi-Fi transmitters per row (default 5)")
    sp.set_defaults(fn=cmd_timeline)

    sp = sub.add_parser("dwell", help="call / data / idle per window from the DWELL captures of a recording")
    sp.add_argument("file")
    sp.add_argument("--window", type=float, default=2.0, help="seconds per row (default 2)")
    sp.set_defaults(fn=cmd_dwell)

    sp = sub.add_parser("raw", help="print raw lines from one board")
    probing(sp)
    sp.add_argument("rx_id")
    sp.add_argument("--port", help="use this serial port instead of discovering")
    sp.add_argument("--hide", help="comma-separated record types to hide, e.g. T,W")
    sp.add_argument("--duration", type=float, help="exit after S seconds")
    sp.set_defaults(fn=cmd_raw)

    from .report import add_report_parser
    from .serve import add_serve_parser
    add_report_parser(sub)
    add_serve_parser(sub, probing)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # SSIDs and BLE names can hold emoji; a cp1252 console or redirected output must not crash on them.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
