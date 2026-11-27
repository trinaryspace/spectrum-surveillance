"""Generate PMA2_63LN_LNA_SW.kicad_pcb (T/R revision: 2x RFSW6024 switches + TPS22917 LNA supply switch) from the
schematic netlist, then run DRC and export fabrication files. Run with the python.exe that ships with KiCad.
Same approach as ../PMA2_63LN_LNA/build_pcb.py and ../../2.4G_PA/SKY65900_PA/build_pcb.py.
All coordinates are mm, relative to U1 centre, y down. RO4350B 0.508 mm, 2 layers, soldered-wire vias.
RF line lengths come from ../ads_sim/board_values.json (LNA core) and board_values_sw.json (switch sections):
they ARE the simulated geometry. Nothing crosses on the top layer; the bottom layer stays an unbroken ground plane.
  +5 V runs as a ring along the north edge to both switches; every other net reaches the header from the south;
  R4 (1 k series, 1206) carries SW_ANT over the +5 V trace; the radio switch's two lines loop round J2."""
import json, os, subprocess, xml.etree.ElementTree as ET
import pcbnew
from pcbnew import FromMM as MM, VECTOR2I as V

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "PMA2_63LN_LNA_SW"
KLIB = r"C:\Program Files\KiCad\10.0\share\kicad\footprints"
CLI = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
PA_PRO = os.path.join(HERE, "..", "..", "2.4G_PA", "SKY65900_PA", "SKY65900_PA.kicad_pro")
SIM = os.path.join(HERE, "..", "ads_sim")
BV = json.load(open(os.path.join(SIM, "board_values.json"))); BS = json.load(open(os.path.join(SIM, "board_values_sw.json")))
G = {k: v * 1e3 for k, v in BV["geom"].items()}; GN = {k: (v * 1e3 if isinstance(v, float) else v) for k, v in BV["gnd"].items()}
GS = {k: v * 1e3 for k, v in BS["gs"].items()}
OX, OY = 100.0, 100.0
W50, WN, WS, VIA_D, VIA_DRILL = BV["ro"]["w"] * 1e3, G["wn"], GS["wn"], 1.0, 0.6      # 1.08 line, 0.25 LNA neck, 0.30 switch neck
PVIA_D, PVIA_DRILL = 0.6, 0.4                                                          # wire vias under the U1 paddle
P = lambda x, y: V(MM(OX + x), MM(OY + y))

# ---- same design rules as the PA board ----
pro_path = os.path.join(HERE, NAME + ".kicad_pro"); pro = json.load(open(pro_path)); pa = json.load(open(PA_PRO))
pro.setdefault("board", {})["design_settings"] = pa["board"]["design_settings"]; pro["net_settings"] = pa["net_settings"]
json.dump(pro, open(pro_path, "w"), indent=2)

xmlp = os.path.join(HERE, "_net.xml")
subprocess.run([CLI, "sch", "export", "netlist", "--format", "kicadxml", "-o", xmlp, os.path.join(HERE, NAME + ".kicad_sch")], check=True, capture_output=True)
root = ET.parse(xmlp).getroot(); os.remove(xmlp)
comps = {c.get("ref"): c for c in root.iter("comp")}
padnet = {}
for n in root.iter("net"):
    for nd in n.iter("node"): padnet[(nd.get("ref"), nd.get("pin"))] = n.get("name")

board = pcbnew.BOARD()
nets = {}
def net(name):
    if name not in nets:
        ni = pcbnew.NETINFO_ITEM(board, name); board.Add(ni); nets[name] = ni
    return nets[name]

def load(ref, lib, name):
    path = os.path.join(HERE, "lib", lib + ".pretty") if lib == "PMA2_63LN" else os.path.join(KLIB, lib + ".pretty")
    fp = pcbnew.FootprintLoad(path, name); assert fp, (lib, name)
    fp.SetFPID(pcbnew.LIB_ID(lib, name)); board.Add(fp); fp.SetReference(ref)
    c = comps[ref]; fp.SetValue(c.findtext("value"))
    ts = c.find("tstamps").text.strip() if c.find("tstamps") is not None else None
    if ts: fp.SetPath(pcbnew.KIID_PATH("/" + ts))
    for pad in fp.Pads():
        nn = padnet.get((ref, pad.GetNumber()))
        if nn: pad.SetNet(net(nn))
    fp.Value().SetVisible(False); fp.Reference().SetLayer(pcbnew.F_Fab)      # no silkscreen on a milled board
    for fid, tag in ((pcbnew.FIELD_T_DESCRIPTION, "description"), (pcbnew.FIELD_T_DATASHEET, "datasheet")):
        if c.findtext(tag) and c.findtext(tag) != "~": fp.GetField(fid).SetText(c.findtext(tag))
    for f in c.iter("field"):
        if f.get("name") in ("Manufacturer", "MPN"):
            pf = pcbnew.PCB_FIELD(fp, pcbnew.FIELD_T_USER, f.get("name")); pf.SetText(f.text or ""); pf.SetVisible(False); pf.SetLayer(pcbnew.F_Fab); fp.Add(pf)
    return fp

def padpos(fp, num):
    for pad in fp.Pads():
        if pad.GetNumber() == num:
            p = pad.GetPosition(); return (pcbnew.ToMM(p.x) - OX, pcbnew.ToMM(p.y) - OY)
def pads(fp, num):
    return [(pcbnew.ToMM(p.GetPosition().x) - OX, pcbnew.ToMM(p.GetPosition().y) - OY) for p in fp.Pads() if p.GetNumber() == num]

DIR = dict(E=(1, 0), W=(-1, 0), S=(0, 1), N=(0, -1))
def place2(ref, lib, name, p1, d, a="1", b="2"):
    """part placed by two pads: pad a at p1, pad b in compass direction d from it."""
    fp = load(ref, lib, name)
    for ang in (0, 90, 180, 270):
        fp.SetPosition(P(0, 0)); fp.SetOrientationDegrees(ang)
        (x1, y1), (x2, y2) = padpos(fp, a), padpos(fp, b)
        dx, dy = x2 - x1, y2 - y1; n = (dx * dx + dy * dy) ** 0.5
        if abs(dx / n - DIR[d][0]) < 0.01 and abs(dy / n - DIR[d][1]) < 0.01:
            fp.SetPosition(P(p1[0] - x1, p1[1] - y1)); break
    else: raise RuntimeError(ref)
    return fp

def track(netname, pts, w, layer=pcbnew.F_Cu):
    for a, b in zip(pts, pts[1:]):
        t = pcbnew.PCB_TRACK(board); t.SetStart(P(*a)); t.SetEnd(P(*b)); t.SetWidth(MM(w)); t.SetLayer(layer); t.SetNet(net(netname)); board.Add(t)

E = 0.30   # a 1.08 mm track's round end reaches 0.54 mm past its end point: stop 0.3 mm short of a pad centre
vias = []
def via(x, y, why, d=VIA_D, drill=VIA_DRILL):
    v = pcbnew.PCB_VIA(board); v.SetPosition(P(x, y)); v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    v.SetWidth(pcbnew.F_Cu, MM(d)); v.SetDrill(MM(drill)); v.SetNet(net("GND")); board.Add(v); vias.append((x, y, why, drill))
def gnd(pad_xy, *via_xy, why="", w=0.4):
    for vx, vy in via_xy:
        via(vx, vy, why); track("GND", [pad_xy, (vx, vy)], w)

C, L, R = ("Capacitor_SMD", "C_0402_1005Metric"), ("Inductor_SMD", "L_0402_1005Metric"), ("Resistor_SMD", "R_1206_3216Metric")
UFL = ("Connector_Coaxial", "U.FL_Hirose_U.FL-R-SMT-1_Vertical")
SWFP = ("PMA2_63LN", "QFN-16_4x4mm_P0.65mm_EP2.4mm_RFSW6024")
net("GND")

def ufl(ref, pad_xy, d, why):
    """U.FL with its signal pad at pad_xy, the connector body lying in direction d from the pad; 4 ground wire vias (PA board pattern)."""
    fp = load(ref, *UFL); dx, dy = DIR[d]
    for ang in (0, 90, 180, 270):
        fp.SetPosition(P(0, 0)); fp.SetOrientationDegrees(ang); px, py = padpos(fp, "1")
        if abs(px + 1.525 * dx) < 0.01 and abs(py + 1.525 * dy) < 0.01: break
    else: raise RuntimeError(ref)
    cx, cy = pad_xy[0] + 1.525 * dx, pad_xy[1] + 1.525 * dy; fp.SetPosition(P(cx, cy)); qx, qy = -dy, dx      # q = across the line
    for s in (-1, 1):
        g = (cx + s * 1.475 * qx, cy + s * 1.475 * qy)
        gnd(g, (g[0] + 1.775 * dx, g[1] + 1.775 * dy), (cx + s * 2.58 * qx - 1.625 * dx, cy + s * 2.58 * qy - 1.625 * dy), why=why)
    return cx, cy

def switch(ref, cx, cy, ang, why):
    """RFSW6024: unused pads and VEN bridged to the paddle, 4 wire vias under the paddle."""
    fp = load(ref, *SWFP); fp.SetOrientationDegrees(ang); fp.SetPosition(P(cx, cy))
    for num in ("4", "5", "6", "7", "8", "10", "11", "13", "14", "15", "16"):
        x, y = padpos(fp, num)
        track("GND", [(x, y), (cx + (1.0 if x > cx else -1.0), y) if abs(x - cx) > abs(y - cy) else (x, cy + (1.0 if y > cy else -1.0))], 0.30)
    for sx in (-0.6, 0.6):
        for sy in (-0.6, 0.6): via(cx + sx, cy + sy, why + " paddle - UNDER the package - solder the wire flush before fitting it")
    return fp

# ================= U1 (LNA) and its ground: unchanged from the previous revision =================
u1 = load("U1", "PMA2_63LN", "MCLP-8_2x2mm_MC1631-1"); u1.SetPosition(P(0, 0))
YR = padpos(u1, "3")[1]; XPAD = 1.35
for num in ("2", "4", "5", "7", "8"):
    x, y = padpos(u1, num); track("GND", [(x, y), (0.2 if x > 0 else -0.2, y)], 0.25)
YS = 0.625 + GN["ls"] + GN["lf"]
track("GND", [(0, -YS + 0.3), (0, YS - 0.3)], GN["ws"])
for sy, tag in ((-1, "north"), (1, "south")):
    track("GND", [(-0.55, sy * YS), (0.55, sy * YS)], 1.0); track("GND", [(0, sy * (YS - 0.3)), (0, sy * YS)], GN["ws"])
    for sx in (-0.55, 0.55): via(sx, sy * YS, "U1 ground strap %s" % tag)
for sy in (-0.35, 0.35): via(0, sy, "U1 paddle - UNDER the package - solder the wire flush before fitting U1", PVIA_D, PVIA_DRILL)

# ================= receive input: J1 - U2 (RFC > RF1) - C1 - U1 =================
XN = XPAD + G["ln"]
track("/LNA_IN", [padpos(u1, "3"), (-XN, YR)], WN)
XC1 = -(XN + G["lb"]); track("/LNA_IN", [(-XN, YR), (XC1 + E, YR)], W50)
c1 = place2("C1", *C, (XC1, YR), "W", a="2", b="1"); XC1A = padpos(c1, "1")[0]
XA1 = XC1A - GS["lu"]; track("/SW_LNA", [(XC1A - E, YR), (XA1, YR)], W50)
X2, Y2 = XA1 - GS["nt"] - 0.325 - 1.79, YR - 0.975                       # U2 placed so RF1 (pad 9) is on the LNA axis
u2 = switch("U2", X2, Y2, 0, "U2"); assert abs(padpos(u2, "9")[1] - YR) < 1e-6
track("/SW_LNA", [(XA1, YR), padpos(u2, "9")], WS)
xr, yr = padpos(u2, "3"); XB = xr - 0.325 - GS["nc"]; XJ1 = XB - GS["lj"]
track("/ANT", [(xr, yr), (XB, yr)], WS); track("/ANT", [(XB, yr), (XJ1 + E, yr)], W50)
CJ1 = ufl("J1", (XJ1, yr), "W", "J1 U.FL ground")
# ---- transmit: J4 (from the PA output) - U2 RF2 ----
x12, y12 = padpos(u2, "12"); XT4, YT4 = x12 + 0.435 + 0.65, y12 - 0.65
track("/FROM_PA", [(x12, y12), (x12 + 0.435, y12), (XT4, YT4)], WS)
track("/FROM_PA", [(XT4, YT4), (XT4, YT4 - GS["lt"] + E)], W50)
CJ4 = ufl("J4", (XT4, YT4 - GS["lt"]), "N", "J4 U.FL ground")
# ---- U2 supply and control. SW_ANT_U2 leaves on the outside, R4 hops it over +5 V ----
XV, XO, XI, YR4 = -10.8, -12.0, None, -6.6
x1, y1 = padpos(u2, "1"); x2, y2 = padpos(u2, "2")
track("/SW_ANT_U2", [(x2, y2), (-10.9, y2), (XO, y2 - (XO + 10.9) * -1), (XO, YR4)], 0.25)
r4 = place2("R4", *R, (XO - 0.2625, YR4), "E", a="2", b="1"); XI = padpos(r4, "1")[0]      # pad 2 = switch side (west), pad 1 = header side (east)
place2("C6", *C, (XO, -4.0), "W")
place2("C8", *C, (XV, -4.0), "E")
r2 = place2("R2", *R, (XI, YR4 - 2.5), "W")                                    # SW_ANT pull-down, also spans the +5 V trace
# ================= receive output: U1 - L1 tee - C2 - U3 (RF1 > RFC) - J2 =================
track("/LNA_OUT", [padpos(u1, "6"), (XN, YR)], WN)
XT = XN + G["lc1"]; XC2 = XT + G["lc2"]; track("/LNA_OUT", [(XN, YR), (XC2 - E, YR)], W50)
l1 = place2("L1", *L, (XT, YR - 0.30), "N", a="2", b="1"); YL1 = padpos(l1, "1")[1]
c2 = place2("C2", *C, (XC2, YR), "E"); XC2B = padpos(c2, "2")[0]
XB1 = XC2B + GS["lu"]; track("/LNA_SW", [(XC2B + E, YR), (XB1, YR)], W50)
X3, Y3 = XB1 + GS["nt"] + 0.325 + 1.79, YR + 0.975
u3 = switch("U3", X3, Y3, 180, "U3"); assert abs(padpos(u3, "9")[1] - YR) < 1e-6 and padpos(u3, "9")[0] < X3
track("/LNA_SW", [(XB1, YR), padpos(u3, "9")], WS)
xq, yq = padpos(u3, "3"); XD = xq + 0.325 + GS["nc"]; XJ2 = XD + GS["lj"]
track("/RADIO", [(xq, yq), (XD, yq)], WS); track("/RADIO", [(XD, yq), (XJ2 - E, yq)], W50)
CJ2 = ufl("J2", (XJ2, yq), "E", "J2 U.FL ground")
# ---- transmit: U3 RF2 - J5 (to the PA input) ----
x12, y12 = padpos(u3, "12"); XT5, YT5 = x12 - 0.435 - 0.65, y12 + 0.65
track("/TO_PA", [(x12, y12), (x12 - 0.435, y12), (XT5, YT5)], WS)
track("/TO_PA", [(XT5, YT5), (XT5, YT5 + GS["lt"] - E)], W50)
CJ5 = ufl("J5", (XT5, YT5 + GS["lt"]), "S", "J5 U.FL ground")
# ================= LNA bias: L1 - C3 (RF ground of the choke, two vias) - C4 - U4 output =================
c3 = place2("C3", *C, (XT, -2.2), "E"); c4 = place2("C4", *C, (XT, -3.5), "E")
gnd(padpos(c3, "2"), (XT + 1.9, -1.75), (XT + 1.9, -2.85), why="C3 (RF ground of the bias choke)")
track("GND", [padpos(c4, "2"), (XT + 1.9, -2.85)], 0.4)
# ================= header J3 (west to east): 1 SW_ANT 2 GND 3 VIADJ 4 GND 5 LNA_EN 6 VDD 7 SW_RADIO =================
YH, YRING = -12.5, -14.2
j3 = place2("J3", "Connector_PinHeader_2.54mm", "PinHeader_1x07_P2.54mm_Vertical", (-7.62, YH), "E")
HP = {n: padpos(j3, str(n)) for n in range(1, 8)}
# ---- U4 load switch: ON/GND/VIN face the header (ON under pin 5, VIN under pin 6), VOUT faces the LNA ----
YU = -9.5
u4 = place2("U4", "Package_TO_SOT_SMD", "SOT-23-6", (HP[5][0], YU), "E", a="3", b="1")
assert padpos(u4, "6")[1] > YU, "U4 output row must face south"
track("/LNA_EN", [HP[5], padpos(u4, "3")], 0.3)
r1 = place2("R1", *R, (0.6, YU + 0.1), "S"); track("/LNA_EN", [padpos(u4, "3"), (0.6, YU)], 0.3)       # pull-down, west of U4
xi, yi = padpos(u4, "1"); track("/VDD", [HP[6], (HP[6][0], yi - (HP[6][0] - xi)), (xi, yi)], 0.5)
c5 = place2("C5", *C, (xi + 1.46, yi), "E"); track("/VDD", [(xi, yi), padpos(c5, "1")], 0.4)
xg, yg = padpos(u4, "2"); YM = (yg + padpos(u4, "5")[1]) / 2               # ground leaves between the two pad rows, under the body
track("GND", [(xg, yg), (xg, YM), (5.4, YM), (6.1, YM + 0.7)], 0.3); via(6.1, YM + 0.7, "U4 ground")
xv, yv = padpos(u4, "6"); track("/VDD_LNA", [(XT, YL1), (XT, yv + 0.625 + (xv - XT)), (xv, yv + 0.625), (xv, yv)], 0.5)
# ---- +5 V ring: U2 - north edge - header pin 5 - north edge - round J2 - U3 ----
XVE, YVS = 20.1, 6.5
x1b, y1b = padpos(u3, "1")
track("/VDD", [(x1, y1), (-10.6, y1), (XV, y1 - 0.2), (XV, YRING), (XVE, YRING), (XVE, YVS), (x1b + 4.985, YVS), (x1b + 0.685, y1b), (x1b, y1b)], 0.3)
track("/VDD", [(HP[6][0], YRING), HP[6]], 0.5)
place2("C9", *C, (17.2, YVS), "S")
# ---- SW_ANT: R4 east pad - R2 - header pin 1 ----
track("/SW_ANT", [(XI, YR4), (XI, HP[1][1] + (HP[1][0] - XI)), HP[1]], 0.25)
# ---- SW_RADIO: U3 - round J2 inside the +5 V loop - header pin 7 ----
XSE, YSS = 19.4, 4.65
x2b, y2b = padpos(u3, "2")
track("/SW_RADIO", [(x2b, y2b), (x2b + 0.885, y2b), (x2b + 0.885 + (YSS - y2b), YSS), (XSE, YSS), (XSE, YH), HP[7]], 0.25)
place2("C7", *C, (XSE, -2.5), "W")
place2("R3", *R, (12.5, YH), "S")
# ---- VIADJ: U1 pad 1 straight to header pin 3 (ground pins either side) ----
xa, ya = padpos(u1, "1")
track("/VIADJ", [(xa, ya), (-1.7, ya), (-1.7, HP[3][1] + (-1.7 - HP[3][0])), HP[3]], 0.25)

# ================= outline, zones, pour keep-outs =================
X0, X1, Y0, Y1 = round(CJ1[0] - 3.2, 1), round(XVE + 1.0, 1), round(YRING - 1.1, 1), round(CJ5[1] + 3.0, 1)
s = pcbnew.PCB_SHAPE(board); s.SetShape(pcbnew.SHAPE_T_RECT); s.SetStart(P(X0, Y0)); s.SetEnd(P(X1, Y1)); s.SetLayer(pcbnew.Edge_Cuts); s.SetWidth(MM(0.1)); board.Add(s)
def zone(layer, pts, netname=None, keepout=False, name=""):
    z = pcbnew.ZONE(board); z.SetLayer(layer); o = z.Outline(); o.NewOutline()
    for x, y in pts: o.Append(MM(OX + x), MM(OY + y))
    if keepout:
        z.SetIsRuleArea(True); z.SetDoNotAllowZoneFills(True)
        for f in (z.SetDoNotAllowTracks, z.SetDoNotAllowVias, z.SetDoNotAllowPads, z.SetDoNotAllowFootprints): f(False)
    else:
        z.SetNet(net(netname)); z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL); z.SetLocalClearance(MM(0.3)); z.SetMinThickness(MM(0.25))
    z.SetZoneName(name); board.Add(z); return z
box = lambda a, b, c, d: [(min(a, b), min(c, d)), (max(a, b), min(c, d)), (max(a, b), max(c, d)), (min(a, b), max(c, d))]
zone(pcbnew.F_Cu, box(X0, X1, Y0, Y1), "GND", name="GND_top"); zone(pcbnew.B_Cu, box(X0, X1, Y0, Y1), "GND", name="GND_bottom")
H = W50 / 2 + 0.8   # pour pulled back 0.8 mm from the 50-ohm lines so they stay microstrip rather than coplanar (as the PA board)
zone(pcbnew.F_Cu, box(XJ1 - 0.2, xr - 0.425, yr - H, yr + H), keepout=True, name="antenna line corridor")
zone(pcbnew.F_Cu, box(padpos(u2, "9")[0] + 0.425, -XPAD - 0.1, YR - H, YR + H), keepout=True, name="U2 to LNA corridor")
zone(pcbnew.F_Cu, box(XPAD + 0.1, padpos(u3, "9")[0] - 0.425, YR - H, YR + H), keepout=True, name="LNA to U3 corridor")
zone(pcbnew.F_Cu, box(xq + 0.425, XJ2 + 0.2, yq - H, yq + H), keepout=True, name="radio line corridor")
zone(pcbnew.F_Cu, box(XT4 - H, XT4 + H, YT4 - GS["lt"] + 0.2, YR - H), keepout=True, name="from-PA line corridor")
zone(pcbnew.F_Cu, box(XT5 - H, XT5 + H, YR + H, YT5 + GS["lt"] - 0.2), keepout=True, name="to-PA line corridor")
zone(pcbnew.F_Cu, box(XT - 1.0, XT + 1.0, -1.75, YR - H), keepout=True, name="bias choke corridor")
pcbnew.ZONE_FILLER(board).Fill(board.Zones())
out = os.path.join(HERE, NAME + ".kicad_pcb"); pcbnew.SaveBoard(out, board)
print("saved", out, "| footprints", len(board.GetFootprints()), "| wire vias", len(vias), "| board %.1f x %.1f mm" % (X1 - X0, Y1 - Y0))
print("geometry check vs ADS model (mm): J1-neck %.2f, RFC neck %.2f, RF1 neck %.2f, U2-C1 %.2f, C1-neck %.2f, LNA neck %.2f | LNA neck-tee %.2f, tee-C2 %.2f, C2-U3 %.2f, J2-neck %.2f, TX lines %.2f" %
      (XB - XJ1, xr - 0.325 - XB, XA1 - (padpos(u2, "9")[0] + 0.325), XC1A - XA1, -XN - XC1, XN - XPAD, XT - XN, XC2 - XT, XB1 - XC2B, XJ2 - XD, GS["lt"]))
open(os.path.join(HERE, "wire_vias.csv"), "w").write("x_mm_from_left,y_mm_from_top,purpose,drill_mm,wire_mm\n" +
    "".join("%.2f,%.2f,%s,%.1f,%.1f\n" % (x - X0, y - Y0, w, d, d - 0.1) for x, y, w, d in vias))

# ================= DRC =================
rep = os.path.join(HERE, "drc.json")
subprocess.run([CLI, "pcb", "drc", "--format", "json", "--severity-all", "--schematic-parity", "-o", rep, out], capture_output=True)
d = json.load(open(rep)); viol = d.get("violations", []); unc = d.get("unconnected_items", []); par = d.get("schematic_parity", [])
kinds = {}
for v in viol: kinds[(v["severity"], v["type"])] = kinds.get((v["severity"], v["type"]), 0) + 1
clear = [v for v in viol if v["type"] in ("clearance", "shorting_items", "hole_clearance", "copper_edge_clearance", "tracks_crossing")]
print("DRC: %d unconnected, %d clearance/short errors, %d schematic-parity issues, all violations by type: %s" % (len(unc), len(clear), len(par), kinds or "none"))
# ================= fabrication outputs =================
fab = os.path.join(HERE, "fab"); os.makedirs(fab, exist_ok=True)
for fn in os.listdir(fab): os.remove(os.path.join(fab, fn))
for cmd in ([CLI, "pcb", "export", "gerbers", "-o", fab + os.sep, "-l", "F.Cu,B.Cu,Edge.Cuts", "--no-protel-ext", out],
            [CLI, "pcb", "export", "drill", "-o", fab + os.sep, "--format", "excellon", "--excellon-separate-th", "--excellon-units", "mm", out],
            [CLI, "pcb", "export", "pdf", "-o", os.path.join(fab, "top_copper.pdf"), "-l", "F.Cu,Edge.Cuts", "--black-and-white", "--mode-single", out]):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode: print("EXPORT FAILED:", " ".join(cmd[1:4]), (r.stderr or r.stdout).strip()[:300])
print("fab:", sorted(os.listdir(fab)))
