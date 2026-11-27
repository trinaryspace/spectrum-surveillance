"""50-ohm microstrip width on RO4350B 20 mil from the ADS MLIN model (the model LineCalc runs on),
swept 0.9-1.3 mm, 0.4-10 GHz. Same MSUB line as the PA project (../../2.4G_PA/ads_sim/run_ads.py).
Run:  HPEESOF_DIR=<ADS> <ADS>/tools/python/python.exe line50.py"""
import os, sys, time
from pathlib import Path
import numpy as np
os.environ.setdefault("HOME", os.environ.get("USERPROFILE", ""))
from keysight.edatoolbox import ads
import keysight.ads.dataset as dataset

HERE = Path(__file__).resolve().parent
BS = chr(92)
MSUB = ('model MSub1 MSUB H=0.508 mm Er=3.66 Mur=1 Cond=5.8e7 Hu=3.9e+34 mil T=35 um TanD=0.0037 Rough=0 mm '
        'DielectricLossModel=1 FreqForEpsrTanD=1.0 GHz LowFreqForTanD=1.0 kHz HighFreqForTanD=1.0 THz RoughnessModel=2')
SP_TAIL = ['S_Param:SP1 CalcS=yes CalcY=no CalcZ=no GroupDelayAperture=1e-4 FreqConversion=no FreqConversionPort=1 StatusLevel=2 CalcNoise=no SortNoise=0 BandwidthForNoise=1.0 Hz DevOpPtLevel=0 SPSS_WSP=yes ' + BS,
           'SweepVar="freq" SweepPlan="SP1_stim" OutputPlan="SP1_Output"', 'SweepPlan: SP1_stim Start=0.4 GHz Stop=10.0 GHz Step=0.2 GHz',
           'OutputPlan:SP1_Output ' + BS, '      Type="Output" ' + BS, '      UseEquationNestLevel=yes ' + BS, '      EquationNestLevel=2 ' + BS,
           '      UseSavedEquationNestLevel=yes ' + BS, '      SavedEquationNestLevel=2']

def run(name, lines):
    out = HERE / "runs" / name; out.mkdir(parents=True, exist_ok=True)
    net = "\n".join(lines) + "\n"; (out / (name + ".net")).write_text(net)
    for attempt in range(4):
        try: ads.CircuitSimulator().run_netlist(net, output_dir=str(out)); break
        except Exception as e:
            print("ADS run failed (%s): %r" % (name, e)); time.sleep(20)
    else: sys.exit("FAIL: ADS did not simulate " + name)
    return dataset.open(out / (name + ".ds"))

if __name__ == "__main__":
    name = "line50"
    L = ['Options ResourceUsage=yes UseNutmegFormat=no EnableOptim=no TopDesignName="%s"' % name, MSUB, "Wv=1.08",
         'Port:Term1 a 0 Num=1 Z=50 Ohm Noise=no', 'Port:Term2 b 0 Num=2 Z=50 Ohm Noise=no',
         'MLIN2:TL1 a b Subst="MSub1" W=Wv mm L=20 mm Wall1=1.0E+30 mil Wall2=1.0E+30 mil Mod=1',
         'ParamSweep:Sweep1 SimInstanceName[1]="SP1" SweepVar="Wv" SweepPlan="Sweep1_stim"',
         'SweepPlan: Sweep1_stim Start=0.90 Stop=1.30 Step=0.01'] + SP_TAIL
    ds = run(name, L)
    df = ds["Sweep1.SP1.SP"].to_dataframe().reset_index()
    best = None
    for w, g in df.groupby("Wv"):
        s11 = np.abs(g["S[1,1]"].to_numpy(complex)).max()
        if best is None or s11 < best[1]: best = (w, s11, g)
    w, s11, g = best
    f = g["freq"].to_numpy(float); S11 = g["S[1,1]"].to_numpy(complex); S21 = g["S[2,1]"].to_numpy(complex)
    # characteristic impedance from the symmetric 2-port: Zc = 50*sqrt(((1+S11)^2-S21^2)/((1-S11)^2-S21^2))
    zc = 50 * np.sqrt(((1 + S11) ** 2 - S21 ** 2) / ((1 - S11) ** 2 - S21 ** 2))
    print("ADS MLIN, RO4350B 0.508 mm, 35 um Cu: best W = %.2f mm, max|S11| 0.4-10 GHz = %.1f dB" % (w, 20 * np.log10(s11)))
    for fq in (0.4e9, 2.4e9, 6e9, 10e9):
        i = np.argmin(abs(f - fq)); print("  %5.1f GHz  Zc = %.2f ohm   |S21| over 20 mm = %.3f dB" % (f[i] / 1e9, abs(zc[i].real), 20 * np.log10(abs(S21[i]))))
    g108 = df[np.isclose(df["Wv"], 1.08)]
    print("W = 1.08 mm (PA board width): max|S11| = %.1f dB" % (20 * np.log10(np.abs(g108["S[1,1]"].to_numpy(complex)).max())))
    print("PASS")
