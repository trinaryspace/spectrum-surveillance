"""Simulate the PMA2-63LN+ board in Keysight ADS (hpeesofsim: S2P device, MLIN/MSUB lines, VIAGND) and
cross-check against the closed-form model in lna_model.py. Same flow as ../../2.4G_PA/ads_sim/run_ads.py.
Run:  HPEESOF_DIR=<ADS> <ADS>/tools/python/python.exe run_ads.py   (run lna_model.py first: it writes device_deembedded.s2p)"""
import os, sys, time
from pathlib import Path
import numpy as np
os.environ.setdefault("HOME", os.environ.get("USERPROFILE", ""))
from keysight.edatoolbox import ads
import keysight.ads.dataset as dataset
import lna_model as m

HERE = Path(__file__).resolve().parent
BS = chr(92)
MSUB = ('model MSub1 MSUB H=%.4f mm Er=%g Mur=1 Cond=5.8e7 Hu=3.9e+34 mil T=35 um TanD=%g Rough=0 mm DielectricLossModel=1 '
        'FreqForEpsrTanD=1.0 GHz LowFreqForTanD=1.0 kHz HighFreqForTanD=1.0 THz RoughnessModel=2' % (m.RO["h"] * 1e3, m.RO["er"], m.RO["tand"]))
def sp(start, stop, step, noise=False):
    return ['S_Param:SP1 CalcS=yes CalcY=no CalcZ=no GroupDelayAperture=1e-4 FreqConversion=no FreqConversionPort=1 StatusLevel=2 CalcNoise=%s SortNoise=0 BandwidthForNoise=1.0 Hz DevOpPtLevel=0 SPSS_WSP=yes %s' % ("yes NoiseInputPort=1 NoiseOutputPort=2" if noise else "no", BS),
            'SweepVar="freq" SweepPlan="SP1_stim" OutputPlan="SP1_Output"', 'SweepPlan: SP1_stim Start=%s Stop=%s Step=%s' % (start, stop, step),
            'OutputPlan:SP1_Output ' + BS, '      Type="Output" ' + BS, '      UseEquationNestLevel=yes ' + BS, '      EquationNestLevel=2 ' + BS,
            '      UseSavedEquationNestLevel=yes ' + BS, '      SavedEquationNestLevel=2']
def run(name, lines):
    out = HERE / "runs" / name; out.mkdir(parents=True, exist_ok=True)
    net = "\n".join(lines) + "\n"; (out / (name + ".net")).write_text(net)
    for attempt in range(4):
        try: ads.CircuitSimulator().run_netlist(net, output_dir=str(out)); break
        except Exception as e:
            msg = [l.strip() for l in str(e).replace(BS + "n", chr(10)).splitlines() if "rror" in l or "Value" in l][:6]
            print("ADS run failed (%s): %s" % (name, " / ".join(msg) or repr(e)[:300])); time.sleep(20)
    else: sys.exit("FAIL: ADS did not simulate " + name)
    return dataset.open(out / (name + ".ds"))["SP1.SP"].to_dataframe().reset_index()
mm = lambda v: "%.4f mm" % (v * 1e3)
def tl(n, a, b, w, l): return 'MLIN2:%s %s %s Subst="MSub1" W=%s L=%s Wall1=1.0E+30 mil Wall2=1.0E+30 mil Mod=1' % (n, a, b, mm(w), mm(l))
def cap(n, a, b, key, lextra=0.0, noise="no"):
    c, esr = m.CAPS[key]
    return ['C:%s %s %s_x C=%g pF' % (n, a, n, c * 1e12), 'L:%s_esl %s_x %s L=%g nH R=%g Ohm Noise=%s' % (n, n, b, (m.ESL + lextra) * 1e9, esr, noise)]
def head(name, noise="no"):
    return ['Options ResourceUsage=yes UseNutmegFormat=no EnableOptim=no TopDesignName="%s"' % name, MSUB,
            'Port:Term1 p1 0 Num=1 Z=50 Ohm Noise=%s' % noise, 'Port:Term2 p2 0 Num=2 Z=50 Ohm Noise=%s' % noise]
def in_net(a, b, noise="no"):
    g = m.GEOM
    return [tl("TLa", a, "a1", m.RO["w"], g["la"])] + cap("C1", "a1", "a2", "c1", noise=noise) + [tl("TLb", "a2", "a3", m.RO["w"], g["lb"]), tl("TNi", "a3", b, g["wn"], g["ln"])]

def board_net(name, lg, lvia3=m.LVIA2):
    g = m.GEOM; k = m.L1M
    L = ['#uselib "ckt" , "S2P"'] + head(name) + in_net("p1", "din")
    L += ['S2P:DUT din dout gdev File="%s" Type="touchstone" InterpMode="linear" InterpDom="" ExtrapMode="constant" Temp=27.0 CheckPassivity=0' % (HERE / "device_deembedded.s2p").as_posix(),
          'L:Lg gdev 0 L=%g nH R=1e-6 Ohm' % (lg * 1e9),
          tl("TNo", "dout", "b1", g["wn"], g["ln"]), tl("TLc1", "b1", "tee", m.RO["w"], g["lc1"]),
          # L1 = Coilcraft 0402CS-56N lumped model: R2 + [(R1 + C) || (k*sqrt(f) + L)]
          'R:L1_r2 tee l1a R=%g Ohm' % k["R2"], 'R:L1_r1 l1a l1b R=%g Ohm' % k["R1"], 'C:L1_c l1b vdd C=%g pF' % (k["C"] * 1e12),
          'Z_Port:L1_rv l1a l1c Z[1,1]=%g*sqrt(freq)' % k["k"], 'L:L1_l l1c vdd L=%g nH' % (k["L"] * 1e9)]
    L += cap("C3", "vdd", "0", "c3", lvia3) + cap("C4", "vdd", "0", "c4", m.LVIA1)
    L += [tl("TLc2", "tee", "b2", m.RO["w"], g["lc2"])] + cap("C2", "b2", "b3", "c2") + [tl("TLd", "b3", "p2", m.RO["w"], g["ld"])]
    return L + sp("0.01 GHz", "26.0 GHz", "0.01 GHz")

def smat(df):
    return df["freq"].to_numpy(float), np.array([[df["S[1,1]"].to_numpy(complex), df["S[1,2]"].to_numpy(complex)],
                                                 [df["S[2,1]"].to_numpy(complex), df["S[2,2]"].to_numpy(complex)]]).transpose(2, 0, 1)
if __name__ == "__main__":
    # ---------- 1. soldered-wire via inductance from the ADS VIAGND model ----------
    print("1) Wire-via inductance, ADS VIAGND (solid wire = hole diameter D, wall thickness 0.49 D), RO4350B 0.508 mm")
    vias = {}
    for tag, d, w in (("0.5 mm wire in 0.6 mm hole, 1.0 mm pad", 0.5e-3, 1.0e-3), ("0.3 mm wire in 0.4 mm hole under paddle, 0.6 mm land", 0.3e-3, 0.6e-3)):
        name = "via_%d" % round(d * 1e4)
        df = run(name, ['Options ResourceUsage=yes UseNutmegFormat=no EnableOptim=no TopDesignName="%s"' % name, MSUB, 'Port:Term1 p1 0 Num=1 Z=50 Ohm Noise=no',
                        'VIAGND:V1 p1 Subst="MSub1" D=%s T=%s Rho=0.71 W=%s' % (mm(d), mm(d * 0.49), mm(w))] + sp("0.5 GHz", "10.0 GHz", "0.5 GHz"))
        f = df["freq"].to_numpy(float); s = df["S[1,1]"].to_numpy(complex); z = 50 * (1 + s) / (1 - s); l = z.imag / (2 * np.pi * f)
        h = m.RO["h"] * 1e3; lcf = 0.2 * h * (np.log(4 * h / (d * 1e3)) + 1)                   # nH, straight round wire of length h
        i = np.argmin(abs(f - 2.5e9)); vias[d] = l[i]
        print("   %-52s ADS %.3f nH at 2.5 GHz (%.3f at 10 GHz) | closed-form wire formula %.3f nH" % (tag, l[i] * 1e9, l[-1] * 1e9, lcf))
    print("   decoupling caps C3/C4 keep the PA project's %.2f / %.2f nH (one / two vias incl. the pad-to-via track); the result is insensitive to it" % (m.LVIA1 * 1e9, m.LVIA2 * 1e9))
    print("   device-ground network (paddle vias + N/S straps + strap vias), ADS VIAGND + MLIN vs closed form:")
    g = m.GND; lg_ads = {}
    for tag, pv in (("as drawn", True), ("straps only", False)):
        name = "gnd_%d" % pv
        L = ['Options ResourceUsage=yes UseNutmegFormat=no EnableOptim=no TopDesignName="%s"' % name, MSUB, 'Port:Term1 p1 0 Num=1 Z=50 Ohm Noise=no']
        if pv: L += ['VIAGND:VP%d p1 Subst="MSub1" D=%s T=%s Rho=0.71 W=0.6 mm' % (i, mm(g["d_pad"]), mm(g["d_pad"] * 0.49)) for i in range(g["n_pad"])]
        for sd in "NS":
            L += [tl("TS" + sd, "p1", "s" + sd, g["ws"], g["ls"]), tl("TF" + sd, "s" + sd, "f" + sd, g["wf"], g["lf"])]
            L += ['VIAGND:V%s%d f%s Subst="MSub1" D=%s T=%s Rho=0.71 W=1.0 mm' % (sd, i, sd, mm(g["d_via"]), mm(g["d_via"] * 0.49)) for i in range(g["n_via"])]
        df = run(name, L + sp("0.5 GHz", "10.0 GHz", "0.5 GHz"))
        f = df["freq"].to_numpy(float); s = df["S[1,1]"].to_numpy(complex); z = 50 * (1 + s) / (1 - s); l = z.imag / (2 * np.pi * f); i = np.argmin(abs(f - 2.5e9))
        lg_ads[pv] = l[i]
        print("     %-12s ADS %.3f nH at 2.5 GHz (%.3f at 6 GHz, %.3f at 10 GHz) | closed form %.3f nH" % (tag, l[i] * 1e9, l[np.argmin(abs(f - 6e9))] * 1e9, l[-1] * 1e9, m.ground_l(pv) * 1e9))

    # ---------- 2. full board, four device-ground cases ----------
    fv, sv = m.read_s2p(m.S2P_DIR / m.NOMINAL); dev = m.device(fv, sv)
    print("\n2) Full board in ADS vs closed-form model (same topology, same de-embedded device file)")
    res = {}
    for i, (lg, why) in enumerate(m.LG_CASES):
        f, s = smat(run("board_%d" % i, board_net("board_%d" % i, lg)))
        m.table("ADS: our board, Lg = %.3f nH (%s)" % (lg * 1e9, why), f, s)
        idx = [np.argmin(abs(f - x)) for x in fv]; assert max(abs(f[idx] - fv)) < 1e3
        sc = m.board(fv, dev, lg); sa = s[idx]; band = (fv >= 0.1e9) & (fv <= 10e9)
        d21 = abs(m.db(sa[:, 1, 0]) - m.db(sc[:, 1, 0]))[band]
        dg = max(abs(sa[:, i_, j_] - sc[:, i_, j_])[band].max() for i_, j_ in ((0, 0), (1, 1)))
        k_a, mu_a, _ = m.stab(sa); k_c, mu_c, _ = m.stab(sc)
        print("  cross-check 0.1-10 GHz: max |d gain| = %.2f dB, max |d S11|,|d S22| (linear) = %.3f, max |d mu| = %.3f" % (d21.max(), dg, abs(mu_a - mu_c)[band].max()))
        res[lg] = (f, s)

    # ---------- 3. noise: passive input network (ADS noise analysis) ----------
    print("\n3) Input network (J1 pad - line - C1 - line - neck) noise figure and loss, ADS CalcNoise")
    df = run("innet", head("innet", "yes") + in_net("p1", "p2", "yes") + sp("0.4 GHz", "10.0 GHz", "0.2 GHz", noise=True))
    cols = [c for c in df.columns if "nf" in c.lower() or "NF" in c]; print("   noise columns in dataset:", cols)
    f = df["freq"].to_numpy(float); il = -m.db(df["S[2,1]"].to_numpy(complex)); mis = -10 * np.log10(1 - abs(df["S[1,1]"].to_numpy(complex)) ** 2)
    nfcol = [c for c in df.columns if c.lower().startswith("nf(2)") or c.lower() == "nf[2]"]
    nf = df[nfcol[0]].to_numpy(float) if nfcol else None
    NFV = {0.4e9: 0.55, 1e9: 0.57, 2e9: 0.54, 2.4e9: 0.62, 4e9: 0.70, 6e9: 1.00}     # vendor View Data, 5.0 V, Vladj open, +25 C, on the eval board
    print("   GHz   our input loss dB  (dissipative)   ADS nf(2) dB   eval input loss (est.)   vendor NF   -> board NF estimate")
    for fq, nfv in NFV.items():
        i = np.argmin(abs(f - fq)); diss = il[i] - mis[i]
        le = m.LOSS_EVAL * np.sqrt(fq / 6e9) + 0.02                               # eval connector+trace estimate + its C1
        print("   %4.1f      %.3f            %.3f          %s          %.3f                %.2f          %.2f" %
              (fq / 1e9, il[i], diss, ("%.3f" % nf[i]) if nf is not None else "  n/a", le, nfv, nfv - le + diss))

    # ---------- 4. plot ----------
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    fig, ax = plt.subplots(2, 2, figsize=(12, 8)); ax = ax.ravel()
    k0, mu0, _ = m.stab(sv)
    for a, y in zip(ax, (m.db(sv[:, 1, 0]), m.db(sv[:, 0, 0]), m.db(sv[:, 1, 1]), mu0)): a.plot(fv / 1e9, y, "k--", lw=1.2, label="vendor eval board (measured)")
    for (lg, why), col in zip(m.LG_CASES, ("#2a78d6", "#1baf5c", "#e8912d", "#d6453d")):
        f, s = res[lg]; k, mu, _ = m.stab(s)
        for a, y in zip(ax, (m.db(s[:, 1, 0]), m.db(s[:, 0, 0]), m.db(s[:, 1, 1]), mu)): a.plot(f / 1e9, y, color=col, lw=1.4, label="Lg = %.3f nH (%s)" % (lg * 1e9, why))
    for a, (yl, lim) in zip(ax, (("Gain |S21| (dB)", (0, 26)), ("Input return loss S11 (dB)", (-30, 0)), ("Output return loss S22 (dB)", (-20, 3)), ("Stability factor mu (source)", (0, 2)))):
        a.set_xlim(0, 12); a.set_ylim(*lim); a.set_xlabel("GHz"); a.set_ylabel(yl); a.grid(True, alpha=0.4); a.axvspan(0.4, 6, alpha=0.07, color="gray")
    ax[3].axhline(1, color="k", lw=0.8); ax[0].legend(fontsize=7.5)
    fig.suptitle("PMA2-63LN+ on RO4350B 20 mil, wire vias (ADS: S2P device + MLIN) vs device-ground inductance"); fig.tight_layout(); fig.savefig(HERE / "lna_ads.png", dpi=130)
    print("\nPASS: ADS simulated %d board cases; plot lna_ads.png" % len(res))
