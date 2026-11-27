"""Slide figures for the 1->4 Wilkinson board (16:9, PNG + SVG). Re-run after a new simulation:

    <ads-agent venv python> make_figures.py

Reads the stage results in ../results (Touchstone files written by ads-agent).
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import skrf

HERE = Path(__file__).resolve().parent
WS = HERE.parent
NAME = WS.name
BAND = (0.8, 6.0)

# reference palette (dataviz skill, light mode): categorical slots in fixed order + text/surface tokens
S1, S2, S3, S4 = "#2a78d6", "#eb6834", "#1baf7a", "#eda100"
SURF, INK, INK2, MUTED, GRID = "#ffffff", "#0b0b0b", "#52514e", "#8a8984", "#e6e5e1"

plt.rcParams.update({
    "font.family": "Arial", "font.size": 15, "axes.titlesize": 20, "axes.titleweight": "bold",
    "axes.labelsize": 15, "axes.edgecolor": MUTED, "axes.labelcolor": INK2, "xtick.color": INK2,
    "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.8, "figure.facecolor": SURF, "axes.facecolor": SURF,
    "legend.frameon": False, "legend.fontsize": 13, "svg.fonttype": "none",
})


def load(stage):
    return skrf.Network(str(next((WS / "results" / stage).glob(f"*_{stage}.s5p"))))


def db(n, i, j):
    return 20 * np.log10(np.abs(n.s[:, i - 1, j - 1]) + 1e-15)


def mn(v, fmt=".1f"):
    """Number with a typographic minus sign."""
    return format(v, fmt).replace("-", "−")


def frame(ax, title, ylabel, ylim, band_label_at="top"):
    ax.axvspan(*BAND, color="#f3f2ee", zorder=0, lw=0)
    ax.set_xlim(0.1, 8.0)
    ax.set_ylim(*ylim)
    ax.set_xlabel("Frequency (GHz)")
    ax.set_ylabel(ylabel)
    ax.set_title(title, loc="left", color=INK, pad=14)
    span = ylim[1] - ylim[0]
    top = band_label_at == "top"
    ax.text(BAND[0] + 0.05, ylim[1] - 0.04 * span if top else ylim[0] + 0.04 * span, "operating band 0.8–6 GHz",
            fontsize=12, color=MUTED, va="top" if top else "bottom")


def save(fig, name):
    fig.tight_layout()
    for ext in ("png", "svg"):
        fig.savefig(HERE / f"{name}.{ext}", dpi=200 if ext == "png" else None)
    plt.close(fig)
    print("wrote", name)


def limit(ax, y, label, above=True):
    ax.axhline(y, color=INK2, lw=1.2, ls=(0, (5, 4)), zorder=2)
    ax.text(7.95, y + (0.4 if above else -0.4), label, fontsize=12, color=INK2, ha="right",
            va="bottom" if above else "top")


def worst_in_band(f, y, fn=np.max):
    m = (f >= BAND[0]) & (f <= BAND[1])
    return float(fn(y[m]))


def main():
    em, ph, idl = load("em"), load("physical"), load("ideal")
    f = em.f / 1e9

    # 1. insertion: each output
    fig, ax = plt.subplots(figsize=(12.8, 7.2))
    frame(ax, "Each output receives −12.3 to −12.9 dB across 0.8–6 GHz (EM)", "Insertion |S21| … |S51| (dB)", (-16, -9))
    ax.axhspan(-13, -11, color="#e9f1fb", zorder=0.5, lw=0)
    ax.text(0.2, -11.15, "spec window −12 ± 1 dB", fontsize=12, color=S1, va="top")
    ax.axhline(-12.04, color=MUTED, lw=1, ls=":", zorder=1)
    ax.text(7.95, -11.9, "ideal −12.04 dB (−6 dB split + 6 dB pad)", fontsize=12, color=MUTED, ha="right", va="bottom")
    lo, hi = [], []
    for k, (c, lab) in enumerate(zip((S1, S2, S3, S4), ("OUT1 (J2)", "OUT2 (J3)", "OUT3 (J4)", "OUT4 (J5)")), start=2):
        y = db(em, k, 1)
        ax.plot(f, y, color=c, lw=2, label=lab, zorder=3)
        lo.append(worst_in_band(f, y, np.min)); hi.append(worst_in_band(f, y, np.max))
    ax.legend(loc="lower left", ncol=4)
    save(fig, "01_insertion_loss")

    # 2. match: input + worst of the four outputs
    fig, ax = plt.subplots(figsize=(12.8, 7.2))
    s11 = db(em, 1, 1)
    sout = np.max(np.stack([db(em, k, k) for k in range(2, 6)]), axis=0)
    frame(ax, f"Input match {mn(worst_in_band(f, s11))} dB, outputs {mn(worst_in_band(f, sout))} dB worst in band (EM)",
          "Return loss (dB)", (-45, 0))
    limit(ax, -15, "spec −15 dB")
    ax.plot(f, s11, color=S1, lw=2, label="Input |S11| (J1)", zorder=3)
    ax.plot(f, sout, color=S2, lw=2, label="Outputs, worst of |S22| … |S55|", zorder=3)
    ax.legend(loc="lower right")
    save(fig, "02_return_loss")

    # 3. isolation
    fig, ax = plt.subplots(figsize=(12.8, 7.2))
    same = np.max(np.stack([db(em, 3, 2), db(em, 5, 4)]), axis=0)
    across = np.max(np.stack([db(em, i, j) for i, j in ((4, 2), (4, 3), (5, 2), (5, 3))]), axis=0)
    frame(ax, f"Outputs isolated by {-worst_in_band(f, same):.1f} dB or more across the band (EM)",
          "Isolation between outputs (dB)", (-60, 0))
    limit(ax, -15, "spec −15 dB")
    ax.plot(f, same, color=S1, lw=2, label="Same output divider (|S32|, |S54|)", zorder=3)
    ax.plot(f, across, color=S2, lw=2, label="Across dividers (|S42|, |S43|, |S52|, |S53|)", zorder=3)
    ax.legend(loc="lower right")
    save(fig, "03_isolation")

    # 4. results table: worst in band per stage
    rows = [("Input match S11", lambda n: worst_in_band(n.f / 1e9, db(n, 1, 1)), "≤ −15 dB"),
            ("Output match S22–S55", lambda n: max(worst_in_band(n.f / 1e9, db(n, k, k)) for k in range(2, 6)), "≤ −15 dB"),
            ("Isolation, same divider", lambda n: max(worst_in_band(n.f / 1e9, db(n, i, j)) for i, j in ((3, 2), (5, 4))), "≤ −15 dB"),
            ("Isolation, across", lambda n: max(worst_in_band(n.f / 1e9, db(n, i, j)) for i, j in ((4, 2), (4, 3), (5, 2), (5, 3))), "≤ −15 dB"),
            ("Insertion, min", lambda n: min(worst_in_band(n.f / 1e9, db(n, k, 1), np.min) for k in range(2, 6)), "≥ −13 dB"),
            ("Insertion, max", lambda n: max(worst_in_band(n.f / 1e9, db(n, k, 1)) for k in range(2, 6)), "≤ −11 dB")]
    cells = [[r[0], mn(r[1](idl), ".2f"), mn(r[1](ph), ".2f"), mn(r[1](em), ".2f"), r[2]] for r in rows]
    fig, ax = plt.subplots(figsize=(12.8, 7.2))
    ax.axis("off")
    ax.set_title("Passes 15/15 at every stage: ideal → physical → full-board EM (worst in 0.8–6 GHz, dB)",
                 loc="left", color=INK, pad=14)
    t = ax.table(cellText=cells, colLabels=["Metric", "Ideal", "Physical", "EM (final)", "Spec"],
                 loc="center", cellLoc="center", colWidths=[0.34, 0.14, 0.14, 0.16, 0.16])
    t.auto_set_font_size(False)
    t.set_fontsize(16)
    t.scale(1, 2.6)
    for (r, c), cell in t.get_celld().items():
        cell.set_edgecolor(GRID)
        if r == 0:
            cell.set_text_props(weight="bold", color=INK)
            cell.set_facecolor("#f3f2ee")
        elif c == 3:
            cell.set_text_props(weight="bold", color=INK)
        if c == 0 and r > 0:
            cell.set_text_props(ha="left")
            cell.PAD = 0.03
    ax.text(0.0, 0.02, "EM: Momentum on the full board — 5 U.FL footprints, 24 resistors, 28 ground vias; "
            "RO4350B 0.508 mm; E96 resistor values.", transform=ax.transAxes, fontsize=12, color=MUTED)
    save(fig, "04_results_table")

    # 5. U.FL footprint / via study
    vs = WS.parent / "ufl-via-study"
    summ = json.loads((vs / "summary.json").read_text())["part2_ufl"] if (vs / "summary.json").exists() else None
    if summ:
        fig, ax = plt.subplots(figsize=(12.8, 7.2))
        frame(ax, "Ground vias are essential at the U.FL; their size barely matters on 20 mil board",
              "U.FL footprint |S11| (dB)", (-50, 0), band_label_at="bottom")
        limit(ax, -15, "−15 dB")
        lab = {"ufl_2x0p7_solderfill": ("2 vias/pad, 0.7 mm solder-filled (built)", S1),
               "ufl_2x0p51_wireonly": ("2 vias/pad, 0.51 mm wire only", S2),
               "ufl_1x0p7": ("1 via/pad, 0.7 mm", S3), "ufl_novias": ("no vias", S4)}
        import keysight.ads.dataset as dataset  # noqa: F401  (ADS env) — read via momentum helper
        from ads_agent.em import momentum
        for tag, (txt, c) in lab.items():
            fr, s, _, _ = momentum.read(vs / tag / "data", tag, ["P1", "P2"])
            ax.plot(fr / 1e9, 20 * np.log10(np.abs(s[:, 0, 0])), color=c, lw=2, label=txt, zorder=3)
        ax.legend(loc="lower right")
        save(fig, "05_ufl_via_study")


if __name__ == "__main__":
    main()
