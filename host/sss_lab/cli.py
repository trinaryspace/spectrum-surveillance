"""`sss-lab`: the experimental controller, kept apart from `sss`.

    sss-lab serve [any `sss serve` option] [--dry-run] [--rules ...]   the dashboard plus the controller
    sss-lab eval <recording> [--watcher cell-hi]                       what the rules would have done

`serve` is `sss serve` with a controller ticking beside it: same boards, same start-up, same page and
recording. The controller's decisions go to the console and into the recording as `lab ...` lines, and
its commands show in the page's "sent" list. Nothing in `sss` is changed or imported for writing.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from sss.live import LiveState
from sss.record import META, read_recording

from .controller import Controller, Decision, Scheduler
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
            out.append(UplinkDwell(board=watcher or "cell-lo", hold_s=args.dwell_hold, require_two=not watcher))
        elif n == "wifi-cue":
            restore = restore_hop(args)
            if restore is None:
                warn("wifi-cue off: --wifi-ch parks the Wi-Fi board on purpose")
            else:
                out.append(WifiCue(restore=restore, hold_s=args.cue_hold))
        else:
            raise SystemExit(f"unknown rule {n!r} (have: {', '.join(RULES)})")
    return out


def fmt_decision(d: Decision, clock_label: str) -> str:
    return f"{clock_label} lab {d.what:<6} {d.rule:<12} {d.board:<8} {d.text}"


def add_rule_opts(sp) -> None:
    sp.add_argument("--rules", default=",".join(RULES), help=f"comma-separated rules to run (default: all: {', '.join(RULES)})")
    sp.add_argument("--dwell-hold", type=float, default=20.0, help="seconds per uplink dwell (default 20)")
    sp.add_argument("--cue-hold", type=float, default=8.0, help="seconds the Wi-Fi board stays on a cued channel (default 8)")


# ---------------------------------------------------------------- serve


def cmd_serve(args) -> int:
    from sss.cli import _CHANNELS_RE, _keys_pressed, _open_sources, console
    from sss.record import Recorder
    from sss.serve import LiveServer, ReplayFeed
    from sss.startup import send_startup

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
        console.print("[red]no boards found[/]")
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
            recorder.meta(f"lab {d.what} {d.rule} {d.board} {d.text}")

    def send(board: str, cmd: str, *parts) -> None:
        src = sources.get(board)
        if src is None:
            return
        src.send(cmd, *parts)
        srv.note_sent([f"{board} {cmd},{','.join(str(p) for p in parts)} (lab)"])
        if recorder:
            recorder.meta(f"sent {board} {cmd},{','.join(str(p) for p in parts)} (lab)")

    ctl = Controller(build_rules(args, warn=lambda m: console.print(f"[yellow]{m}[/]")),
                     Scheduler(send, log, dry_run=dry))
    # Every board line also goes to the controller, so a task can keep the records it asked for. This wraps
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
    console.print(f"rules: {', '.join(ctl.rules) or 'none'}")
    if args.browser and not args.duration:
        import webbrowser
        webbrowser.open(srv.url)
    t_end = time.monotonic() + args.duration if args.duration else None
    try:
        while not (t_end and time.monotonic() >= t_end):
            srv.pump(0.25)
            # Only this thread changes the live state (pump), so reading it here needs no lock.
            ctl.tick(now(), srv.live)
            for k in _keys_pressed():
                if len(k) == 1 and k.isascii() and k.isalnum():
                    console.print(f"mark {k} recorded at {srv.mark(k)}")
    except KeyboardInterrupt:
        pass
    finally:
        ctl.stop(now(), srv.live)      # every board back to its start-up job before the ports close
        srv.stop()
        if recorder:
            console.print(f"recorded {recorder.lines} lines to {recorder.path}")
    return 0


# ---------------------------------------------------------------- eval


def evaluate(path: str, args, out=print) -> list[Decision]:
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

    ctl = Controller(build_rules(args, warn=out), Scheduler(lambda *a: None, log, dry_run=True))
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
        ctl.tick(h, live)
    if last is not None:
        ctl.stop(last, live)
    return decisions


def cmd_eval(args) -> int:
    if not Path(args.file).is_file():
        print(f"no such recording: {args.file}", file=sys.stderr)
        return 1
    print(f"dry run of {', '.join(n for n in args.rules.split(','))} over {args.file}"
          + (f" (uplink rule watching {args.watcher})" if args.watcher else ""))
    ds = evaluate(args.file, args)
    starts = [d for d in ds if d.what == "start"]
    by_rule: dict[str, int] = {}
    for d in starts:
        by_rule[d.rule] = by_rule.get(d.rule, 0) + 1
    print(f"{len(starts)} tasks" + (": " + ", ".join(f"{r} {n}" for r, n in by_rule.items()) if by_rule else ""))
    print("Results are what the boards sent during each window; in a dry run no board was actually moved.")
    return 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    from sss.serve import add_serve_parser

    p = argparse.ArgumentParser(prog="sss-lab", description="Experimental controller for the spectrum receivers")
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
