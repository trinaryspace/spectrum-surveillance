# Slide figures — 1-to-4 Wilkinson divider, 0.8–6 GHz

16:9, PNG for slides (200 dpi / 2560 px wide) and SVG where vector is available (PowerPoint and
Google Slides accept SVG). 3D renders have transparent backgrounds.

| File | Suggested caption |
|---|---|
| 01_insertion_loss.png/.svg | Each output receives −12.3 to −12.9 dB across 0.8–6 GHz (−6 dB split + 6 dB pad), full-board EM |
| 02_return_loss.png/.svg | Input match −15.8 dB, outputs −19.9 dB worst in band |
| 03_isolation.png/.svg | Outputs isolated by 26.8 dB or more across the band |
| 04_results_table.png/.svg | Passes 15/15 at every design stage: ideal → physical → full-board EM |
| 05_ufl_via_study.png/.svg | U.FL footprint: ground vias essential, their size barely matters on 20 mil RO4350B |
| 10_board_3d_top.png | Board, 62.9 × 40.4 mm, RO4350B 0.508 mm: 24 × 0402 resistors, 5 × U.FL |
| 11_board_3d_angled.png | Same board, angled 3D view |
| 12_board_3d_bottom.png | Bottom: solid ground plane with 28 ground vias (mirrored view) |
| 13_layout_top_copper.svg | Top copper and outline (vector) |
| 14_schematic.svg / .pdf | Schematic (KiCad) |
| 15_board_layout_labelled.png | Layout with every resistor labelled by value; tan = RF copper, blue = ground |

Regenerate the plots after a new simulation with `make_figures.py` (ads-agent venv Python);
the renders come from `kicad-cli pcb render` on `../kicad/*.kicad_pcb`.
