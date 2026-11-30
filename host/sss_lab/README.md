# sss_lab: experimental controller

A side project: can the receivers find activity better if the host tasks them from what they hear,
instead of leaving them on fixed jobs? Nothing here is proven yet.

**Kept apart from `sss` on purpose.** `sss_lab` imports `sss` (the live state, the server, the start-up)
and never changes it, and `sss` never imports `sss_lab`. `sss serve` / `sss monitor` behave exactly as
before. Delete this folder, the `sss-lab` line in `pyproject.toml` and `tests/lab/` to remove it.

## Commands

```bash
sss-lab eval ../data/<recording>.sss.zst --watcher cell-hi
```

What the rules would have done over a recording, as fast as the pipeline goes (about 10x real time on
a desktop; the Pi will be slower). Always a dry run. `--watcher cell-hi` lets the uplink rule run on a
recording made with one S3 that scanned the PCS uplink; with two S3s, leave it out (it watches
`cell-lo`). `--verbose` also prints tasks skipped for budget.

```bash
sss-lab serve --dry-run
```

`sss serve` plus the controller: every `sss serve` option works (same boards, start-up, page and
recording). `--dry-run` decides and logs but sends nothing; drop it to let the controller command the
boards. `--replay FILE --speed 10` runs it over a recording (always dry). Decisions print in the console
and go into the recording as `lab start|end|result|skip ...` metadata lines; commands it sends show in
the page's "sent" list marked `(lab)`.

Shared options: `--rules uplink-dwell,wifi-cue` (default both), `--dwell-hold 20`, `--cue-hold 8`.

## How it works

`controller.py`: rules read the live state once a second and propose a **task**: a board, start
commands, a hold time, and end commands that undo them. The **scheduler** runs a proposal only if:

- the board has no task running (one task per board),
- the same rule and key (channel, band) isn't cooling down after its last task,
- the board has had fewer than 6 tasks in the last 10 minutes.

When the hold time ends, or the program stops (Ctrl-C included), the end commands put the board back
to its start-up job. A task can keep its board's records of given types (`P` for a dwell, `W` for Wi-Fi)
and the rule turns them into a result line.

`rules.py`:

| Rule | Trigger | Task | Result |
| --- | --- | --- | --- |
| `uplink-dwell` | A 5 MHz piece of 1850-1915 MHz on the watcher (`cell-lo`) is >= 2% busy and >= 3x its own usual level (after ~30 s of baseline). Needs two S3s | `DWELL,<f>,20,20` on `cell-lo`, centred on that piece (kept inside the band), then `DWELL,off`. The analyzer keeps scanning | call / data / idle per 2 s window from `sss.dwell`, and the majority |
| `wifi-cue` | The dashboard's 2.4 GHz surge event (S3 sees a channel >= 30% busy and >= 3x usual) | `CH,<n>` on the Wi-Fi C5 for 8 s, then back to the start-up hopping (`AHOP,100,1000,ALL`, or your `--ahop` / `--hop`). Off with `--wifi-ch` | the top 3 transmitters heard on that channel, frames/s and RSSI |

## First results (dry runs over the 2026-11-27/28 bench recordings, one S3, `--watcher cell-hi`)

- `20261127-191404` (the labelled run): the uplink rule fired twice, at 19:18:11 (after mark 2) and
  19:20:59 (2 s after mark 5). Check those against what the marks meant.
- `20261128-124403`: five uplink dwells in 6 minutes, pieces at 1850-1855, 1875-1880 and 1905-1910 MHz,
  7-29x their usual level. Unknown whether these were real phones.
- `20261128-000156` and `-123158`: the Wi-Fi cue fired on channel 8 surges and named the NETGEAR router
  and its client at 300+ frames/s during the big one. A few cues on weak channels (6, 9, 13) heard only
  -90 dBm devices or nothing: the surge threshold may be too low for those, or the source isn't Wi-Fi.

In a dry run the boards weren't moved, so the Wi-Fi results are only what the hopping board happened to
hear, and dwells return no captures. Real results need `sss-lab serve` without `--dry-run`.

## Not done / ideas

- Not run against real boards yet (needs the second S3 for `uplink-dwell`).
- Labelled ground truth: record a session with marks (phone call, upload, idle) and score each rule's
  triggers against the marks in `eval`, instead of reading the log by eye.
- `clip-guard`: lower the ISM gain when full-scale peaks rise mid-run, raise it again later.
- Adaptive analyzer scan: revisit hot 40 MHz steps more often than cold ones (an AHOP for the S3).
- Fusion: link an uplink burst to a BLE / Wi-Fi device that appears at the same moment.
- Once bearings exist: slow the rotation over a bearing with activity.
- `eval` speed is the existing live pipeline (`sss.live` / `sss.activity`, ~93% of the time), not this
  package.
