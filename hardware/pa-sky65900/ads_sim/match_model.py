"""Output-match impedance cloning for the SKY65900-11 board.

Model A = Skyworks eval board (geometry ESTIMATED from the datasheet photo, stackup assumed).
Model B = our board on Rogers RO4350B 20 mil with soldered-wire ground vias.
Goal: choose B's part values / feed-trace length so the load presented to the PA
output pad (pins 10/11) equals A's at 2.4-2.5 GHz (and stays close at 2f0, 3f0).
Closed-form microstrip (Hammerstad-Jensen) here; ADS re-simulates both (run_ads.py).
"""
import numpy as np
from scipy.optimize import least_squares

C0 = 299792458.0

def mstrip(w, h, er, t=0.035e-3):
    """quasi-static Z0, eeff (Hammerstad-Jensen, thickness-corrected width)."""
    we = w + t / np.pi * (1 + np.log(2 * h / t)) if w / h > 1 / (2 * np.pi) else w + t / np.pi * (1 + np.log(4 * np.pi * w / t))
    u = we / h
    a = 1 + np.log((u**4 + (u / 52) ** 2) / (u**4 + 0.432)) / 49 + np.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    eeff = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)
    f = 6 + (2 * np.pi - 6) * np.exp(-((30.666 / u) ** 0.7528))
    z01 = 376.73 / (2 * np.pi) * np.log(f / u + np.sqrt(1 + (2 / u) ** 2))
    return z01 / np.sqrt(eeff), eeff

def line(f, w, l, sub):
    z0, ee = mstrip(w, sub["h"], sub["er"])
    beta = 2 * np.pi * f * np.sqrt(ee) / C0
    alpha = beta * sub["tand"] / 2 + 0.02 * np.sqrt(f / 1e9) / (z0 * w / 1e-3) * 5  # rough diel + cond loss, Np/m
    g = (alpha + 1j * beta) * l
    return np.array([[np.cosh(g), z0 * np.sinh(g)], [np.sinh(g) / z0, np.cosh(g)]]).transpose(2, 0, 1)

def series(z):
    o = np.ones_like(z); return np.array([[o, z], [0 * o, o]]).transpose(2, 0, 1)

def shunt(y):
    o = np.ones_like(y); return np.array([[o, 0 * o], [y, o]]).transpose(2, 0, 1)

def cap_z(f, c, esl, esr, lvia):
    w = 2 * np.pi * f
    return esr + 1j * w * (esl + lvia) + 1 / (1j * w * c)

ESL, ESR = 0.30e-9, 0.15          # 0402 GJM body (same parts on both boards)

def network(f, p, sub):
    """ABCD from PA pad to the 50-ohm connector line. p: dict of values (SI)."""
    lv = sub["lvia"]
    w = sub["w"]
    # feed stub: narrow trace to C3 (47 pF RF ground) -> shunt impedance at tee
    zf0, eef = mstrip(sub["wf"], sub["h"], sub["er"])
    bl = 2 * np.pi * f * np.sqrt(eef) / C0 * p["lf"]
    zc3 = cap_z(f, 47e-12, ESL, ESR, lv)
    zstub = zf0 * (zc3 + 1j * zf0 * np.tan(bl)) / (zf0 + 1j * zc3 * np.tan(bl))
    wL = 2 * np.pi * f * p["l1"]
    zl1 = wL / 15 + 1j * wL / (1 - (f / 6e9) ** 2)      # LQG15HN: Q~15, SRF ~6 GHz+
    m = line(f, w, p["d1"], sub)
    for blk in (shunt(1 / cap_z(f, p["c8"], ESL, ESR, lv)), line(f, w, p["d2"], sub),
                shunt(1 / cap_z(f, p["c9"], ESL, ESR, lv)), line(f, w, p["d3"], sub),
                shunt(1 / zstub), line(f, w, p["d4"], sub),
                series(cap_z(f, 15e-12, ESL, ESR, 0)), shunt(1 / cap_z(f, p["c7"], ESL, ESR, lv)),
                series(zl1), line(f, w, p["d5"], sub),
                shunt(1 / cap_z(f, p["c6"], ESL, ESR, lv))):
        m = m @ blk
    return m

def zin(f, p, sub, zl=50.0):
    m = network(f, p, sub)
    A, B, C, D = m[:, 0, 0], m[:, 0, 1], m[:, 1, 0], m[:, 1, 1]
    return (A * zl + B) / (C * zl + D)

# ---- Model A: eval board (assumed 4-layer FR-4, RF layer ~8 mil above ground) ----
EVAL = dict(h=0.20e-3, er=4.3, tand=0.02, w=0.38e-3, wf=0.25e-3, lvia=0.10e-9)
P_EVAL = dict(c8=3.0e-12, c9=2.2e-12, c7=2.4e-12, c6=0.75e-12, l1=1.2e-9,
              d1=0.6e-3, d2=0.8e-3, d3=0.7e-3, d4=0.5e-3, d5=0.8e-3, lf=2.8e-3)
# ---- Model B: RO4350B 20 mil, wire vias ----
RO = dict(h=0.508e-3, er=3.66, tand=0.0037, w=1.08e-3, wf=0.40e-3, lvia=0.30e-9)
GEOM_B = dict(d1=0.8e-3, d2=1.2e-3, d3=1.0e-3, d4=0.6e-3, d5=1.0e-3)   # realistic 0402 hand-layout pitches

F0 = np.array([2.40e9, 2.45e9, 2.50e9]); FH = np.array([4.9e9, 7.35e9])

def fit(target0, targeth, fixed=None):
    fixed = fixed or {}
    names = [n for n in ("c8", "c9", "c7", "c6", "lf") if n not in fixed]
    x0 = dict(c8=2.4, c9=1.8, c7=2.2, c6=0.6, lf=3.0)          # pF, mm
    lo = dict(c8=0.5, c9=0.3, c7=0.3, c6=0.2, lf=1.0); hi = dict(c8=6, c9=5, c7=5, c6=3, lf=12)
    def unpack(x):
        v = dict(fixed); v.update(dict(zip(names, x)))
        return dict(GEOM_B, l1=1.2e-9, c8=v["c8"] * 1e-12, c9=v["c9"] * 1e-12, c7=v["c7"] * 1e-12,
                    c6=v["c6"] * 1e-12, lf=v["lf"] * 1e-3)
    def res(x):
        p = unpack(x)
        g = lambda z: (z - 50) / (z + 50)
        e0 = g(zin(F0, p, RO)) - g(target0); eh = g(zin(FH, p, RO)) - g(targeth)
        return np.concatenate([e0.real, e0.imag, 0.15 * eh.real, 0.15 * eh.imag])
    r = least_squares(res, [x0[n] for n in names], bounds=([lo[n] for n in names], [hi[n] for n in names]))
    v = dict(fixed); v.update(dict(zip(names, r.x)))
    return v, unpack(r.x), np.abs(res(r.x)[:6]).max()

if __name__ == "__main__":
    np.set_printoptions(precision=2, suppress=True)
    for nm, s in (("eval 50ohm line", (EVAL["w"], EVAL["h"], EVAL["er"])), ("eval feed", (EVAL["wf"], EVAL["h"], EVAL["er"])),
                  ("RO4350B 1.10mm", (RO["w"], RO["h"], RO["er"])), ("RO4350B feed 0.40mm", (RO["wf"], RO["h"], RO["er"]))):
        print("%-22s Z0=%.1f eeff=%.2f" % ((nm,) + mstrip(*s)))
    t0, th = zin(F0, P_EVAL, EVAL), zin(FH, P_EVAL, EVAL)
    print("\nA) eval-board load at PA pad  2.40/2.45/2.50 GHz:", t0, " 2f0,3f0:", th)
    print("   sensitivity of that estimate (2.45 GHz):")
    for lab, sub, pp in (("h=0.15mm", dict(EVAL, h=0.15e-3, w=0.28e-3), P_EVAL), ("h=0.30mm", dict(EVAL, h=0.30e-3, w=0.57e-3), P_EVAL),
                         ("all lengths -30%", EVAL, {k: v * (0.7 if k[0] in "dl" and k != "l1" else 1) for k, v in P_EVAL.items()}),
                         ("all lengths +30%", EVAL, {k: v * (1.3 if k[0] in "dl" and k != "l1" else 1) for k, v in P_EVAL.items()}),
                         ("feed 2.0mm", EVAL, dict(P_EVAL, lf=2.0e-3)), ("feed 4.0mm", EVAL, dict(P_EVAL, lf=4.0e-3))):
        print("     %-18s %s" % (lab, zin(F0[1:2], pp, sub)))
    naive = dict(GEOM_B, **{k: P_EVAL[k] for k in ("c8", "c9", "c7", "c6", "l1", "lf")})
    print("\nB0) RO4350B with UNCHANGED eval values:", zin(F0, naive, RO))
    v, p, err = fit(t0, th)
    print("\nB1) continuous fit:", {k: round(x, 2) for k, x in v.items()}, "max |dGamma| =", round(err, 4))
    std = lambda x: min([0.5, 0.6, 0.7, 0.75, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3, 4.7], key=lambda s: abs(s - x))
    fx = {k: std(v[k]) for k in ("c8", "c9", "c7", "c6")}
    v2, p2, err2 = fit(t0, th, fixed=fx)
    print("B2) standard values:", {k: round(x, 2) for k, x in v2.items()}, "max |dGamma| =", round(err2, 4))
    print("    load at PA pad:", zin(F0, p2, RO), " 2f0,3f0:", zin(FH, p2, RO))
    import json; json.dump(dict(eval=P_EVAL, ro_naive=naive, ro_final=p2), open(__file__.replace("match_model.py", "match_values.json"), "w"), indent=1)
