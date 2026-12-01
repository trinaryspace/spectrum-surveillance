"""`sss-lab`: the experimental controller, kept apart from `sss`.

    sss-lab serve [any `sss serve` option] [--bearing ...] [--dry-run] [--rules ...]
    sss-lab eval <recording> [--bearing ...] [--watcher cell-hi]

`serve` is `sss serve` with a controller ticking beside it: same boards, same start-up, same page and
recording. The controller's decisions go to the console and into the recording as `lab ...` lines, and
its commands show in the page's "sent" list. Nothing in `sss` is changed.

Everything is bearing-aware and nothing is decided without a bearing. `--bearing encoder` (default) reads
the base board's `A` records; on the bench use `fixed:DEG`, and `sim:RPM[:OFFSET]` to try the rotating
behaviour without the base board.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from sss.live import LiveState
from sss.record import META, read_recording

from .bearing import EncoderBearing, parse_source
from .controller import Context, Controller, Decision, Scheduler
from .rules import UplinkDwell, WifiCue

RULES = ("uplink-dwell", "wifi-cue")


def restore_hop(args) -> tuple | None:
    """The Wi-Fi command that puts back what start-up set, or None when the board is parked on purpose."""
    if getattr(args, "wifi_ch", None):
        return None
    channels = getattr(args, "channels", "ALL")
    if getattr(args, "ahop", None):
        lo, _, hi = str(args.ahop).partition(":")
        return ("AHOP", lo, hi or lo, channels)
    if getattr(args, "hop", None):
        return ("HOP", args.hop, channels)
    return ("AHOP", 100, 1000, "ALL")      # the board's boot default, which start-up leaves in place


def build_rules(args, warn=print) -> list:
    names = [n.strip() for n in args.rules.split(",") if n.strip()]
    out = []
    for n in names:
        if n == "uplink-dwell":
            watcher = getattr(args, "watcher", None)
            out.append(UplinkDwell(board=watcher or "cell-lo", hold_s=args.dwell_hold, revs=args.dwell_revs,
                                   require_two=not watcher))
        elif n == "wifi-cue":
            restore = restore_hop(args)
            if restore is None:
                warn("wifi-cue off: --wifi-ch parks the Wi-Fi board on purpose")
            else:
                out.append(WifiCue(restore=restore, hold_s=args.cue_hold, revs=args.cue_revs))
        else:
            raise SystemExit(f"unknown rule {n!r} (have: {', '.join(RULES)})")
    return out


def build_bearing(args):
    try:
        return parse_source(args.bearing, cpr=args.encoder_cpr, north=args.north)
    except ValueError as e:
        raise SystemExit(str(e)) from None


def fmt_decision(d: Decision, clock_label: str) -> str:
    where = f"@{d.bearing:3.0f}" if d.bearing is not None else "    "
    return f"{clock_label} lab {d.what:<6} {d.rule:<12} {d.board:<8} {where} {d.text}"


def add_rule_opts(sp) -> None:
    sp.add_argument("--bearing", default="encoder", metavar="encoder|fixed:DEG|sim:RPM[:OFF]",
                    help="where the antenna points: the base board's encoder (default), a fixed bearing (bench), "
                         "or a simulated rotation")
    sp.add_argument("--encoder-cpr", type=int, default=4096, help="encoder counts per revolution (default 4096)")
    sp.add_argument("--north", type=float, default=0.0, help="degrees added to the encoder angle so 0 is north")
    sp.add_argument("--rules", default=",".join(RULES), help=f"comma-separated rules to run (default: all: {', '.join(RULES)})")
    sp.add_argument("--dwell-hold", type=float, default=20.0, help="shortest uplink dwell in seconds (default 20)")
    sp.add_argument("--dwell-revs", type=float, default=2.0, help="and at least this many revolutions (default 2)")
    sp.add_argument("--cue-hold", type=float, default=8.0, help="shortest Wi-Fi cue in seconds (default 8)")
    sp.add_argument("--cue-revs", type=float, default=1.0, help="and at least this many revolutions (default 1)")


# ---------------------------------------------------------------- serve


def cmd_serve(args) -> int:
    from sss.cli import _CHANNELS_RE, _keys_pressed, _open_sources, console
    from sss.record import Recorder
    from sss.serve import LiveServer, ReplayFeed
    from sss.startup import send_startup

    if not _CHANNELS_RE.match(args.channels):
        console.print("[red]--channels must be ALL, 24, 5 or a list like 1:6:11[/]")
        return 2
    bearing = build_bearing(args)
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
        console.print("[red]no boards found[/]")
        return 1
    if isinstance(bearing, EncoderBearing) and bearing.board not in sources:
        for s in sources.values():
            s.close()
        console.print(f"[red]no '{bearing.board}' board: the lab decides nothing without a bearing. On the bench use "
                      "--bearing fixed:<deg>, or --bearing sim:<rpm> to try a rotating antenna.[/]")
        return 1
    dry = args.dry_run or feed is not None
    record = args.record if args.record is not None else not args.fake
    recorder = Recorder(data_dir=args.data) if record and not feed else None
    try:
        if feed:
            srv = LiveServer(sources, None, host=args.host, port=args.port, window_s=args.window, bin_s=args.bin,
                             clock=feed.now, name="lab replay of " + Path(args.replay).name)
        else:
            srv = LiveServer(sources, recorder, host=args.host, port=args.port, window_s=args.window, bin_s=args.bin)
    except OSError as e:
        for s in sources.values():
            s.close()
        if recorder:
            recorder.close()
            recorder.path.unlink(missing_ok=True)
        console.print(f"[red]can't listen on {args.host}:{args.port} ({e}). Close the other server or pick --port.[/]")
        return 1

    t0 = srv.clock()

    def now() -> int:
        # A fast replay can run ahead of what the live state has processed: go by the newest line seen.
        return (srv.live.act.now_ns or t0) if feed else srv.clock()

    def label(now_ns: int) -> str:
        return time.strftime("%H:%M:%S") if not feed else f"+{(now_ns - t0) / 1e9:7.1f}s"

    def log(d: Decision) -> None:
        console.print(fmt_decision(d, label(d.t_ns)), style="cyan" if d.what != "skip" else "dim", highlight=False)
        if recorder:
            b = "" if d.bearing is None else f" bearing={d.bearing:.0f}"
            recorder.meta(f"lab {d.what} {d.rule} {d.board}{b} {d.text}")

    def send(board: str, cmd: str, *parts) -> None:
        src = sources.get(board)
        if src is None:
            return
        src.send(cmd, *parts)
        srv.note_sent([f"{board} {cmd},{','.join(str(p) for p in parts)} (lab)"])
        if recorder:
            recorder.meta(f"sent {board} {cmd},{','.join(str(p) for p in parts)} (lab)")

    ctx = Context(srv.live, bearing)
    ctl = Controller(build_rules(args, warn=lambda m: console.print(f"[yellow]{m}[/]")),
                     Scheduler(send, log, dry_run=dry), ctx)
    # Every board line also goes to the controller (bearing, per-direction map, task records). This wraps
    # this server's own LiveState instance; sss.live itself is untouched.
    live_feed = srv.live.feed

    def feed_both(host_ns, rx_id, line):
        live_feed(host_ns, rx_id, line)
        ctl.on_line(host_ns, rx_id, line)

    srv.live.feed = feed_both
    srv.start()
    if feed:
        console.print(f"lab replay of {args.replay} at {feed.speed:g}x (dry run)   serving {srv.url}   Ctrl-C to quit")
    else:
        srv.note_sent(send_startup(args, sources, recorder, warn=lambda m: console.print(f"[yellow]{m}[/]")))
        console.print(f"lab serving {srv.url}{'   DRY RUN: deciding, not sending' if dry else ''}  "
                      f"({'recording to ' + str(recorder.path) if recorder else 'not recording'})   Ctrl-C to quit")
    console.print(f"rules: {', '.join(ctl.rules) or 'none'}   bearing: {bearing.describe()}")
    if recorder:
        recorder.meta(f"lab bearing-source {bearing.describe()}")
    if args.browser and not args.duration:
        import webbrowser
        webbrowser.open(srv.url)
    t_end = time.monotonic() + args.duration if args.duration else None
    try:
        while not (t_end and time.monotonic() >= t_end):
            srv.pump(0.25)
            # Only this thread changes the live state (pump), so reading it here needs no lock.
            ctl.tick(now())
            for k in _keys_pressed():
                if len(k) == 1 and k.isascii() and k.isalnum():
                    console.print(f"mark {k} recorded at {srv.mark(k)}")
    except KeyboardInterrupt:
        pass
    finally:
        ctl.stop(now())                    # every board back to its start-up job before the ports close
        table = ctl.bearing_table()
        if table:
            console.print("bearings (last 3 min):", highlight=False)
            for row in table:
                console.print("  " + row, highlight=False)
                if recorder:
                    recorder.meta("lab bearing " + row)
        srv.stop()
        if recorder:
            console.print(f"recorded {recorder.lines} lines to {recorder.path}")
    return 0


# ---------------------------------------------------------------- eval


def evaluate(path: str, args, out=print) -> tuple[list[Decision], Controller]:
    """Feed a recording through the live state and the rules as fast as possible (always a dry run)."""
    live = LiveState()
    decisions: list[Decision] = []
    wall_off = None
    t0 = None

    def label(t_ns: int) -> str:
        if wall_off is not None:
            return time.strftime("%H:%M:%S", time.localtime((t_ns + wall_off) / 1e9))
        return f"+{(t_ns - (t0 or t_ns)) / 1e9:7.1f}s"

    def log(d: Decision) -> None:
        decisions.append(d)
        if d.what != "skip" or getattr(args, "verbose", False):
            out(fmt_decision(d, label(d.t_ns)))

    ctl = Controller(build_rules(args, warn=out), Scheduler(lambda *a: None, log, dry_run=True),
                     Context(live, build_bearing(args)))
    last = None
    for h, rx, ln in read_recording(path, include_meta=True):
        if t0 is None:
            t0 = h
        last = h
        if rx == META:
            if ln.startswith("start wall_ns="):
                kv = dict(p.split("=", 1) for p in ln.split() if "=" in p)
                try:
                    wall_off = int(kv["wall_ns"]) - int(kv["mono_ns"])
                except (KeyError, ValueError):
                    pass
            elif ln.startswith("mark "):
                parts = ln.split()
                live.mark(h, parts[1] if len(parts) > 1 else "?", parts[2] if len(parts) > 2 else "")
                out(f"{label(h)} mark {parts[1] if len(parts) > 1 else '?'}")
            continue
        live.feed(h, rx, ln)
        ctl.on_line(h, rx, ln)
        ctl.tick(h)
    if last is not None:
        ctl.stop(last)
    return decisions, ctl


def cmd_eval(args) -> int:
    if not Path(args.file).is_file():
        print(f"no such recording: {args.file}", file=sys.stderr)
        return 1
    print(f"dry run of {args.rules} over {args.file}, bearing {build_bearing(args).describe()}"
          + (f", uplink rule watching {args.watcher}" if args.watcher else ""))
    ds, ctl = evaluate(args.file, args)
    if not ctl.had_bearing:
        print("No bearing in this recording (no base board): nothing was decided. Try --bearing fixed:<deg> or "
              "--bearing sim:<rpm>.")
        return 0
    starts = [d for d in ds if d.what == "start"]
    by_rule: dict[str, int] = {}
    for d in starts:
        by_rule[d.rule] = by_rule.get(d.rule, 0) + 1
    print(f"{len(starts)} tasks" + (": " + ", ".join(f"{r} {n}" for r, n in by_rule.items()) if by_rule else ""))
    table = ctl.bearing_table()
    if table:
        print("Bearings at the end (last 3 min):")
        for row in table:
            print("  " + row)
    print("Results are what the boards sent during each window; in a dry run no board was actually moved.")
    return 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    from sss.serve import add_serve_parser

    p = argparse.ArgumentParser(prog="sss-lab", description="Experimental bearing-aware controller for the receivers")
    sub = p.add_subparsers(dest="cmd", required=True)

    def probing(sp):
        sp.add_argument("--probe-timeout", type=float, default=2.5, help="seconds to wait for H per port")
        sp.add_argument("--all-ports", action="store_true", help="probe every serial port, not just ESP/Zephyr VIDs")

    # `sss serve`'s own options, so the two can't drift apart; then the lab's.
    add_serve_parser(sub, probing)
    sp = sub.choices["serve"]
    sp.description = "sss serve plus the experimental controller"
    sp.add_argument("--dry-run", action="store_true", help="decide and log, but send nothing (always on with --replay)")
    add_rule_opts(sp)
    sp.set_defaults(fn=cmd_serve)

    sp = sub.add_parser("eval", help="what the rules would have done over a recording (dry run, as fast as possible)")
    sp.add_argument("file")
    sp.add_argument("--watcher", metavar="RX",
                    help="the board the uplink rule watches; set it (e.g. cell-hi) to try the rule on a one-S3 recording")
    sp.add_argument("--verbose", action="store_true", help="also print skipped tasks (budget used)")
    add_rule_opts(sp)
    sp.set_defaults(fn=cmd_eval)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except AttributeError:
            pass
    return args.fn(args)
