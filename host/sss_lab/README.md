# sss_lab: experimental bearing-aware controller

A side project: can the receivers find activity better if the host tasks them from what they hear, and
where they hear it, instead of leaving them on fixed jobs? Nothing here is proven yet.

**Kept apart from `sss` on purpose.** `sss_lab` imports `sss` (the live state, the server, the start-up)
and never changes it, and `sss` never imports `sss_lab`. `sss serve` / `sss monitor` behave exactly as
before. Delete this folder, the `sss-lab` line in `pyproject.toml` and `tests/lab/` to remove it.

**Everything is bearing-aware, and nothing is decided without a bearing.** Every record is placed at the
direction the antenna pointed when it was captured; triggers compare each direction with its own usual
level; tasks hold for whole revolutions; results report directions.

## Commands

```bash
sss-lab serve --dry-run
```

`sss serve` plus the controller: every `sss serve` option works (same boards, start-up, page and
recording). `--dry-run` decides and logs but sends nothing; drop it to let the controller command the
boards. `--replay FILE --speed 10` runs it over a recording (always dry). Decisions print in the console
with their bearing (`@123`) and go into the recording as `lab start|end|result|skip|info ...` lines; the
commands it sends show in the page's "sent" list marked `(lab)`. On exit it prints, and records, the
busiest transmitters with their bearings.

```bash
sss-lab eval ../data/<recording>.sss.zst --bearing sim:6 --watcher cell-hi
```

What the rules would have done over a recording, as fast as the pipeline goes (about 10x real time on a
desktop; the Pi will be slower). Always a dry run. `--watcher cell-hi` lets the uplink rule run on a
recording made with one S3. `--verbose` also prints tasks skipped for budget.

### Bearing

| `--bearing` | Use |
| --- | --- |
| `encoder` (default) | The base board's `A,t_us,count,index_count` records. Assumed contract (the base firmware isn't written yet): `count` runs 0..cpr-1 and resets at the index pulse, `index_count` adds one per revolution. `--encoder-cpr 4096`, `--north DEG` (added so 0 is north). `serve` refuses to start without a `base` board |
| `fixed:DEG` | The bench: the antenna isn't turning. Triggers still work (per 2 s slice of time), no bearings come out of results |
| `sim:RPM[:OFFSET]` | A steady simulated rotation, to exercise the rotating behaviour without the base board. On recordings from a still antenna its bearings are meaningless, which makes it a good negative test: nothing should come out "trusted" |

Board records are timed by when they were captured: each board's `T` heartbeats map its clock onto
the Pi's (`sss.clock.ClockFit`), so USB delivery jitter doesn't smear bearings. Encoder samples are
interpolated, and extrapolated at most 0.5 s.

### Rule options

`--rules uplink-dwell,wifi-cue` (default both), `--dwell-hold 20 --dwell-revs 2` (a dwell lasts the
longer of the two), `--cue-hold 8 --cue-revs 1`.

## How it works

```
board line -> capture time -> bearing -> BearingMap   (S3 busy level per direction sector and 5 MHz block)
                                      -> Profiles     (Wi-Fi / BLE signal strength against bearing)
                                      -> the running task's records, each with its bearing
once a second: rules read the Context -> proposals -> Scheduler -> start ... hold ... undo -> result
```

- `bearing.py`: the bearing sources, and `Clocks` (capture time on the Pi's clock).
- `sky.py`:
  - `BearingMap`: 12 sectors of 30 deg. Each pass of the beam over a sector ("visit") gives one busy value
    per 5 MHz block. "Now" is the newest visit, "usual" the median of that sector's older visits
    (at least 6), so a router at 90 deg doesn't raise the bar for a phone at 250 deg.
  - `Profiles`: signal strength against bearing for every Wi-Fi transmitter and BLE device (last 3 min).
  - `estimate()`: the bearing from (bearing, level) samples: the loudest 10 deg bin refined by its
    neighbours, its contrast over the rest of the circle and the coverage. A level that changes over time
    also makes one direction look loud, so a bearing is only **trusted** when coverage >= 50 %, contrast
    >= 3 dB, and the revolutions agree: each revolution on its own (most within 30 deg), or for sparse
    records (the hopping Wi-Fi board) even against odd revolutions.
- `controller.py`: `Context` (what rules read, and `hold()`: at least N revolutions), the `Scheduler`
  (one task per board, cooldown per rule and key, 6 tasks per board per 10 min, always undo), and the
  `Controller` (feeds every line through the above; decides nothing until it has a bearing).
- `rules.py`:

| Rule | Trigger | Task | Result |
| --- | --- | --- | --- |
| `uplink-dwell` | In one sector, a 5 MHz piece of 1850-1915 MHz is >= 2 % busy and >= 3x that sector's usual. Needs two S3s | `DWELL` on the watcher (`cell-lo`) centred on that piece, for the longer of 20 s and 2 revolutions, then `DWELL,off`. The analyzer keeps scanning | The dwell's power against bearing gives the phone's direction; only the captures taken while facing it (within half the 60 deg beam) are labelled call / data / idle by `sss.dwell` |
| `wifi-cue` | In one sector, a 2.4 GHz Wi-Fi channel is >= 30 % busy and >= 3x that sector's usual | `CH,<n>` on the Wi-Fi C5 for the longer of 8 s and 1 revolution, then back to the start-up hopping. Off with `--wifi-ch` | The top 3 transmitters on that channel: frames/s, peak RSSI and the direction each is loudest in |

## Results so far

Dry runs over the 2026-11-27/28 bench recordings (one S3, antenna not turning):

- Before the bearing work (one global baseline), the uplink rule fired right after marks 2 and 5 of the
  labelled run `20261127-191404`, and the Wi-Fi cue named the NETGEAR router and its client on the big
  channel 8 surge.
- With `--bearing sim:6` over `20261128-124403` the rules still fire (now per sector), and every
  transmitter comes out "bearing unclear": correct, since the real antenna wasn't turning. Before the
  revolution cross-check a few showed false bearings at +5 to +8 dB from levels that changed over time.

Not yet seen: a real rotating antenna. That's the first real test: walk a phone or a beacon to a known
bearing and check `estimate()` finds it.

## Not done / ideas

- The base board firmware (the `A` record contract above is a proposal).
- Beamwidth (60 deg), sector size (30 deg) and the 3 dB contrast are guesses until the antenna pattern is
  measured on the turntable.
- A stare task for the base board: slow or stop the rotation on a bearing with activity (needs a base
  command interface).
- Sector dwells: dwell only while the beam crosses the target, scan the rest of the turn.
- Labelled ground truth: score each rule's triggers against marks in `eval`.
- `clip-guard` (lower the ISM gain when full-scale peaks rise), an adaptive analyzer scan, fusion of an
  uplink burst with a BLE / Wi-Fi device seen at the same bearing at the same moment.
- A lab page with a polar view (the dashboard is `sss` code, left alone).
- `eval` speed is the existing live pipeline (`sss.live` / `sss.activity`), not this package.
