# State ledger — wilkinson-1x4-0p8-6g-meander-ufl-pad6 (FINAL BOARD)

<!-- One line per event. Written by the agent after every stage and gate; a resumed
     session reads this file first. Machine state lives in results/state/*.json. -->

## Locked parameters
- Divider: the inline 1x4 meandered tree `wilkinson-1x4-0p8-6g-meander` (physical_from), isolation resistors
  rounded to E96: level A 124 / 267 / 536 / 274, level B (x2) 133 / 205 / 267 / 232 ohm (0402, 1 %).
- 6 dB Pi pad per output: 150 / 37.4 / 150 ohm (0402), shunts 1.5 mm apart around the series R, each shunt to a
  1.4 mm ground pad with one via.
- U.FL (Hirose U.FL-R-SMT-1) at all 5 ports, 2 ground vias per ground pad. Vias: 0.7 mm hole, 24 AWG wire,
  solder-filled (28 total). Board RO4350B 20 mil, bottom solid GND. Board 62.9 x 40.4 mm.
- Acceptance as the inline design, split window moved to -12 +- 1 dB (divider + pad).

## Decisions
- 2026-11-11 — "That design meets my specs. If I wanted to add a 6 dB Pi attenuator pad (additional isolation,
  input protection) at the output of each leg what values would I use?" -> 150 / 37.4 ohm (6.01 dB) — user/agent.
- 2026-11-11 — "yup add the pads for the attenuators, resim one more time, let me review the layout a final time,
  and then tell me how to export schematic and the layout to Kicad so i can design the board" — user.
- 2026-11-11 — pad geometry: first layout spread the shunts 3.4 mm apart -> pad S11 only -24 dB at 6 GHz (outputs
  -21.7 physical). Shunts against the series R (1.0 mm apart) -> -30.9; then 1.5 mm apart for hand-solder
  clearance (0402 bodies ~0.3 mm apart) -> output match -28.4 dB physical. Kept 1.5 mm.
- 2026-11-11 — EM port names for the pad resistors Rp<k>s1/s2/s3: the ADS EM symbol lists pins alphabetically;
  the first names (sh1/se/sh2) were caught by the co-sim wiring check before any result was reported.
- 2026-11-11 — KiCad: `ads-agent export-kicad` writes kicad/ from the same geometry as EM (connector shell strap
  is model-only and is not exported).

## Stage log
- 2026-11-11 — ideal — PASS 15/15 — split -12.04...-12.06 dB; ADS == nodal model (with pads) 8.4e-7.
- 2026-11-11 — physical — PASS 15/15 (reused values, E96) — S11 -17.74, outputs -28.43, S32 -28.89, across
  -33.79, split -12.17...-12.65 dB.
- 2026-11-11 — em — PASS 15/15 (Momentum 77 ports, 21 adaptive samples, 182 s; 5 U.FL + 24 R + 28 vias) —
  S11 -15.81 @ 1.14 GHz, outputs -19.92...-19.99 @ 6 GHz, S32/S54 -26.78 @ 0.8 GHz, across -32.86...-32.93,
  split -12.26...-12.89 dB. Passive, reciprocal; ADS co-sim == Python reduction 1.1e-3.
- 2026-11-11 — export-kicad — PASS — ERC 0 errors; schematic netlist == board pads 58/58; DRC 0 unconnected,
  0 schematic-parity issues; 8 courtyard overlaps (the pads, intended) + 20 silkscreen warnings.

## Review gate
- 2026-11-11 — pass (EM before the visual review, at the user's request) — "add the pads for the attenuators,
  resim one more time, let me review the layout a final time".
- 2026-11-11 — final visual review: pass — "Wilkinson layout looks good. Kicad looks good too."

## Pitfalls / surprises
- Input match margin is 0.8 dB before the U.FL body's own VSWR (<= 1.3 / 1.4) — expect S11 near -15 dB measured.
- Resistors are ideal in every model; thin-film 0402 recommended (536 ohm part most sensitive).
- Do not reroute or "clean up" the RF copper in KiCad: it is the simulated geometry.
