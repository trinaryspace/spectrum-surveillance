"""Re-simulate the output-match models in Keysight ADS (hpeesofsim, MLIN/MSUB models) and
compare the load presented to the PA pad with the closed-form numbers in match_model.py."""
import json, os, sys, time
from pathlib import Path
import numpy as np
os.environ.setdefault("HOME", os.environ.get("USERPROFILE", ""))
from keysight.edatoolbox import ads
import keysight.ads.dataset as dataset
import match_model as m

HERE = Path(__file__).resolve().parent
def netlist(name, sub, p):
    mm = lambda v: "%.4f mm" % (v * 1e3)
    L = ['Options ResourceUsage=yes UseNutmegFormat=no EnableOptim=no TopDesignName="%s"' % name,
         'model MSub1 MSUB H=%s Er=%g Mur=1 Cond=5.8e7 Hu=3.9e+34 mil T=35 um TanD=%g Rough=0 mm DielectricLossModel=1 FreqForEpsrTanD=1.0 GHz LowFreqForTanD=1.0 kHz HighFreqForTanD=1.0 THz RoughnessModel=2' % (mm(sub["h"]), sub["er"], sub["tand"]),
         'Port:Term1 pad 0 Num=1 Z=50 Ohm Noise=no', 'Port:Term2 out 0 Num=2 Z=50 Ohm Noise=no']
    def tl(n, a, b, w, l): L.append('MLIN2:%s %s %s Subst="MSub1" W=%s L=%s Wall1=1.0E+30 mil Wall2=1.0E+30 mil Mod=1' % (n, a, b, mm(w), mm(l)))
    def cap(n, a, c, lvia):
        L.append('C:%s %s %s_a C=%g pF' % (n, a, n, c * 1e12)); L.append('L:%s_esl %s_a %s_b L=%g nH R=%g Ohm' % (n, n, n, (m.ESL + lvia) * 1e9, m.ESR))
        return n + "_b"
    def shcap(n, a, c): L.append('R:%s_g %s 0 R=1e-6 Ohm' % (n, cap(n, a, c, sub["lvia"])))
    w = sub["w"]
    tl("TL1", "pad", "n8", w, p["d1"]); shcap("C8", "n8", p["c8"])
    tl("TL2", "n8", "n9", w, p["d2"]); shcap("C9", "n9", p["c9"])
    tl("TL3", "n9", "nf", w, p["d3"]); tl("TLF", "nf", "nc3", sub["wf"], p["lf"]); shcap("C3", "nc3", 47e-12)
    tl("TL4", "nf", "n13", w, p["d4"])
    L.append('R:C13_j %s n7 R=1e-6 Ohm' % cap("C13", "n13", 15e-12, 0)); shcap("C7", "n7", p["c7"])
    L.append('L:L1 n7 nl L=%g nH R=%g Ohm' % (p["l1"] * 1e9, 2 * np.pi * 2.45e9 * p["l1"] / 15))
    tl("TL5", "nl", "out", w, p["d5"]); shcap("C6", "out", p["c6"])
    BS = chr(92)
    L += ['S_Param:SP1 CalcS=yes CalcY=no CalcZ=no GroupDelayAperture=1e-4 FreqConversion=no FreqConversionPort=1 StatusLevel=2 CalcNoise=no SortNoise=0 BandwidthForNoise=1.0 Hz DevOpPtLevel=0 SPSS_WSP=yes ' + BS,
          'SweepVar="freq" SweepPlan="SP1_stim" OutputPlan="SP1_Output"', 'SweepPlan: SP1_stim Start=2.0 GHz Stop=8.0 GHz Step=0.05 GHz',
          'OutputPlan:SP1_Output ' + BS, '      Type="Output" ' + BS, '      UseEquationNestLevel=yes ' + BS, '      EquationNestLevel=2 ' + BS, '      UseSavedEquationNestLevel=yes ' + BS, '      SavedEquationNestLevel=2']
    return "\n".join(L) + "\n"

cases = json.load(open(HERE / "match_values.json"))
two = [k for k in cases if k.startswith("two")][0]
cases["RO4350B, eval values unchanged (1 via)"] = dict(sub=dict(m.RO), p=dict(cases[two]["p"], c8=3.0e-12, c9=2.2e-12, lf=m.P_EVAL["lf"]))
np.set_printoptions(precision=2, suppress=True)
rows = {}
for i, (tag, c) in enumerate(cases.items()):
    name = "outmatch_%d" % i; out = HERE / "runs" / name; out.mkdir(parents=True, exist_ok=True)
    net = netlist(name, c["sub"], c["p"]); (out / (name + ".net")).write_text(net)
    for attempt in range(4):
        try: ads.CircuitSimulator().run_netlist(net, output_dir=str(out)); break
        except Exception as e:
            print("ADS run failed (%s): %r" % (tag, e)); time.sleep(20)
    else: sys.exit("FAIL: ADS did not simulate " + tag)
    df = dataset.open(out / (name + ".ds"))["SP1.SP"].to_dataframe().reset_index()
    f = df["freq"].to_numpy(float); s11 = df["S[1,1]"].to_numpy(complex); z = 50 * (1 + s11) / (1 - s11)
    pick = lambda fq: z[np.argmin(abs(f - fq))]
    za = np.array([pick(x) for x in m.F0]); zm = m.zin(m.F0, c["p"], c["sub"])
    print("\n%s\n  ADS   Z at pad 2.40/2.45/2.50: %s   2f0: %s  3f0: %s\n  model Z at pad 2.40/2.45/2.50: %s" % (tag, za, np.round(pick(4.9e9), 2), np.round(pick(7.35e9), 2), zm))
    rows[tag] = (f, z)
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
fig, ax = plt.subplots(1, 2, figsize=(11, 4))
for tag, (f, z) in rows.items():
    k = (f >= 2.2e9) & (f <= 2.7e9); ax[0].plot(f[k] / 1e9, z[k].real, label=tag); ax[1].plot(f[k] / 1e9, z[k].imag, label=tag)
ax[0].set_ylabel("Re Z at PA pad (ohm)"); ax[1].set_ylabel("Im Z at PA pad (ohm)")
for a in ax: a.set_xlabel("GHz"); a.grid(True); a.axvspan(2.4, 2.5, alpha=0.1)
ax[1].legend(fontsize=7); fig.suptitle("Load presented to SKY65900-11 output pad (ADS, MLIN models)"); fig.tight_layout(); fig.savefig(HERE / "pad_load_ads.png", dpi=130)
print("\nPASS: ADS simulated %d cases; plot pad_load_ads.png" % len(rows))
