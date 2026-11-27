"""Minimal-change fit: keep C7/C6/L1/C13 as on the eval board, set the feed-trace length for the
same stub reactance, and re-fit only C8 and C9 for the wire-via inductance."""
import json, numpy as np
from scipy.optimize import brentq, least_squares
import match_model as m
np.set_printoptions(precision=2, suppress=True)
f1 = m.F0[1:2]
t0, th = m.zin(m.F0, m.P_EVAL, m.EVAL), m.zin(m.FH, m.P_EVAL, m.EVAL)
g = lambda z: (z - 50) / (z + 50)

def stub(lf, sub):
    z0, ee = m.mstrip(sub["wf"], sub["h"], sub["er"]); bl = 2 * np.pi * f1 * np.sqrt(ee) / m.C0 * lf
    zc = m.cap_z(f1, 47e-12, m.ESL, m.ESR, sub["lvia"])
    return (z0 * (zc + 1j * z0 * np.tan(bl)) / (z0 + 1j * zc * np.tan(bl)))[0]

xe = stub(m.P_EVAL["lf"], m.EVAL)
print("eval feed stub at 2.45 GHz: %.2f%+.2fj ohm  (= %.2f nH shunt)" % (xe.real, xe.imag, xe.imag / (2 * np.pi * 2.45e9) * 1e9))
out = {}
for tag, lvia, wf in (("single wire via per shunt part (0.30 nH)", 0.30e-9, 0.5e-3), ("two wire vias per shunt part (0.15 nH)", 0.15e-9, 0.5e-3)):
    ro = dict(m.RO, lvia=lvia, wf=wf)
    lf = brentq(lambda l: stub(l, ro).imag - xe.imag, 0.2e-3, 15e-3)
    base = dict(m.GEOM_B, l1=1.2e-9, c7=2.4e-12, c6=0.75e-12, lf=lf)
    def res(x, w=1.0):
        p = dict(base, c8=x[0] * 1e-12, c9=x[1] * 1e-12)
        e = g(m.zin(m.F0, p, ro)) - g(t0); return np.concatenate([e.real, e.imag])
    r = least_squares(res, [2.4, 1.8], bounds=([0.3, 0.2], [6, 6]))
    vals = [0.5, 0.75, 1.0, 1.2, 1.5, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9]
    best = min(((a, b) for a in vals for b in vals), key=lambda ab: np.abs(res(ab)).max())
    p = dict(base, c8=best[0] * 1e-12, c9=best[1] * 1e-12)
    print("\n%s, feed trace W=%.1f mm L=%.2f mm" % (tag, wf * 1e3, lf * 1e3))
    print("  continuous: C8=%.2f pF C9=%.2f pF | stocked values: C8=%.1f C9=%.1f, max|dGamma|=%.3f" % (r.x[0], r.x[1], best[0], best[1], np.abs(res(best)).max()))
    print("  load at pad:", m.zin(m.F0, p, ro), " target:", t0)
    print("  2f0,3f0:", m.zin(m.FH, p, ro), " target:", th)
    out[tag] = dict(sub=ro, p=p)
json.dump(dict(eval=dict(sub=m.EVAL, p=m.P_EVAL), **out), open("match_values.json", "w"), indent=1)
