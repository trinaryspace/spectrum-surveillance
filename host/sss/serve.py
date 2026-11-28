"""`sss serve`: the report page, live. Reads the boards like `sss monitor`, keeps a rolling window
of binned data (sss.report.Binner) and serves it to a browser.

    GET  /           the page (polls data.json every 2 s)
    GET  /data.json  the current window
    POST /mark       {"key": "1"} -> a mark in the recording and on the page

Binds to 127.0.0.1 unless --host says otherwise: the page has no authentication.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .record import META, Recorder
from .report import Binner, page_html


def send_startup(args, sources: dict, recorder, warn=print) -> list[str]:
    """The start-up commands `sss monitor` sends (--ahop/--hop/--wifi-ch, --cell-*). Returns what was sent."""
    sent = []

    def to(src, cmd, *parts):
        src.send(cmd, *parts)
        text = f"{src.info.rx_id} {cmd},{','.join(str(p) for p in parts)}"
        sent.append(text)
        if recorder:
            recorder.meta(f"sent {text}")

    wifi = sources.get("wifi")
    channels = getattr(args, "channels", "ALL")
    for opt, value, cmd in (("--ahop", getattr(args, "ahop", None), "AHOP"),
                            ("--hop", getattr(args, "hop", None), "HOP"),
                            ("--wifi-ch", getattr(args, "wifi_ch", None), "CH")):
        if value is None or value is False:
            continue
        if wifi is None:
            warn(f"{opt} given but no wifi board found")
        elif cmd == "AHOP":
            lo, _, hi = str(value).partition(":")
            to(wifi, "AHOP", lo, hi or lo, channels)
        elif cmd == "HOP":
            to(wifi, "HOP", value, channels)
        else:
            to(wifi, "CH", value)
    cells = [src for rx, src in sources.items() if rx.startswith("cell")]
    for opt, value, cmd in (("--cell-gain", getattr(args, "cell_gain", None), "GAIN"),
                            ("--cell-duty", getattr(args, "cell_duty", None), "DUTY"),
                            ("--cell-scan", getattr(args, "cell_scan", None), "SCAN")):
        if value is None:
            continue
        if not cells:
            warn(f"{opt} given but no cell board found")
        for src in cells:
            to(src, cmd, *(value.split(":") if cmd == "SCAN" else [value]))
    return sent


class LiveServer:
    """Boards -> recorder + rolling Binner; an HTTP server in a thread. start() / run_until() / stop()."""

    def __init__(self, sources: dict, recorder: Recorder | None, host: str = "127.0.0.1", port: int = 8765,
                 window_s: float = 600.0, bin_s: float = 2.0):
        self.sources = sources
        self.recorder = recorder
        self.lock = threading.Lock()
        self.binner = Binner(bin_s=bin_s, window_s=window_s)
        self.binner.name = recorder.path.name if recorder else "not recording"
        self.binner.wall_off = time.time_ns() - time.monotonic_ns()
        for rx_id, s in sources.items():
            i = s.info
            line = f"board rx_id={rx_id} port={i.device} serial={i.serial_number} fw={i.fw_version} mac={i.mac}"
            self.binner.feed(time.monotonic_ns(), META, line)
            if recorder:
                recorder.meta(line)
        self.q: queue.Queue = queue.Queue(maxsize=200_000)
        self.stop_ev = threading.Event()
        self.threads = [threading.Thread(target=s.run, args=(self.q, self.stop_ev), daemon=True, name=f"rx-{rx}")
                        for rx, s in sources.items()]
        self.httpd = ThreadingHTTPServer((host, port), self._handler())
        self.httpd.daemon_threads = True
        self.http_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="http")

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/"

    def note_sent(self, sent: list[str]) -> None:
        with self.lock:
            for s in sent:
                self.binner.feed(time.monotonic_ns(), META, f"sent {s}")

    def mark(self, key: str) -> str:
        stamp = time.strftime("%H:%M:%S")
        now = time.monotonic_ns()
        with self.lock:
            if self.recorder:
                self.recorder.meta(f"mark {key} {stamp}")
            self.binner.mark(now, key, stamp)
        return stamp

    def snapshot(self) -> dict:
        with self.lock:
            return self.binner.to_dict()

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
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    body = page_html(None, "live", "Live spectrum").encode("utf-8")
                    self._send(200, body, "text/html; charset=utf-8")
                elif path == "/data.json":
                    body = json.dumps(srv.snapshot(), separators=(",", ":"), allow_nan=False).encode("utf-8")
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
                    if self.recorder:
                        self.recorder.write(h, rx, ln)
                    self.binner.feed(h, rx, ln)
        if self.recorder:
            self.recorder.maybe_flush()

    def stop(self) -> None:
        self.stop_ev.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        for s in self.sources.values():
            s.close()
        if self.recorder:
            self.recorder.close()


def cmd_serve(args) -> int:
    from .cli import _CHANNELS_RE, _open_sources, console
    if not _CHANNELS_RE.match(args.channels):
        console.print("[red]--channels must be ALL, 24, 5 or a list like 1:6:11[/]")
        return 2
    sources = _open_sources(args)
    if not sources:
        console.print("[red]no boards found[/]")
        return 1
    record = args.record if args.record is not None else not args.fake
    recorder = Recorder(data_dir=args.data) if record else None
    srv = LiveServer(sources, recorder, host=args.host, port=args.port, window_s=args.window, bin_s=args.bin)
    srv.start()
    srv.note_sent(send_startup(args, sources, recorder, warn=lambda m: console.print(f"[yellow]{m}[/]")))
    console.print(f"serving {srv.url}  ({'recording to ' + str(recorder.path) if recorder else 'not recording'})"
                  "   Ctrl-C to quit")
    t_end = time.monotonic() + args.duration if args.duration else None
    try:
        while not (t_end and time.monotonic() >= t_end):
            srv.pump(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()
        if recorder:
            console.print(f"recorded {recorder.lines} lines to {recorder.path}")
    return 0


def add_serve_parser(sub, probing) -> None:
    from .cli import _cell_duty, _cell_gain
    sp = sub.add_parser("serve", help="live browser view of all boards (the report page, updating)")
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
    sp.add_argument("--cell-scan", metavar="LO:HI[:STEP]", help="send SCAN,<LO>,<HI>[,<STEP>] to cell boards at start")
    sp.add_argument("--cell-gain", type=_cell_gain, metavar="N|auto", help="send GAIN to cell boards at start")
    sp.add_argument("--cell-duty", type=_cell_duty, metavar="DBFS|auto", help="send DUTY to cell boards at start")
    sp.add_argument("--duration", type=float, help="exit after S seconds")
    sp.add_argument("--fake", action="store_true", help="synthetic boards, for trying the page")
    sp.set_defaults(fn=cmd_serve)
