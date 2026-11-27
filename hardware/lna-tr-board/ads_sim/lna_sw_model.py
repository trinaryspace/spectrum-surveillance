"""Closed-form model of the T/R revision: RFSW6024 switch - PMA2-63LN+ LNA board - RFSW6024 switch.
Builds on lna_model.py (same LNA de-embedding, same microstrip functions). Switch data are Qorvo's
de-embedded 2-port files (100 kHz - 8 GHz, VDD 5.5 V), so everything here stops at 8 GHz.
  RX : J1 (antenna) - line - neck - U2 RFC>RF1 - neck - line - C1 - LNA - C2 - line - neck - U3 RF1>RFC - neck - line - J2 (radio)
  TX : J4 (from PA output) - line - neck - U2 RF2>RFC - neck - line - J1 (antenna)
ADS re-simulates the RX chain (run_ads_sw.py)."""
import json
from pathlib import Path
import numpy as np
import lna_model as m

HERE = Path(__file__).resolve().parent
SWDIR = HERE.parent / "vendor" / "switch" / "RFSW6024_sparams" / "RFSW6024_over_temp_deembed" / "over_temp_deembed" / "25C"
def swfile(path, vc): return SWDIR / ("S2P(1-2)_sn(70)_path(%s)_Vdd(5.5)_Vc(%s)_Ven(0)_Temp(25C)_dmbd(y).s2p" % (path, vc))
# truth table (datasheet): VEN = 0, VCTL = 1 -> RFC-RF1 on ; VCTL = 0 -> RFC-RF2 on.  RF1 = LNA side, RF2 = PA side.
SW = dict(rx_thru=swfile("RFC_to_RF1", "5.5"),      # receive: RFC-RF1 on
          tx_thru=swfile("RFC_to_RF2", "0"),        # transmit: RFC-RF2 on
          tx_leak_c=swfile("RFC_to_RF1", "0"),      # transmit: antenna port to LNA port (isolation)
          tx_leak_t=swfile("RF2_to_RF1", "0"),      # transmit: PA port to LNA port (isolation)
          rx_leak_t=swfile("RF2_to_RF1", "5.5"))    # receive: PA port to LNA port
# geometry added by the switches (m); the LNA core keeps lna_model.GEOM
GS = dict(lj=2.5e-3,       # U.FL pad -> start of the RFC neck (J1 and J2)
          nc=1.5e-3,       # RFC neck: 0.30 mm wide, long enough to clear the VDD/VCTL fan-out beside the RFC pad
          nt=0.65e-3,      # RF1 neck, 0.30 mm wide
          ntx=1.0e-3,      # RF2 neck (leaves the pad at 45 degrees towards the PA connector)
          wn=0.30e-3,
          lu=1.2e-3,       # U2 RF1 neck -> C1   and   C2 -> U3 RF1 neck
          lt=3.0e-3)       # RF2 neck -> J4 / J5 pad (TX lines)
PA_GAIN_DB = 33.0          # assumed small-signal gain of the PA board for the loop estimate (not measured)

def read_any(path):
    rows = [list(map(float, ln.split())) for ln in open(path) if ln.strip() and ln[0] not in "!#"]
    hdr = [ln for ln in open(path) if ln.startswith("#")][0].upper().split(); assert hdr[1:4] == ["HZ", "S", "DB"], hdr
    a = np.array(rows); c = lambda i: 10 ** (a[:, i] / 20) * np.exp(1j * np.deg2rad(a[:, i + 1]))
    return a[:, 0], np.array([[c(1), c(5)], [c(3), c(7)]]).transpose(2, 0, 1)
def on_grid(path, f):
    """switch file interpolated (magnitude and unwrapped phase) onto frequency grid f."""
    fs, s = read_any(path); out = np.zeros((len(f), 2, 2), complex)
    for i in range(2):
        for j in range(2):
            out[:, i, j] = np.interp(f, fs, abs(s[:, i, j])) * np.exp(1j * np.interp(f, fs, np.unwrap(np.angle(s[:, i, j]))))
    return out
def flip(s): return s[:, ::-1, ::-1]
neck = lambda f, l: m.line(f, GS["wn"], l, m.RO)
w50 = lambda f, l: m.line(f, m.RO["w"], l, m.RO)

def lna_core(f, dev, lg):
    """C1 ... C2 of the existing board (its J1-C1 and C2-J2 lines removed)."""
    g = m.GEOM
    return m.chain(m.series(m.cap_z(f, "c1")), w50(f, g["lb"]), m.line(f, g["wn"], g["ln"], m.RO), m.add_ground_l(dev, f, lg),
                   m.line(f, g["wn"], g["ln"], m.RO), w50(f, g["lc1"]), m.shunt(m.bias_y(f, m.LVIA2, m.LVIA1)), w50(f, g["lc2"]), m.series(m.cap_z(f, "c2")))
def rx_in(f, gs=GS):   return m.chain(w50(f, gs["lj"]), neck(f, gs["nc"]), m.s2a(on_grid(SW["rx_thru"], f)), neck(f, gs["nt"]), w50(f, gs["lu"]))
def rx_out(f, gs=GS):  return m.chain(w50(f, gs["lu"]), neck(f, gs["nt"]), m.s2a(flip(on_grid(SW["rx_thru"], f))), neck(f, gs["nc"]), w50(f, gs["lj"]))
def rx(f, dev, lg=m.LG_NOM, gs=GS): return m.a2s(m.chain(rx_in(f, gs), lna_core(f, dev, lg), rx_out(f, gs)))
def tx(f, gs=GS):      return m.a2s(m.chain(w50(f, gs["lt"]), neck(f, gs["ntx"]), m.s2a(flip(on_grid(SW["tx_thru"], f))), neck(f, gs["nc"]), w50(f, gs["lj"])))

FT = np.array([0.4, 1, 2, 2.4, 3, 4, 5, 6, 8]) * 1e9
def table(tag, f, s, stab=True):
    i = [np.argmin(abs(f - x)) for x in FT]; print("\n%s" % tag); print("  GHz    " + " ".join("%6.1f" % (f[j] / 1e9) for j in i))
    rows = [("S21 dB ", m.db(s[:, 1, 0])), ("S11 dB ", m.db(s[:, 0, 0])), ("S22 dB ", m.db(s[:, 1, 1]))]
    if stab:
        k, mu, mup = m.stab(s); rows += [("K      ", k), ("mu     ", mu)]
    for nm, v in rows: print("  %s" % nm + " ".join("%6.2f" % v[j] for j in i))
    if stab: print("  min mu = %.3f at %.2f GHz, min mu' = %.3f at %.2f GHz  (10 MHz - 8 GHz)" % (mu.min(), f[np.argmin(mu)] / 1e9, mup.min(), f[np.argmin(mup)] / 1e9))

if __name__ == "__main__":
    fa, sm = m.read_s2p(m.S2P_DIR / m.NOMINAL); k8 = fa <= 8e9; f = fa[k8]; dev = m.device(fa, sm)[k8]
    sw = on_grid(SW["rx_thru"], f)
    table("Switch alone, RFC-RF1 on (Qorvo de-embedded data, VDD 5.5 V)", f, sw, stab=False)
    table("A) LNA board without switches (previous revision, as drawn)", f, m.board(fa, m.device(fa, sm))[k8])
    s_rx = rx(f, dev)
    table("B) RECEIVE: antenna J1 -> radio J2 through both switches and the LNA", f, s_rx)
    table("B2) same, paddle vias under U1 left out (Lg = %.3f nH)" % (m.LG_STRAP * 1e9), f, rx(f, dev, m.LG_STRAP))
    table("B3) same as B, RFC necks 0.6 mm instead of 1.5 mm (not buildable: shows what the long neck costs)", f, rx(f, dev, gs=dict(GS, nc=0.6e-3)))
    s_tx = tx(f)
    table("C) TRANSMIT: from PA output J4 -> antenna J1", f, s_tx, stab=False)
    # --- noise figure estimate: vendor 50-ohm NF + everything dissipative ahead of the LNA ---
    sin = m.a2s(rx_in(f)); NFV = {0.4e9: 0.55, 1e9: 0.57, 2e9: 0.54, 2.4e9: 0.62, 4e9: 0.70, 6e9: 1.00}
    print("\nReceive noise figure estimate (dB) = vendor LNA NF + loss ahead of the LNA (switch, necks, lines)")
    for fq, nfv in NFV.items():
        i = np.argmin(abs(f - fq)); il = -m.db(sin[i, 1, 0]); print("   %4.1f GHz: input network loss %.2f dB -> NF about %.1f dB (was %.2f without the switch)" % (fq / 1e9, il, nfv + il - 0.05, nfv - 0.05))
    # --- transmit-mode leakage and loop gain ---
    lc, lt = on_grid(SW["tx_leak_c"], f), on_grid(SW["tx_leak_t"], f); core = m.a2s(lna_core(f, dev, m.LG_NOM))
    print("\nTransmit mode (both switches on the PA path), +30 dBm from the PA:")
    for fq in (2.4e9, 2.5e9):
        i = np.argmin(abs(f - fq)); iso = -m.db(lt[i, 1, 0]); g = m.db(core[i, 1, 0])
        print("   %.2f GHz: TX loss J4-J1 %.2f dB, return loss at J4 %.1f dB | PA port to LNA port isolation %.0f dB -> %.0f dBm at the LNA input" %
              (f[i] / 1e9, -m.db(s_tx[i, 1, 0]), -m.db(s_tx[i, 0, 0]), iso, 30 - iso))
        print("             loop PA -> U2 leak -> LNA (if left ON, %.1f dB) -> U3 leak -> PA (%.0f dB assumed): %.0f dB" % (g, PA_GAIN_DB, -iso + g - iso + PA_GAIN_DB))
    worst = np.argmax(m.db(lt[:, 1, 0])[f >= 0.4e9]) + np.argmax(f >= 0.4e9)
    print("   worst switch isolation 0.4-8 GHz: %.0f dB at %.1f GHz" % (-m.db(lt[worst, 1, 0]), f[worst] / 1e9))
    # switch data resampled on the analysis grid, plain file names, for ADS (run_ads_sw.py)
    m.write_s2p(HERE / "sw_rx_thru.s2p", f, sw, "RFSW6024 RFC(1)-RF1(2) on, VDD 5.5 V, 25 C, Qorvo de-embedded data resampled by lna_sw_model.py")
    m.write_s2p(HERE / "device_deembedded_8g.s2p", f, m.a2s(dev), "PMA2-63LN+ de-embedded device (see lna_model.py), 10 MHz - 8 GHz")
    json.dump(dict(gs=GS, sw={k: str(v) for k, v in SW.items()}), open(HERE / "board_values_sw.json", "w"), indent=1)
