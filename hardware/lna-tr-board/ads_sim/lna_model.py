"""Closed-form model of the PMA2-63LN+ board on RO4350B 20 mil with soldered-wire vias.

The vendor S2P files are measurements of the whole test board TB-PMA2-63LNE+, connector to connector:
  - they roll off below 100 MHz exactly as 150 pF blocks and a 56 nH choke do (parts are inside the data)
  - S11 and S22 carry 190-225 ps of round-trip delay and S21 223 ps: about 93 ps per side, which is an
    SMA edge launch (~45 ps) plus ~9 mm of board trace (~48 ps). The reference planes are at the SMAs.
So:
  1. de-embed the eval board: TAU_EVAL of 50-ohm line per side, C1, C2 and the L1/C3/C4 branch -> "device" 2-port
  2. re-embed that device on OUR board: microstrip lines, same parts, wire-via inductance, and the
     common-lead inductance Lg of the device ground (no vias under the paddle on our board).
The same part models go out and back in, so their errors mostly cancel; what is left is the
difference between the two boards. ADS re-simulates the same cascade (run_ads.py).
Microstrip: Hammerstad-Jensen, same functions as ../../2.4G_PA/ads_sim/match_model.py."""
import json, os
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
S2P_DIR = HERE.parent / "vendor" / "PMA2-63LN+_S2P"
NOMINAL = "PMA2-63LN+_5.00V_42mA_Plus25DegC_Unit1.s2p"
C0, Z0 = 299792458.0, 50.0

# ---------------- substrates ----------------
RO = dict(h=0.508e-3, er=3.66, tand=0.0037, w=1.08e-3)              # our board, microstrip
EVAL = dict(h=0.254e-3, er=3.66, tand=0.0037, w=0.53e-3)             # eval: 10 mil RO4350B, 21 mil trace (grounded CPW, treated as 50 ohm)
# ---------------- our board geometry (m), shared with run_ads.py and build_pcb.py ----------------
GEOM = dict(la=2.6e-3,     # J1 pad -> C1
            lb=1.2e-3,     # C1 -> start of neck
            ln=0.75e-3,    # 0.25 mm neck from the 50-ohm line to the device pad edge (each side)
            wn=0.25e-3,
            lc1=0.6e-3,    # neck -> L1 tee
            lc2=1.2e-3,    # L1 tee -> C2
            ld=2.5e-3)     # C2 -> J2 pad
# ---------------- parts ----------------
ESL = 0.30e-9                                   # 0402 MLCC body
CAPS = dict(c1=(150e-12, 0.15), c2=(150e-12, 0.15), c3=(100e-12, 0.15), c4=(1e-6, 0.02))   # (C, ESR)
LVIA_EVAL = 0.03e-9                             # plated via to a plane 10 mil below
LVIA2, LVIA1 = 0.15e-9, 0.30e-9                 # two / one soldered-wire via through 20 mil (PA project values)
L1M = dict(R1=53.0, R2=0.018, C=0.035e-12, L=56e-9, k=2.16e-4)      # Coilcraft 0402CS-56N SPICE model (Doc 158), valid to 4.4 GHz
# Device ground of OUR layout (the eval board has 12 plugged vias under the paddle, ~0 nH):
#   2 soldered-wire vias under the paddle (0.4 mm drill, 0.3 mm wire) + north and south top-copper straps,
#   each strap 0.6 mm wide x 0.5 mm (under the package) then 1.6 mm wide x 0.6 mm to 2 wire vias (0.6 mm drill, 0.5 mm wire).
GND = dict(d_pad=0.3e-3, n_pad=2, ws=0.6e-3, ls=0.5e-3, wf=1.6e-3, lf=0.6e-3, d_via=0.5e-3, n_via=2)
def via_l(h, d):
    """Goldfarb-Pucel inductance of a cylindrical via to ground (H)."""
    r = d / 2; q = np.sqrt(r * r + h * h)
    return 2e-7 * (h * np.log((h + q) / r) + 1.5 * (r - q))
def strap_l(w, l, sub):
    z, ee = mstrip(w, sub["h"], sub["er"]); return z * np.sqrt(ee) / C0 * l
def ground_l(paddle_vias=True, g=GND, sub=None):
    sub = sub or RO
    side = strap_l(g["ws"], g["ls"], sub) + strap_l(g["wf"], g["lf"], sub) + via_l(sub["h"], g["d_via"]) / g["n_via"]
    y = 2 / side + (g["n_pad"] / via_l(sub["h"], g["d_pad"]) if paddle_vias else 0)
    return 1 / y
TAU_EVAL = 93e-12                               # eval board: SMA + trace delay per side inside the vendor data (ESTIMATED from the data, see header)
LOSS_EVAL = 0.10                                # dB per side at 6 GHz, scaled as sqrt(f) (ESTIMATED: SMA launch + 9 mm GCPW)

def mstrip(w, h, er, t=0.035e-3):
    we = w + t / np.pi * (1 + np.log(2 * h / t)) if w / h > 1 / (2 * np.pi) else w + t / np.pi * (1 + np.log(4 * np.pi * w / t))
    u = we / h
    a = 1 + np.log((u**4 + (u / 52) ** 2) / (u**4 + 0.432)) / 49 + np.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    eeff = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)
    f = 6 + (2 * np.pi - 6) * np.exp(-((30.666 / u) ** 0.7528))
    z01 = 376.73 / (2 * np.pi) * np.log(f / u + np.sqrt(1 + (2 / u) ** 2))
    return z01 / np.sqrt(eeff), eeff

LG_NOM, LG_STRAP = ground_l(True), ground_l(False)
LG_CASES = ((0.0, "ideal ground, as the eval board"), (LG_NOM, "as drawn: 2 paddle vias + straps"), (LG_STRAP, "straps only, paddle vias left out"), (0.30e-9, "pessimistic"))

def line(f, w, l, sub, z0=None):
    zc, ee = mstrip(w, sub["h"], sub["er"])
    if z0: zc = z0
    beta = 2 * np.pi * f * np.sqrt(ee) / C0
    alpha = beta * sub["tand"] / 2 + 0.02 * np.sqrt(f / 1e9) / (zc * w / 1e-3) * 5
    g = (alpha + 1j * beta) * l
    return np.array([[np.cosh(g), zc * np.sinh(g)], [np.sinh(g) / zc, np.cosh(g)]]).transpose(2, 0, 1)

def series(z):
    o = np.ones_like(z); return np.array([[o, z], [0 * o, o]]).transpose(2, 0, 1)
def shunt(y):
    o = np.ones_like(y); return np.array([[o, 0 * o], [y, o]]).transpose(2, 0, 1)
def cap_z(f, name, lextra=0.0):
    c, esr = CAPS[name]; w = 2 * np.pi * f
    return esr + 1j * w * (ESL + lextra) + 1 / (1j * w * c)
def l1_z(f, cpar=0.0):
    """Coilcraft lumped model; cpar = extra pad/board capacitance across the part."""
    w = 2 * np.pi * f; m = L1M
    za = m["R1"] + 1 / (1j * w * m["C"]); zb = m["k"] * np.sqrt(f) + 1j * w * m["L"]
    y = 1 / za + 1 / zb + 1j * w * cpar
    return m["R2"] + 1 / y
def bias_y(f, lvia3, lvia4, cpar=0.0):
    """admittance of L1 in series with (C3 || C4) to ground."""
    zdec = 1 / (1 / cap_z(f, "c3", lvia3) + 1 / cap_z(f, "c4", lvia4))
    return 1 / (l1_z(f, cpar) + zdec)

def read_s2p(path):
    rows = [list(map(float, ln.split())) for ln in open(path) if ln.strip() and ln[0] not in "!#"]
    hdr = [ln for ln in open(path) if ln.startswith("#")][0].upper().split()
    assert hdr[1:] == ["HZ", "S", "DB", "R", "50"], hdr
    a = np.array(rows); f = a[:, 0]
    c = lambda i: 10 ** (a[:, i] / 20) * np.exp(1j * np.deg2rad(a[:, i + 1]))
    return f, np.array([[c(1), c(5)], [c(3), c(7)]]).transpose(2, 0, 1)        # touchstone order S11 S21 S12 S22
def write_s2p(path, f, s, note):
    with open(path, "w") as fh:
        fh.write("! %s\n# Hz S RI R 50\n" % note)
        for i, fq in enumerate(f):
            v = [s[i, 0, 0], s[i, 1, 0], s[i, 0, 1], s[i, 1, 1]]
            fh.write("%.0f " % fq + " ".join("%.9e %.9e" % (x.real, x.imag) for x in v) + "\n")
def s2a(s):
    s11, s12, s21, s22 = s[:, 0, 0], s[:, 0, 1], s[:, 1, 0], s[:, 1, 1]
    return np.array([[((1 + s11) * (1 - s22) + s12 * s21) / (2 * s21), Z0 * ((1 + s11) * (1 + s22) - s12 * s21) / (2 * s21)],
                     [((1 - s11) * (1 - s22) - s12 * s21) / (2 * s21 * Z0), ((1 - s11) * (1 + s22) + s12 * s21) / (2 * s21)]]).transpose(2, 0, 1)
def a2s(m):
    A, B, C, D = m[:, 0, 0], m[:, 0, 1], m[:, 1, 0], m[:, 1, 1]; den = A + B / Z0 + C * Z0 + D
    return np.array([[(A + B / Z0 - C * Z0 - D) / den, 2 * (A * D - B * C) / den], [2 / den, (-A + B / Z0 - C * Z0 + D) / den]]).transpose(2, 0, 1)
def add_ground_l(m, f, lg):
    """common-lead (device ground) inductance: Z -> Z + jwLg*[[1,1],[1,1]]"""
    A, B, C, D = m[:, 0, 0], m[:, 0, 1], m[:, 1, 0], m[:, 1, 1]; zg = 2j * np.pi * f * lg
    z11, z12, z21, z22 = A / C + zg, (A * D - B * C) / C + zg, 1 / C + zg, D / C + zg
    return np.array([[z11 / z21, (z11 * z22 - z12 * z21) / z21], [1 / z21, z22 / z21]]).transpose(2, 0, 1)
inv = np.linalg.inv
def chain(*ms):
    out = ms[0]
    for m in ms[1:]: out = out @ m
    return out

def delay(f, tau, loss6=LOSS_EVAL):
    """ideal 50-ohm line of delay tau with loss6 dB at 6 GHz (sqrt(f) scaling)."""
    g = loss6 / 8.686 * np.sqrt(f / 6e9) + 2j * np.pi * f * tau
    return np.array([[np.cosh(g), Z0 * np.sinh(g)], [np.sinh(g) / Z0, np.cosh(g)]]).transpose(2, 0, 1)
TAU_C = 12e-12      # of TAU_EVAL, the part between C1/C2 and the device (about 2.3 mm of eval trace)
def device(f, s_meas, tau=TAU_EVAL, tau_out=None, cpar=0.0, loss6=LOSS_EVAL):
    """de-embed the eval board: tau of 50-ohm line per side (connector + trace), C1, C2, L1 branch."""
    to = tau if tau_out is None else tau_out
    ein = chain(delay(f, tau - TAU_C, loss6), series(cap_z(f, "c1")), delay(f, TAU_C, 0.0))
    eout = chain(delay(f, TAU_C / 2, 0.0), shunt(bias_y(f, LVIA_EVAL, LVIA_EVAL, cpar)), delay(f, TAU_C / 2, 0.0), series(cap_z(f, "c2")), delay(f, to - TAU_C, loss6))
    return inv(ein) @ s2a(s_meas) @ inv(eout)

def in_net(f, g=GEOM):
    return chain(line(f, RO["w"], g["la"], RO), series(cap_z(f, "c1")), line(f, RO["w"], g["lb"], RO), line(f, g["wn"], g["ln"], RO))
def out_net(f, g=GEOM, lvia3=LVIA2, lvia4=LVIA1, cpar=0.0):
    return chain(line(f, g["wn"], g["ln"], RO), line(f, RO["w"], g["lc1"], RO), shunt(bias_y(f, lvia3, lvia4, cpar)),
                 line(f, RO["w"], g["lc2"], RO), series(cap_z(f, "c2")), line(f, RO["w"], g["ld"], RO))
def board(f, dev, lg=LG_NOM, g=GEOM, **kw):
    return a2s(chain(in_net(f, g), add_ground_l(dev, f, lg), out_net(f, g, **kw)))

def stab(s):
    s11, s12, s21, s22 = s[:, 0, 0], s[:, 0, 1], s[:, 1, 0], s[:, 1, 1]; d = s11 * s22 - s12 * s21
    k = (1 - abs(s11) ** 2 - abs(s22) ** 2 + abs(d) ** 2) / (2 * abs(s12 * s21))
    mu = (1 - abs(s11) ** 2) / (abs(s22 - d * np.conj(s11)) + abs(s12 * s21))
    mup = (1 - abs(s22) ** 2) / (abs(s11 - d * np.conj(s22)) + abs(s12 * s21))
    return k, mu, mup
db = lambda x: 20 * np.log10(abs(x))
FT = np.array([0.4, 1, 2, 2.4, 3, 4, 5, 6, 8, 10]) * 1e9
def table(tag, f, s):
    k, mu, mup = stab(s); i = [np.argmin(abs(f - x)) for x in FT]
    print("\n%s" % tag); print("  GHz    " + " ".join("%6.1f" % (f[j] / 1e9) for j in i))
    for nm, v in (("gain dB", db(s[:, 1, 0])), ("S11 dB ", db(s[:, 0, 0])), ("S22 dB ", db(s[:, 1, 1])), ("S12 dB ", db(s[:, 0, 1])), ("K      ", k), ("mu     ", mu)):
        print("  %s" % nm + " ".join("%6.2f" % v[j] for j in i))
    j, j2 = np.argmin(mu), np.argmin(mup)
    print("  min mu = %.3f at %.2f GHz, min mu' = %.3f at %.2f GHz, min K = %.3f at %.2f GHz  (10 MHz - 26 GHz)" %
          (mu[j], f[j] / 1e9, mup[j2], f[j2] / 1e9, k.min(), f[np.argmin(k)] / 1e9))

if __name__ == "__main__":
    f, sm = read_s2p(S2P_DIR / NOMINAL)
    # --- evidence that the vendor file is the whole test board ---
    gd = -np.gradient(np.unwrap(np.angle(sm[:, 1, 0])), 2 * np.pi * f)
    print("vendor S2P: |S21| = %.1f dB at 10 MHz, %.1f dB at 100 MHz, %.1f dB at 400 MHz  -> DC blocks and choke are inside the data" %
          (db(sm[0, 1, 0]), db(sm[np.argmin(abs(f - 1e8)), 1, 0]), db(sm[np.argmin(abs(f - 4e8)), 1, 0])))
    sel = (f >= 2e9) & (f <= 6e9)
    print("vendor S2P: S21 group delay 2-6 GHz = %.0f ps mean (%.0f-%.0f)" % (gd[sel].mean() * 1e12, gd[sel].min() * 1e12, gd[sel].max() * 1e12))
    for nm, sub in (("our 50-ohm line 1.08 mm", RO), ):
        print("%s: Z0 = %.1f ohm, eeff = %.2f ; neck 0.25 mm: Z0 = %.1f ohm" % ((nm,) + mstrip(sub["w"], sub["h"], sub["er"]) + (mstrip(GEOM["wn"], sub["h"], sub["er"])[0],)))
    print("wire via 0.5 mm through 0.508 mm: %.3f nH ; paddle via 0.3 mm: %.3f nH (Goldfarb-Pucel)" % (via_l(RO["h"], 0.5e-3) * 1e9, via_l(RO["h"], 0.3e-3) * 1e9))
    print("device-ground inductance, closed form: as drawn %.3f nH ; straps only %.3f nH" % (LG_NOM * 1e9, LG_STRAP * 1e9))
    table("A) vendor data = eval board TB-PMA2-63LNE+ (5.0 V, Vladj open, +25 C)", f, sm)
    dev = device(f, sm); sd = a2s(dev)
    for nm, v in (("S11", sd[:, 0, 0]), ("S22", sd[:, 1, 1]), ("S21", sd[:, 1, 0])):
        k = (f >= 0.5e9) & (f <= 8e9); print("de-embedded device %s residual delay 0.5-8 GHz: %.0f ps" % (nm, -np.polyfit(f[k], np.unwrap(np.angle(v))[k], 1)[0] / (2 * np.pi) * 1e12))
    table("A2) de-embedded device (eval connectors, lines, C1, C2, L1 branch removed)", f, sd)
    write_s2p(HERE / "device_deembedded.s2p", f, a2s(dev), "PMA2-63LN+ 5.0 V 25 C: eval-board connectors/lines (93 ps per side), C1, C2, L1-C3-C4 de-embedded by lna_model.py")
    for lg, why in LG_CASES:
        table("B) our board, device-ground inductance Lg = %.3f nH (%s)" % (lg * 1e9, why), f, board(f, dev, lg))
    # --- sensitivities at the nominal Lg ---
    print("\nSensitivity of the result at Lg = %.2f nH (gain / S11 / S22 in dB at 0.4, 2.4, 6 GHz ; min mu, min mu')" % (LG_NOM * 1e9))
    def row(tag, s):
        k, mu, mup = stab(s); i = [np.argmin(abs(f - x)) for x in (0.4e9, 2.4e9, 6e9)]
        print("  %-58s " % tag + " | ".join("%5.1f %5.1f %5.1f" % (db(s[j, 1, 0]), db(s[j, 0, 0]), db(s[j, 1, 1])) for j in i) + "  | %.3f %.3f" % (mu.min(), mup.min()))
    row("nominal", board(f, dev))
    row("eval delay 80 ps per side instead of 93", board(f, device(f, sm, tau=80e-12)))
    row("eval delay 105 ps per side", board(f, device(f, sm, tau=105e-12)))
    row("eval delay 85 ps in / 100 ps out", board(f, device(f, sm, tau=85e-12, tau_out=100e-12)))
    row("eval delay 100 ps in / 85 ps out", board(f, device(f, sm, tau=100e-12, tau_out=85e-12)))
    row("no eval delay removed (wrong: planes at device)", board(f, device(f, sm, tau=TAU_C, loss6=0.0)))
    row("L1 with on-board SRF 1.76 GHz (extra 0.11 pF), both boards", board(f, device(f, sm, cpar=0.11e-12), cpar=0.11e-12))
    row("L1 extra 0.11 pF on our board only", board(f, dev, cpar=0.11e-12))
    row("C3 on one wire via (0.30 nH) instead of two", board(f, dev, lvia3=LVIA1))
    row("all our line lengths +50 %", board(f, dev, g={k: (v * 1.5 if k[0] == "l" else v) for k, v in GEOM.items()}))
    row("no 0.25 mm necks", board(f, dev, g=dict(GEOM, ln=0.0)))
    # --- stability over every published bias / temperature file ---
    print("\nStability of our board (Lg = %.2f nH) for every vendor file, 10 MHz - 26 GHz:" % (LG_NOM * 1e9))
    worst = 9
    for p in sorted(S2P_DIR.glob("*.s2p")):
        ff, ss = read_s2p(p); sb = board(ff, device(ff, ss)); k, mu, mup = stab(sb); k0, mu0, mup0 = stab(ss)
        worst = min(worst, mu.min(), mup.min())
        print("  %-46s eval: min mu %.3f mu' %.3f | ours: min mu %.3f @ %.2f GHz, mu' %.3f @ %.2f GHz" %
              (p.name[11:-10], mu0.min(), mup0.min(), mu.min(), ff[np.argmin(mu)] / 1e9, mup.min(), ff[np.argmin(mup)] / 1e9))
    print("  worst case over all files: %.3f  (%s)" % (worst, "unconditionally stable" if worst > 1 else "NOT unconditionally stable"))
    json.dump(dict(geom=GEOM, gnd=GND, ro=RO, lg_nom=LG_NOM, lg_strap=LG_STRAP, lvia2=LVIA2, lvia1=LVIA1, esl=ESL, caps=CAPS, l1=L1M), open(HERE / "board_values.json", "w"), indent=1)
