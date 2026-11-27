"""ADS re-simulation of the T/R revision's receive chain (switch - LNA - switch), cross-checked against lna_sw_model.py.
Run lna_model.py and lna_sw_model.py first. Same flow as run_ads.py."""
import numpy as np
import lna_model as m, lna_sw_model as w, run_ads as r

def rx_net(name, lg):
    g, gs, k = m.GEOM, w.GS, m.L1M
    s2p = lambda n, a, b, fn: 'S2P:%s %s %s 0 File="%s" Type="touchstone" InterpMode="linear" InterpDom="" ExtrapMode="constant" Temp=27.0 CheckPassivity=0' % (n, a, b, (r.HERE / fn).as_posix())
    L = ['#uselib "ckt" , "S2P"'] + r.head(name)
    L += [r.tl("TJ1", "p1", "i1", m.RO["w"], gs["lj"]), r.tl("NC1", "i1", "i2", gs["wn"], gs["nc"]), s2p("U2", "i2", "i3", "sw_rx_thru.s2p"),
          r.tl("NT1", "i3", "i4", gs["wn"], gs["nt"]), r.tl("TU1", "i4", "a1", m.RO["w"], gs["lu"])]
    L += r.cap("C1", "a1", "a2", "c1") + [r.tl("TLb", "a2", "a3", m.RO["w"], g["lb"]), r.tl("TNi", "a3", "din", g["wn"], g["ln"])]
    L += ['S2P:DUT din dout gdev File="%s" Type="touchstone" InterpMode="linear" InterpDom="" ExtrapMode="constant" Temp=27.0 CheckPassivity=0' % (r.HERE / "device_deembedded_8g.s2p").as_posix(),
          'L:Lg gdev 0 L=%g nH R=1e-6 Ohm' % (lg * 1e9), r.tl("TNo", "dout", "b1", g["wn"], g["ln"]), r.tl("TLc1", "b1", "tee", m.RO["w"], g["lc1"]),
          'R:L1_r2 tee l1a R=%g Ohm' % k["R2"], 'R:L1_r1 l1a l1b R=%g Ohm' % k["R1"], 'C:L1_c l1b vdd C=%g pF' % (k["C"] * 1e12),
          'Z_Port:L1_rv l1a l1c Z[1,1]=%g*sqrt(freq)' % k["k"], 'L:L1_l l1c vdd L=%g nH' % (k["L"] * 1e9)]
    L += r.cap("C3", "vdd", "0", "c3", m.LVIA2) + r.cap("C4", "vdd", "0", "c4", m.LVIA1)
    L += [r.tl("TLc2", "tee", "b2", m.RO["w"], g["lc2"])] + r.cap("C2", "b2", "o1", "c2")
    L += [r.tl("TU2", "o1", "o2", m.RO["w"], gs["lu"]), r.tl("NT2", "o2", "o3", gs["wn"], gs["nt"]), s2p("U3", "o4", "o3", "sw_rx_thru.s2p"),   # RFC (port 1) faces J2
          r.tl("NC2", "o4", "o5", gs["wn"], gs["nc"]), r.tl("TJ2", "o5", "p2", m.RO["w"], gs["lj"])]
    return L + r.sp("0.01 GHz", "8.0 GHz", "0.01 GHz")

if __name__ == "__main__":
    fa, sm = m.read_s2p(m.S2P_DIR / m.NOMINAL); k8 = fa <= 8e9; fv = fa[k8]; dev = m.device(fa, sm)[k8]
    print("Receive chain J1 -> J2 (RFSW6024 - LNA - RFSW6024), ADS vs closed form")
    res = {}
    for i, (lg, why) in enumerate(((m.LG_NOM, "as drawn"), (m.LG_STRAP, "U1 paddle vias left out"))):
        f, s = r.smat(r.run("rx_%d" % i, rx_net("rx_%d" % i, lg)))
        w.table("ADS: receive, Lg = %.3f nH (%s)" % (lg * 1e9, why), f, s)
        idx = [np.argmin(abs(f - x)) for x in fv]; assert max(abs(f[idx] - fv)) < 1e3
        sa, sc = s[idx], w.rx(fv, dev, lg); band = fv >= 0.1e9
        print("  cross-check 0.1-8 GHz: max |d gain| = %.2f dB, max |d S11|,|d S22| (linear) = %.3f, max |d mu| = %.3f" %
              (abs(m.db(sa[:, 1, 0]) - m.db(sc[:, 1, 0]))[band].max(), max(abs(sa[:, a, a] - sc[:, a, a])[band].max() for a in (0, 1)), abs(m.stab(sa)[1] - m.stab(sc)[1])[band].max()))
        res[lg] = (f, s)
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    fig, ax = plt.subplots(2, 2, figsize=(12, 8)); ax = ax.ravel(); s0 = m.board(fa, m.device(fa, sm))[k8]; stx = w.tx(fv)
    def draw(f, s, **kw):
        for a, y in zip(ax[:3], (m.db(s[:, 1, 0]), m.db(s[:, 0, 0]), m.db(s[:, 1, 1]))): a.plot(f / 1e9, y, **kw)
    draw(fv, s0, color="k", ls="--", lw=1.2, label="LNA board without switches (previous revision)")
    for (lg, (f, s)), col, lab in zip(res.items(), ("#1baf5c", "#e8912d"), ("receive, as drawn", "receive, U1 paddle vias left out")): draw(f, s, color=col, lw=1.4, label=lab)
    ax[3].plot(fv / 1e9, m.db(stx[:, 1, 0]), color="#2a78d6", lw=1.4, label="transmit loss, PA connector J4 to antenna J1")
    for a, (yl, lim) in zip(ax, (("Receive gain J1 to J2 (dB)", (0, 26)), ("Antenna port return loss S11 (dB)", (-30, 0)), ("Radio port return loss S22 (dB)", (-20, 0)), ("Transmit path S21 (dB)", (-4, 0)))):
        a.set_xlim(0, 8); a.set_ylim(*lim); a.set_xlabel("GHz"); a.set_ylabel(yl); a.grid(True, alpha=0.4); a.axvspan(0.4, 6, alpha=0.07, color="gray")
    ax[0].legend(fontsize=8); ax[3].legend(fontsize=8)
    fig.suptitle("T/R revision: RFSW6024 - PMA2-63LN+ - RFSW6024 on RO4350B 20 mil (ADS; transmit curve closed form)"); fig.tight_layout(); fig.savefig(r.HERE / "lna_sw_ads.png", dpi=130)
    print("\nPASS: ADS simulated %d receive cases; plot lna_sw_ads.png" % len(res))
