"""`sss serve`: a live dashboard of every board in the browser. Reads the boards like `sss monitor`,
keeps a rolling window of binned data (sss.report.Binner) and the live state with its event log
(sss.live.LiveState), and serves them.

    GET  /           the dashboard (web/dashboard.html: polls now.json every second, fast.json about ten
                     times a second, data.json less often)
    GET  /history    the report page, live (polls data.json every 2 s)
    GET  /now.json   boards, spectrum now vs typical, active transmitters, events (sss.live)
    GET  /fast.json  RSSI now for every transmitter, and one Wi-Fi transmitter's every record
                     (?addr=..&since=<cursor from the last answer>)  (sss.live.LiveState.fast)
    GET  /data.json  the binned window (waterfalls, lanes, inventory)
    POST /mark       {"key": "1"} -> a mark in the recording and on the page

`--replay FILE` plays a recording through the same server instead of reading boards (`--speed`).

Binds to 127.0.0.1 unless --host says otherwise: the page has no authentication.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from pathlib import Path

from .live import LiveState
from .ports import BoardInfo
from .startup import send_startup  # noqa: F401  (re-exported for callers)
from .record import META, Recorder, read_recording
from .report import WEB_DIR, Binner, page_html


class _ExclusiveServer(ThreadingHTTPServer):
    """Refuses a port another server holds. Python's default (SO_REUSEADDR) on Windows lets a second
    `sss serve` bind the same port silently while the first one keeps answering the page."""
    allow_reuse_address = False

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class ReplayFeed:
    """Plays a recording into the server's queue at `speed` x real time, keeping the recorded host
    times (so rates and baselines are as recorded). `sources()` gives one stand-in per board; the
    first one's thread does the reading."""

    def __init__(self, path: str, speed: float = 1.0):
        self.path = str(path)
        self.speed = max(0.1, float(speed))
        self.t0: int | None = None
        self.infos: dict[str, BoardInfo] = {}
        for host_ns, rx, line in read_recording(self.path, include_meta=True):
            if self.t0 is None:
                self.t0 = host_ns
            if rx == META and line.startswith("board "):
                kv = dict(p.split("=", 1) for p in line.split()[1:] if "=" in p)
                if kv.get("rx_id"):
                    self.infos[kv["rx_id"]] = BoardInfo(kv["rx_id"], kv.get("port", "replay"), kv.get("serial"),
                                                        kv.get("fw", "?"), kv.get("mac", "?"))
            elif rx != META and rx not in self.infos:
                self.infos[rx] = BoardInfo(rx, "replay", None, "?", "?")
            if host_ns - self.t0 > 30 * 1_000_000_000:
                break
        self.real0: int | None = None
        self.done = False

    def now(self) -> int:
        if self.real0 is None or self.t0 is None:
            return self.t0 or 0
        return self.t0 + int((time.monotonic_ns() - self.real0) * self.speed)

    def run(self, q: queue.Queue, stop: threading.Event) -> None:
        self.real0 = time.monotonic_ns()
        for host_ns, rx, line in read_recording(self.path, include_meta=True):
            while not stop.is_set():
                wait_ns = host_ns - self.now()
                if wait_ns <= 0:
                    break
                time.sleep(min(0.05, wait_ns / 1e9 / self.speed))
            if stop.is_set():
                return
            q.put((host_ns, rx, line))
        self.done = True

    def sources(self) -> dict:
        out = {}
        for i, (rx, info) in enumerate(self.infos.items()):
            out[rx] = _ReplaySource(rx, info, self if i == 0 else None)
        return out


class _ReplaySource:
    def __init__(self, rx_id: str, info: BoardInfo, feed: ReplayFeed | None):
        self.rx_id, self.info, self.feed = rx_id, info, feed
        self.drops, self.error, self.taps = 0, None, []

    def run(self, q, stop) -> None:
        if self.feed is not None:
            self.feed.run(q, stop)

    def send(self, *args) -> None:       # a recording can't be commanded
        pass

    def close(self) -> None:
        pass


class LiveServer:
    """Boards -> recorder + rolling Binner + LiveState; an HTTP server in a thread.
    start() / pump() / stop(). `clock` defaults to time.monotonic_ns (a replay passes its own, and its
    recording's start line sets the wall-clock offset)."""

    def __init__(self, sources: dict, recorder: Recorder | None, host: str = "127.0.0.1", port: int = 8765,
                 window_s: float = 600.0, bin_s: float = 2.0, clock=None, name: str | None = None):
        self.sources = sources
        self.recorder = recorder
        self.clock = clock or time.monotonic_ns
        self.replay = clock is not None
        self.lock = threading.Lock()
        self.binner = Binner(bin_s=bin_s, window_s=window_s)
        self.binner.name = name or (recorder.path.name if recorder else "not recording")
        self.binner.wall_off = None if self.replay else time.time_ns() - time.monotonic_ns()
        self.live = LiveState()
        for rx_id, s in sources.items():
            i = s.info
            self.live.board_info(rx_id, port=i.device, serial=i.serial_number or "", fw=i.fw_version)
            if self.replay:
                continue                # the recording's own board lines arrive with it
            line = f"board rx_id={rx_id} port={i.device} serial={i.serial_number} fw={i.fw_version} mac={i.mac}"
            self.binner.feed(self.clock(), META, line)
            if recorder:
                recorder.meta(line)
        self.q: queue.Queue = queue.Queue(maxsize=200_000)
        self.stop_ev = threading.Event()
        self.threads = [threading.Thread(target=s.run, args=(self.q, self.stop_ev), daemon=True, name=f"rx-{rx}")
                        for rx, s in sources.items()]
        self.httpd = _ExclusiveServer((host, port), self._handler())
        self.httpd.daemon_threads = True
        self.http_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="http")

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/"

    def note_sent(self, sent: list[str]) -> None:
        with self.lock:
            for s in sent:
                self.binner.feed(self.clock(), META, f"sent {s}")

    def mark(self, key: str) -> str:
        now = self.clock()
        off = self.binner.wall_off
        stamp = (time.strftime("%H:%M:%S", time.localtime((now + off) / 1e9)) if off is not None
                 else time.strftime("%H:%M:%S"))
        with self.lock:
            if self.recorder:
                self.recorder.meta(f"mark {key} {stamp}")
            self.binner.mark(now, key, stamp)
            self.live.mark(now, key, stamp)
        return stamp

    def snapshot(self) -> dict:
        with self.lock:
            return self.binner.to_dict()

    def now_snapshot(self) -> dict:
        with self.lock:
            d = self.live.snapshot(self.clock(), self.binner.wall_off)
            d["recording"] = self.binner.name
            d["replay"] = self.replay
            d["sent"] = list(self.binner.sent)
            return d

    def fast_snapshot(self, addr: str | None = None, since_us: int | None = None) -> dict:
        with self.lock:
            return self.live.fast(self.clock(), self.binner.wall_off, addr, since_us)

    def _handler(self):
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):          # quiet
                pass

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path, _, query = self.path.partition("?")
                if path in ("/", "/index.html", "/dashboard"):
                    body = (WEB_DIR / "dashboard.html").read_bytes()
                    self._send(200, body, "text/html; charset=utf-8")
                elif path == "/history":
                    body = page_html(None, "live", "Live spectrum").encode("utf-8")
                    self._send(200, body, "text/html; charset=utf-8")
                elif path == "/data.json":
                    body = json.dumps(srv.snapshot(), separators=(",", ":"), allow_nan=False).encode("utf-8")
                    self._send(200, body, "application/json")
                elif path == "/now.json":
                    body = json.dumps(srv.now_snapshot(), separators=(",", ":"), allow_nan=False).encode("utf-8")
                    self._send(200, body, "application/json")
                elif path == "/fast.json":
                    qs = parse_qs(query)
                    addr = (qs.get("addr") or [""])[0][:64] or None
                    try:
                        since = int(qs["since"][0]) if qs.get("since") else None
                    except ValueError:
                        since = None
                    body = json.dumps(srv.fast_snapshot(addr, since), separators=(",", ":"),
                                      allow_nan=False).encode("utf-8")
                    self._send(200, body, "application/json")
                else:
                    self._send(404, b"not found", "text/plain")

            def do_POST(self):
                if self.path.split("?", 1)[0] != "/mark":
                    self._send(404, b"not found", "text/plain")
                    return
                try:
                    n = min(int(self.headers.get("Content-Length") or 0), 1024)
                    key = str(json.loads(self.rfile.read(n) or b"{}").get("key", ""))
                except (ValueError, AttributeError):
                    key = ""
                if len(key) != 1 or not key.isascii() or not key.isalnum():
                    self._send(400, b"key must be one letter or digit", "text/plain")
                    return
                stamp = srv.mark(key)
                self._send(200, json.dumps({"key": key, "wall": stamp}).encode(), "application/json")

        return Handler

    def start(self) -> None:
        for t in self.threads:
            t.start()
        self.http_thread.start()

    def pump(self, seconds: float) -> None:
        """Move board lines into the recorder and the binner for `seconds`."""
        deadline = time.monotonic() + seconds
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                host_ns, rx_id, line = self.q.get(timeout=left)
            except queue.Empty:
                break
            batch = [(host_ns, rx_id, line)]
            while len(batch) < 5000:
                try:
                    batch.append(self.q.get_nowait())
                except queue.Empty:
                    break
            with self.lock:
                for h, rx, ln in batch:
                    if rx == META:              # only a replay sends metadata through the queue
                        self.binner.feed(h, rx, ln)
                        if ln.startswith("mark "):
                            parts = ln.split()
                            self.live.mark(h, parts[1] if len(parts) > 1 else "?", parts[2] if len(parts) > 2 else "")
                        continue
                    if self.recorder:
                        self.recorder.write(h, rx, ln)
                    self.binner.feed(h, rx, ln)
                    self.live.feed(h, rx, ln)
        if self.recorder:
            self.recorder.maybe_flush()
        with self.lock:
            self.live.tick(self.clock())

    def stop(self) -> None:
        self.stop_ev.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        for s in self.sources.values():
            s.close()
        if self.recorder:
            self.recorder.close()


def cmd_serve(args) -> int:
    from .cli import _CHANNELS_RE, _keys_pressed, _open_sources, console
    if not _CHANNELS_RE.match(args.channels):
        console.print("[red]--channels must be ALL, 24, 5 or a list like 1:6:11[/]")
        return 2
    feed = None
    if args.replay:
        if not Path(args.replay).is_file():
            console.print(f"[red]no such recording: {args.replay}[/]")
            return 1
        feed = ReplayFeed(args.replay, args.speed)
        sources = feed.sources()
    else:
        sources = _open_sources(args)
    if not sources:
        console.print("[red]no boards found[/]" if not feed else "[red]the recording has no board lines[/]")
        return 1
    record = args.record if args.record is not None else not args.fake
    recorder = Recorder(data_dir=args.data) if record and not feed else None
    try:
        if feed:
            srv = LiveServer(sources, None, host=args.host, port=args.port, window_s=args.window, bin_s=args.bin,
                             clock=feed.now, name="replay of " + Path(args.replay).name)
        else:
            srv = LiveServer(sources, recorder, host=args.host, port=args.port, window_s=args.window, bin_s=args.bin)
    except OSError as e:
        for s in sources.values():
            s.close()
        if recorder:
            recorder.close()
            recorder.path.unlink(missing_ok=True)
        console.print(f"[red]can't listen on {args.host}:{args.port} ({e}). Is another `sss serve` still running? "
                      "Close it, or pick another --port.[/]")
        return 1
    srv.start()
    if feed:
        console.print(f"replaying {args.replay} at {feed.speed:g}x   serving {srv.url}   Ctrl-C to quit")
    else:
        srv.note_sent(send_startup(args, sources, recorder, warn=lambda m: console.print(f"[yellow]{m}[/]")))
        console.print(f"serving {srv.url}  ({'recording to ' + str(recorder.path) if recorder else 'not recording'})"
                      "   Ctrl-C to quit")
    console.print("press 0-9 or a-z here or on the page to mark an event")
    if args.browser and not args.duration:
        import webbrowser
        webbrowser.open(srv.url)
    t_end = time.monotonic() + args.duration if args.duration else None
    try:
        while not (t_end and time.monotonic() >= t_end):
            srv.pump(0.25)
            for k in _keys_pressed():
                if len(k) == 1 and k.isascii() and k.isalnum():
                    console.print(f"mark {k} recorded at {srv.mark(k)}")
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()
        if recorder:
            console.print(f"recorded {recorder.lines} lines to {recorder.path}")
    return 0


def add_serve_parser(sub, probing) -> None:
    from .cli import WATCH_HELP, _cell_duty, _cell_dwell, _cell_gain, _watch
    from .startup import WATCH_DEFAULT
    sp = sub.add_parser("serve", help="live dashboard of all boards in the browser (or --replay a recording)")
    probing(sp)
    sp.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    sp.add_argument("--port", type=int, default=8765, help="HTTP port (default 8765; 0 = any free port)")
    sp.add_argument("--window", type=float, default=600.0, help="seconds of history kept (default 600)")
    sp.add_argument("--bin", type=float, default=2.0, help="seconds per time bin (default 2)")
    sp.add_argument("--record", action="store_true", default=None, help="write a raw recording (default: on)")
    sp.add_argument("--no-record", dest="record", action="store_false")
    sp.add_argument("--data", help="recording directory (default: <repo>/data or $SSS_DATA)")
    wg = sp.add_mutually_exclusive_group()
    wg.add_argument("--hop", type=int, metavar="MS", help="send HOP,<MS>,<channels> to the wifi board at start")
    wg.add_argument("--ahop", metavar="MIN:MAX", help="send AHOP,<MIN>,<MAX>,<channels> to the wifi board at start")
    wg.add_argument("--wifi-ch", type=int, metavar="N", help="park the wifi board on channel N (sends CH,N)")
    sp.add_argument("--channels", default="ALL", help="ALL, 24, 5 or a list like 1:6:11 (with --hop/--ahop)")
    sp.add_argument("--cell-scan", metavar="LO:HI[:STEP]",
                    help="send SCAN,<LO>,<HI>[,<STEP>] to the analyzer S3 (cell-hi) at start")
    sp.add_argument("--cell-gain", type=_cell_gain, metavar="N|auto", help="send GAIN to cell boards at start")
    sp.add_argument("--cell-duty", type=_cell_duty, metavar="DBFS|auto", help="send DUTY to cell boards at start")
    sp.add_argument("--cell-dwell", type=_cell_dwell, metavar="F:BW[:S]",
                    help="send DWELL,<F>,<BW>[,<S>] at start, to the watcher if there is one")
    sp.add_argument("--watch", type=_watch, default=WATCH_DEFAULT, metavar="LO:HI[:STEP]|off", help=WATCH_HELP)
    sp.add_argument("--cal", help="calibration file to apply at start (default: <repo>/calibration/current.json)")
    sp.add_argument("--no-cal", action="store_true", help="don't send the saved calibration at start")
    sp.add_argument("--no-auto", action="store_true",
                    help="skip auto-setup (find the strongest 2.4 GHz AP, centre an S3 ISM capture on it)")
    sp.add_argument("--duration", type=float, help="exit after S seconds")
    sp.add_argument("--no-browser", dest="browser", action="store_false",
                    help="don't open the page in the default browser at start")
    sp.add_argument("--fake", action="store_true", help="synthetic boards, for trying the page")
    sp.add_argument("--replay", metavar="FILE", help="play a recording through the dashboard instead of the boards")
    sp.add_argument("--speed", type=float, default=1.0, help="replay speed, x real time (default 1)")
    sp.set_defaults(fn=cmd_serve)
