"""Slide-ready plots and diagrams for the switched LNA board (PMA2_63LN_LNA_SW). 1920 x 1080 PNGs.
Data: ADS datasets in ../ads_sim/runs (run run_ads.py and run_ads_sw.py first) and the closed-form cascade in
../ads_sim/lna_sw_model.py for the transmit path, isolation and noise-figure estimate.
Run:  HPEESOF_DIR=<ADS> <ADS>/tools/python/python.exe make_plots.py"""
import os, sys
from pathlib import Path
import numpy as np
os.environ.setdefault("HOME", os.environ.get("USERPROFILE", ""))
HERE = Path(__file__).resolve().parent; SIM = HERE.parent / "ads_sim"; sys.path.insert(0, str(SIM))
import keysight.ads.dataset as dataset
import lna_model as m, lna_sw_model as w
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle, Circle

# ---- look: one palette, validated (categorical slots 1-3; one-hue ordinal ramp) ----
SURF, INK, INK2, GRID, BAND = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1", "#f1f0ec"
BLUE, ORANGE, AQUA, REF = "#2a78d6", "#eb6834", "#1baf7a", "#8a8985"
RAMP = ["#86b6ef", "#3987e5", "#1c5cab", "#0d366b"]
plt.rcParams.update({"font.family": "Arial", "font.size": 11, "axes.edgecolor": GRID, "axes.labelcolor": INK2, "xtick.color": INK2,
                     "ytick.color": INK2, "text.color": INK, "axes.facecolor": SURF, "figure.facecolor": SURF, "savefig.facecolor": SURF})

GRIDF = m.read_s2p(m.S2P_DIR / m.NOMINAL)[0]            # the vendor files' own frequency points
def ds(name):
    """ADS result, kept only at the frequencies the vendor data provides (the simulator's interpolation between them leaves kinks)."""
    df = dataset.open(SIM / "runs" / name / (name + ".ds"))["SP1.SP"].to_dataframe().reset_index()
    f = df["freq"].to_numpy(float)
    s = np.array([[df["S[1,1]"].to_numpy(complex), df["S[1,2]"].to_numpy(complex)], [df["S[2,1]"].to_numpy(complex), df["S[2,2]"].to_numpy(complex)]]).transpose(2, 0, 1)
    idx = sorted({int(np.argmin(abs(f - x))) for x in GRIDF if f.min() - 1 <= x <= f.max() + 1})
    return f[idx], s[idx]
at = lambda f, y, fq: float(y[np.argmin(abs(f - fq))])

def frame(title, sub, xlab="Frequency (GHz)", ylab="", xlim=(0, 8), ylim=None, band=True):
    fig = plt.figure(figsize=(9.6, 5.4), dpi=200); ax = fig.add_axes([0.085, 0.12, 0.86, 0.66])
    fig.text(0.085, 0.925, title, fontsize=15.5, fontweight="bold", color=INK, ha="left", va="center")
    fig.text(0.085, 0.868, sub, fontsize=10.5, color=INK2, ha="left", va="center")
    for sp in ("top", "right"): ax.spines[sp].set_visible(False)
    ax.grid(True, axis="y", color=GRID, lw=0.8); ax.set_axisbelow(True); ax.tick_params(length=0, labelsize=10.5)
    ax.set_xlim(*xlim); ax.set_xlabel(xlab, fontsize=10.5); ax.set_ylabel(ylab, fontsize=10.5)
    if ylim: ax.set_ylim(*ylim)
    if band:
        ax.axvspan(0.4, 6, color=BAND, zorder=0); ax.text(0.47, 0.03, "rated band, 0.4 to 6 GHz", transform=ax.get_xaxis_transform(), fontsize=9, color=INK2, va="bottom")
    return fig, ax
def line(ax, f, y, color, label, lw=2.2, **kw): ax.plot(f / 1e9, y, color=color, lw=lw, solid_capstyle="round", solid_joinstyle="round", label=label, **kw)
def mark(ax, x, y, color, text, dx=0.12, dy=0.0, ha="left"):
    ax.plot([x], [y], "o", ms=8.5, color=color, mec=SURF, mew=2, zorder=5)
    ax.annotate(text, (x, y), xytext=(x + dx, y + dy), fontsize=10.5, color=INK, ha=ha, va="center", zorder=6)
def legend(ax, **kw): ax.legend(frameon=False, fontsize=10, handlelength=1.6, labelcolor=INK, **kw)
def save(fig, name): fig.savefig(HERE / name, dpi=200); plt.close(fig); print("wrote", name)

# ---- data ----
fr, sr = ds("rx_0")                                  # receive path, as built (ADS)
fl, sl = ds("board_1")                               # LNA alone on this substrate, as built (ADS)
fv, sv = m.read_s2p(m.S2P_DIR / m.NOMINAL)           # vendor eval board, measured
k8 = fv <= 8e9; f8 = fv[k8]; dev = m.device(fv, sv)[k8]
stx = w.tx(f8); iso = -m.db(w.on_grid(w.SW["tx_leak_t"], f8)[:, 1, 0])
gdb = lambda s: m.db(s[:, 1, 0])

# 1 receive gain
g_rx, g_l = at(fr, gdb(sr), 2.4e9), at(fl, gdb(sl), 2.4e9)
fig, ax = frame("Receive gain is %.0f dB at 2.4 GHz; the two switches cost about %.0f dB" % (g_rx, g_l - g_rx),
                "Gain from the antenna port to the radio port. ADS simulation using vendor S-parameters; not yet measured on a built board.", ylab="Gain (dB)", ylim=(0, 26))
line(ax, fv[k8], gdb(sv)[k8], REF, "Vendor eval board, LNA alone (measured)", lw=1.6)
line(ax, fl[fl <= 8e9], gdb(sl)[fl <= 8e9], ORANGE, "LNA alone on this board (simulated)")
line(ax, fr, gdb(sr), BLUE, "This board, receive path: switch, LNA, switch (simulated)")
mark(ax, 2.4, g_l, ORANGE, "%.1f dB" % g_l, dy=1.0); mark(ax, 2.4, g_rx, BLUE, "%.1f dB" % g_rx, dx=-0.12, dy=-1.1, ha="right")
legend(ax, loc="upper right"); save(fig, "plot_1_receive_gain.png")

# 2 noise figure estimate
NFV = {0.4e9: 0.55, 1e9: 0.57, 2e9: 0.54, 2.4e9: 0.62, 4e9: 0.70, 6e9: 1.00}       # vendor View Data, 5 V, 25 C
sin = m.a2s(w.rx_in(f8)); fq = np.array(list(NFV)); nf0 = np.array(list(NFV.values())) - 0.05
nf1 = nf0 + np.array([-at(f8, m.db(sin[:, 1, 0]), x) for x in fq])
fig, ax = frame("The antenna switch raises noise figure from about %.1f to %.1f dB at 2.4 GHz" % (nf0[3], nf1[3]),
                "Estimate: vendor 50-ohm noise figure plus the simulated loss ahead of the LNA. The vendor publishes no noise parameters.", ylab="Noise figure (dB)", xlim=(0, 6.6), ylim=(0, 4))
ax.plot(fq / 1e9, nf0, "-o", color=ORANGE, lw=2.2, ms=8.5, mec=SURF, mew=2, label="LNA alone")
ax.plot(fq / 1e9, nf1, "-o", color=BLUE, lw=2.2, ms=8.5, mec=SURF, mew=2, label="This board, with the antenna switch ahead of the LNA")
ax.annotate("%.1f dB" % nf1[3], (2.4, nf1[3]), xytext=(2.4, nf1[3] + 0.32), fontsize=10.5, ha="center"); ax.annotate("%.1f dB" % nf0[3], (2.4, nf0[3]), xytext=(2.4, nf0[3] - 0.34), fontsize=10.5, ha="center")
ax.annotate("%.1f dB" % nf1[-1], (6, nf1[-1]), xytext=(6.12, nf1[-1]), fontsize=10.5, va="center"); ax.annotate("%.1f dB" % nf0[-1], (6, nf0[-1]), xytext=(6.12, nf0[-1]), fontsize=10.5, va="center")
legend(ax, loc="upper left"); save(fig, "plot_2_noise_figure.png")

# 3 return loss
inb = (fr >= 0.4e9) & (fr <= 6e9); rl11, rl22 = -m.db(sr[:, 0, 0]), -m.db(sr[:, 1, 1])
fig, ax = frame("Return loss in band: at least %.0f dB at the antenna port, %.0f dB at the radio port" % (np.floor(rl11[inb].min()), np.floor(rl22[inb].min())),
                "Receive mode, both ports. Higher is better. ADS simulation.", ylab="Return loss (dB)", ylim=(0, 30))
line(ax, fr, rl22, ORANGE, "Radio port (J2)"); line(ax, fr, rl11, BLUE, "Antenna port (J1)")
mark(ax, 2.4, at(fr, rl11, 2.4e9), BLUE, "%.0f dB" % at(fr, rl11, 2.4e9), dy=1.6); mark(ax, 2.4, at(fr, rl22, 2.4e9), ORANGE, "%.0f dB" % at(fr, rl22, 2.4e9), dy=-1.6)
legend(ax, loc="upper left"); save(fig, "plot_3_return_loss.png")

# 4 transmit path loss
il = -m.db(stx[:, 1, 0]); l24 = at(f8, il, 2.4e9)
fig, ax = frame("Transmit loss is %.1f dB at 2.4 GHz: 30 dBm in, %.1f dBm at the antenna" % (l24, 30 - l24),
                "Loss from the PA-output connector (J4) to the antenna connector (J1). Vendor switch data cascaded with the board's lines.", ylab="Insertion loss (dB)", ylim=(0, 4))
k = f8 >= 0.1e9; line(ax, f8[k], il[k], BLUE, "J4 to J1"); mark(ax, 2.4, l24, BLUE, "%.2f dB at 2.4 GHz" % l24, dy=0.28)
ax.invert_yaxis(); save(fig, "plot_4_transmit_loss.png")

# 5 isolation
i24 = at(f8, iso, 2.4e9)
fig, ax = frame("Switch isolation is %.0f dB at 2.4 GHz: about %.0f dBm reaches the LNA in transmit" % (i24, 30 - i24),
                "PA port to LNA port of the antenna switch, vendor data for the bare part. Coupling on the board is not included and will lower this.", ylab="Isolation (dB)", ylim=(0, 100))
k = f8 >= 0.3e9; line(ax, f8[k], iso[k], BLUE, "PA port to LNA port"); mark(ax, 2.4, i24, BLUE, "%.0f dB at 2.4 GHz" % i24, dy=7)
save(fig, "plot_5_switch_isolation.png")

# 6 device-ground inductance (the reason for the vias under the LNA)
cases = [("board_0", "0 nH: ideal ground, as on the vendor board"), ("board_1", "0.033 nH: as built, wire vias under the chip"),
         ("board_2", "0.174 nH: no vias under the chip"), ("board_3", "0.30 nH: pessimistic")]
vals = []
for (name, lab), col in zip(cases, RAMP):
    f, s = ds(name); vals.append((f, gdb(s), col, lab, at(f, gdb(s), 2.4e9)))
fig, ax = frame("Ground inductance under the LNA costs gain: 0.3 nH takes %.1f dB at 2.4 GHz" % (vals[0][4] - vals[3][4]),
                "LNA alone on this board for four values of device-ground inductance. ADS simulation. Darker means more inductance.", ylab="Gain (dB)", xlim=(0, 6.6), ylim=(8, 26))
for f, g, col, lab, v in vals: line(ax, f[f <= 6.6e9], g[f <= 6.6e9], col, "%s (%.1f dB at 2.4 GHz)" % (lab, v))
ax.axvline(2.4, color=INK2, lw=0.8, zorder=1); ax.text(2.46, 25.2, "2.4 GHz", fontsize=9.5, color=INK2, va="top")
legend(ax, loc="upper right"); save(fig, "plot_6_ground_inductance.png")

# 7 stability
mu_r = m.stab(sr)[1]; k = fl <= 8e9; mu_l = m.stab(sl)[1][k]
fig, ax = frame("The switched board is unconditionally stable from 10 MHz to 8 GHz",
                "Stability factor mu in receive mode; above 1 means stable for any source and load. ADS simulation. Switch data ends at 8 GHz.", ylab="Stability factor mu", ylim=(0.8, float(np.ceil(mu_r.max() * 5 + 1) / 5)), band=False)
ax.axhline(1, color=INK, lw=1.0, zorder=2); ax.text(7.95, 1.03, "stable above this line", fontsize=9.5, color=INK2, ha="right", va="bottom")
line(ax, fl[k], mu_l, ORANGE, "LNA alone on this board"); line(ax, fr, mu_r, BLUE, "This board, receive path")
mark(ax, fr[np.argmin(mu_r)] / 1e9, mu_r.min(), BLUE, "lowest: %.2f, at 10 MHz" % mu_r.min(), dx=0.12, dy=-0.17)
legend(ax, loc="upper left"); save(fig, "plot_7_stability.png")

# ================= diagram: receive and transmit signal paths =================
def box(ax, cx, cy, wd, ht, title, sub="", fill=SURF, edge=INK2, lw=1.4, tcol=INK):
    ax.add_patch(FancyBboxPatch((cx - wd / 2, cy - ht / 2), wd, ht, boxstyle="round,pad=0,rounding_size=0.12", fc=fill, ec=edge, lw=lw, zorder=3))
    ax.text(cx, cy + (0.13 if sub else 0), title, ha="center", va="center", fontsize=11.5, fontweight="bold", color=tcol, zorder=4)
    if sub: ax.text(cx, cy - 0.2, sub, ha="center", va="center", fontsize=9.5, color=INK2, zorder=4)
def path(ax, pts, color, lw, arrow=True):
    xs, ys = zip(*pts); ax.plot(xs, ys, color=color, lw=lw, solid_capstyle="round", solid_joinstyle="round", zorder=2)
    if arrow: ax.annotate("", xy=pts[-1], xytext=pts[-2], arrowprops=dict(arrowstyle="-|>", color=color, lw=lw, mutation_scale=16, shrinkA=0, shrinkB=0), zorder=2)
def panel(ax, y, rx):
    hot, quiet = (BLUE if rx else ORANGE), "#c9c8c3"
    xa, x2, xl, x3, xr, yp = 1.3, 4.3, 8.0, 11.7, 14.7, y - 1.55
    ax.text(0.35, y + 1.0, "RECEIVE" if rx else "TRANSMIT", fontsize=13, fontweight="bold", va="center")
    ax.text(2.25 if rx else 2.45, y + 1.0, "LNA_EN, SW_ANT and SW_RADIO all high" if rx else "all three control lines low (the default when nothing drives them)", fontsize=10.5, color=INK2, va="center")
    lna_path = [(x2 + 0.75, y), (xl - 0.9, y)]; lna_out = [(xl + 0.9, y), (x3 - 0.75, y)]
    pa_in = [(x3, y - 0.45), (x3, yp), (xl + 1.1, yp)]; pa_out = [(xl - 1.1, yp), (x2, yp), (x2, y - 0.45)]
    if rx:
        path(ax, pa_in, quiet, 1.6, False); path(ax, pa_out, quiet, 1.6, False)
        path(ax, [(xa + 0.8, y), (x2 - 0.75, y)], hot, 4); path(ax, lna_path, hot, 4); path(ax, lna_out, hot, 4); path(ax, [(x3 + 0.75, y), (xr - 0.8, y)], hot, 4)
    else:
        path(ax, lna_path, quiet, 1.6, False); path(ax, lna_out, quiet, 1.6, False)
        path(ax, [(xr - 0.8, y), (x3 + 0.75, y)], hot, 4); path(ax, pa_in, hot, 4); path(ax, pa_out, hot, 4); path(ax, [(x2 - 0.75, y), (xa + 0.8, y)], hot, 4)
    box(ax, xa, y, 1.6, 0.9, "Antenna", "J1"); box(ax, xr, y, 1.6, 0.9, "Radio", "J2")
    box(ax, x2, y, 1.5, 0.9, "Switch U2", "RFSW6024"); box(ax, x3, y, 1.5, 0.9, "Switch U3", "RFSW6024")
    box(ax, xl, y, 1.8, 0.9, "LNA U1", "PMA2-63LN+" if rx else "supply off", fill=SURF if rx else "#f1f0ec", edge=INK2 if rx else quiet, tcol=INK if rx else INK2)
    box(ax, xl, yp, 2.2, 0.9, "PA board", "SKY65900, 2.4 GHz" if not rx else "idle", fill="#f1f0ec" if rx else SURF, edge=quiet if rx else INK2, tcol=INK2 if rx else INK)
    ax.text(x2 - 0.12, yp + 0.55, "J4", fontsize=9.5, color=INK2, ha="right"); ax.text(x3 + 0.12, yp + 0.55, "J5", fontsize=9.5, color=INK2, ha="left")
    ax.text(xl, y + 0.62, ("+16 dB at 2.4 GHz, noise figure about 1.4 dB" if rx else ""), fontsize=9.5, color=INK2, ha="center")
    if not rx: ax.text(xl, yp - 0.68, "0.8 dB loss from J4 to the antenna at 2.4 GHz", fontsize=9.5, color=INK2, ha="center")
fig = plt.figure(figsize=(9.6, 5.4), dpi=200); ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 16); ax.set_ylim(0, 9); ax.axis("off")
ax.text(0.35, 8.45, "One antenna, two modes: the switches route around the LNA to transmit", fontsize=15.5, fontweight="bold", va="center")
ax.text(0.35, 7.95, "Signal path in each mode. The coloured line is the active path; grey parts are idle.", fontsize=10.5, color=INK2, va="center")
panel(ax, 6.1, True); ax.plot([0.35, 15.65], [3.95, 3.95], color=GRID, lw=1); panel(ax, 2.7, False)
save(fig, "diagram_1_signal_paths.png")

# ================= diagram: board map =================
fig = plt.figure(figsize=(9.6, 5.4), dpi=200); ax = fig.add_axes([0.03, 0.085, 0.94, 0.745]); ax.set_aspect("equal"); ax.axis("off")
fig.text(0.04, 0.925, "Board layout: 40 x 26 mm, 23 parts, antenna to radio in a straight line", fontsize=15.5, fontweight="bold", va="center")
fig.text(0.04, 0.868, "Top side, to scale. Shaded parts are the three leadless chips; a dot marks pin 1.", fontsize=10.5, color=INK2, va="center")
X0, X1, Y0, Y1 = -19.1, 21.1, -15.3, 10.4
ax.add_patch(Rectangle((X0, Y0), X1 - X0, Y1 - Y0, fc=SURF, ec=INK2, lw=1.4)); ax.set_xlim(X0 - 1, X1 + 1); ax.set_ylim(Y1 + 1, Y0 - 1)
for pts in ([(-14.5, -0.4), (-10.2, -0.4)], [(-6.2, 0.25), (-1.0, 0.25)], [(1.0, 0.25), (6.8, 0.25)], [(10.8, 0.9), (15.1, 0.9)],
            [(-6.2, -1.7), (-5.35, -2.35), (-5.35, -5.5)], [(6.8, 2.2), (5.95, 2.85), (5.95, 6.0)]):
    ax.plot(*zip(*pts), color="#d5d4cf", lw=3.2, solid_capstyle="round", zorder=1)
def chip(cx, cy, s, name, px, py):
    ax.add_patch(Rectangle((cx - s / 2, cy - s / 2), s, s, fc="#dbe8f8", ec=BLUE, lw=2, zorder=3)); ax.plot([cx + px], [cy + py], "o", ms=5, color=INK, zorder=4)
    ax.text(cx, cy + (0.15 if s > 3 else 0.2), name, ha="center", va="center", fontsize=10.5 if s > 3 else 8.5, fontweight="bold", zorder=4)
def part(cx, cy, wd, ht, name, lx, ly, ha="center"):
    ax.add_patch(Rectangle((cx - wd / 2, cy - ht / 2), wd, ht, fc=SURF, ec=INK2, lw=1.1, zorder=3)); ax.text(cx + lx, cy + ly, name, ha=ha, va="center", fontsize=9.5, zorder=4)
def ufl(cx, cy, name, role, lx, ly, ha="center"):
    ax.add_patch(Rectangle((cx - 1.3, cy - 1.3), 2.6, 2.6, fc=SURF, ec=INK2, lw=1.1, zorder=3)); ax.add_patch(Circle((cx, cy), 0.75, fc=SURF, ec=INK2, lw=1.1, zorder=4)); ax.plot([cx], [cy], "o", ms=3, color=INK2, zorder=5)
    ax.text(cx + lx, cy + ly, name, ha=ha, va="center", fontsize=10.5, fontweight="bold"); ax.text(cx + lx, cy + ly + 0.95, role, ha=ha, va="center", fontsize=9.5, color=INK2)
chip(-8.225, -0.725, 4, "U2", -1.4, -1.4); chip(8.825, 1.225, 4, "U3", 1.4, 1.4); chip(0, 0, 2, "U1", -0.65, -0.65)
ax.add_patch(Rectangle((3.49 - 1.45, -8.36 - 1.25), 2.9, 2.5, fc=SURF, ec=INK2, lw=1.1, zorder=3)); ax.plot([4.5], [-9.25], "o", ms=4, color=INK, zorder=4); ax.text(3.49, -8.2, "U4", ha="center", va="center", fontsize=9.5, fontweight="bold", zorder=4)
ax.add_patch(Rectangle((-8.9, -13.77), 17.8, 2.54, fc=SURF, ec=INK2, lw=1.1, zorder=3))
for i in range(7): ax.add_patch(Circle((-7.62 + 2.54 * i, -12.5), 0.42, fc=SURF, ec=INK2, lw=1.1, zorder=4))
ax.text(-9.5, -12.5, "J3", ha="right", va="center", fontsize=10.5, fontweight="bold"); ax.text(-8.9, -14.45, "control and power header", ha="left", va="center", fontsize=9.5, color=INK2)
ufl(-15.865, -0.4, "J1", "antenna", 0, 2.3); ufl(16.465, 0.9, "J2", "radio", 0, 2.3); ufl(-5.35, -6.875, "J4", "from PA output", 0, -3.2); ufl(5.95, 7.375, "J5", "to PA input", 1.9, -0.45, "left")
part(-3.78, 0.25, 1.1, 0.6, "C1", 0, -0.95); part(4.38, 0.25, 1.1, 0.6, "C2", 0, 1.0); part(2.7, -0.55, 0.6, 1.1, "L1", -0.95, -0.75)
part(3.18, -2.2, 1.1, 0.6, "C3", 1.3, 0, "left"); part(3.18, -3.5, 1.1, 0.6, "C4", 1.3, 0, "left"); part(6.38, -9.5, 1.1, 0.6, "C5", 1.3, 0, "left")
part(0.6, -7.94, 1.6, 3.2, "R1", -1.3, 0, "right"); part(12.5, -11.04, 1.6, 3.2, "R3", 1.3, 0, "left")
part(-10.8, -9.1, 3.2, 1.6, "R2", 0, 0); part(-10.8, -6.6, 3.2, 1.6, "R4", 0, 0)
part(-12.48, -4.0, 1.1, 0.6, "C6", -1.0, 0, "right"); part(-10.32, -4.0, 1.1, 0.6, "C8", 1.0, 0, "left"); part(18.92, -2.5, 1.1, 0.6, "C7", -1.0, 0, "right"); part(17.2, 6.98, 0.6, 1.1, "C9", 0.8, 0, "left")
fig.text(0.5, 0.045, "U1  low-noise amplifier          U2, U3  transmit/receive switches          U4  LNA supply switch", fontsize=10, color=INK2, ha="center", va="center")
save(fig, "diagram_2_board_map.png")
