"""Generate PMA2_63LN_LNA.kicad_pcb from the schematic netlist (run with the python.exe that ships with KiCad),
then run DRC and export fabrication files. Same approach as ../../2.4G_PA/SKY65900_PA/build_pcb.py.
All coordinates are mm, relative to U1 centre, y down. RO4350B 0.508 mm, 2 layers, soldered-wire vias.
50-ohm width from the ADS MLIN model (the model LineCalc runs on): 1.08 mm (../ads_sim/line50.py).
Line lengths and the device-ground geometry are read from ../ads_sim/board_values.json, i.e. they ARE the simulated geometry."""
import json, os, subprocess, xml.etree.ElementTree as ET
import pcbnew
from pcbnew import FromMM as MM, VECTOR2I as V

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "PMA2_63LN_LNA"
KLIB = r"C:\Program Files\KiCad\10.0\share\kicad\footprints"
CLI = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
PA_PRO = os.path.join(HERE, "..", "..", "2.4G_PA", "SKY65900_PA", "SKY65900_PA.kicad_pro")
BV = json.load(open(os.path.join(HERE, "..", "ads_sim", "board_values.json")))
G = {k: v * 1e3 for k, v in BV["geom"].items()}; GN = {k: (v * 1e3 if isinstance(v, float) else v) for k, v in BV["gnd"].items()}
OX, OY = 100.0, 100.0
W50, WN, VIA_D, VIA_DRILL = BV["ro"]["w"] * 1e3, G["wn"], 1.0, 0.6          # 1.08 mm line, 0.25 mm neck, standard wire via
PVIA_D, PVIA_DRILL = 0.6, 0.4                                                # wire vias under the U1 paddle (0.3 mm wire)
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
    for f in c.iter("field"):                                    # carry Manufacturer / MPN onto the footprint (schematic parity)
        if f.get("name") in ("Manufacturer", "MPN"):
            pf = pcbnew.PCB_FIELD(fp, pcbnew.FIELD_T_USER, f.get("name")); pf.SetText(f.text or ""); pf.SetVisible(False); pf.SetLayer(pcbnew.F_Fab); fp.Add(pf)
    return fp

def padpos(fp, num):
    for pad in fp.Pads():
        if pad.GetNumber() == num:
            p = pad.GetPosition(); return (pcbnew.ToMM(p.x) - OX, pcbnew.ToMM(p.y) - OY)

DIR = dict(E=(1, 0), W=(-1, 0), S=(0, 1), N=(0, -1))
def place2(ref, lib, name, p1, d, a="1", b="2"):
    """two-terminal part: pad a at p1, pad b in compass direction d."""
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

E = 0.30   # a 1.08 mm track's round end reaches 0.54 mm past its end point: stop 0.3 mm short of a pad centre so it
           # lands inside the pad instead of bridging the 0.40 mm gap of an 0402 or entering the U.FL keep-out
vias = []
def via(x, y, why, d=VIA_D, drill=VIA_DRILL):
    v = pcbnew.PCB_VIA(board); v.SetPosition(P(x, y)); v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    v.SetWidth(pcbnew.F_Cu, MM(d)); v.SetDrill(MM(drill)); v.SetNet(net("GND")); board.Add(v); vias.append((x, y, why, drill))

def gnd(pad_xy, *via_xy, why="", w=0.4):
    for vx, vy in via_xy:
        via(vx, vy, why); track("GND", [pad_xy, (vx, vy)], w)

C, L = ("Capacitor_SMD", "C_0402_1005Metric"), ("Inductor_SMD", "L_0402_1005Metric")
UFL = ("Connector_Coaxial", "U.FL_Hirose_U.FL-R-SMT-1_Vertical")
net("GND")
# ---------------- U1: pins 1-4 on the left (top to bottom), 8-5 on the right; RF axis through pads 3 and 6 ----------------
u1 = load("U1", "PMA2_63LN", "MCLP-8_2x2mm_MC1631-1"); u1.SetPosition(P(0, 0))
YR = padpos(u1, "3")[1]; assert abs(YR - padpos(u1, "6")[1]) < 1e-6          # +0.25
XPAD = 1.35                                                                   # outer end of the device pads
# device ground: every ground pad is bridged to the paddle, the paddle has two wire vias under it,
# and a 0.6 mm strap runs north and south out of the package to two wire vias each (geometry = ads_sim GND)
for num in ("2", "4", "5", "7", "8"):
    x, y = padpos(u1, num); track("GND", [(x, y), (0.2 if x > 0 else -0.2, y)], 0.25)
YS = 0.625 + GN["ls"] + GN["lf"]                                              # 1.725: strap-via row
track("GND", [(0, -YS + 0.3), (0, YS - 0.3)], GN["ws"])
for sy, tag in ((-1, "north"), (1, "south")):
    track("GND", [(-0.55, sy * YS), (0.55, sy * YS)], 1.0)                    # flag joining the two strap vias (the pour widens it to 1.6+)
    track("GND", [(0, sy * (YS - 0.3)), (0, sy * YS)], GN["ws"])
    for sx in (-0.55, 0.55): via(sx, sy * YS, "U1 ground strap %s" % tag)
for sy in (-0.35, 0.35): via(0, sy, "U1 paddle - UNDER the package - solder the wire flush before fitting U1", PVIA_D, PVIA_DRILL)
# ---------------- RF input: J1 - 50 ohm - C1 - 50 ohm - neck - pad 3 ----------------
XN = XPAD + G["ln"]                                                           # 2.10: end of the 0.25 mm neck
track("/LNA_IN", [padpos(u1, "3"), (-XN, YR)], WN)
XC1 = -(XN + G["lb"])                                                         # C1 pad 2
track("/LNA_IN", [(-XN, YR), (XC1 + E, YR)], W50)
c1 = place2("C1", *C, (XC1, YR), "W", a="2", b="1"); XC1A = padpos(c1, "1")[0]
XJ1 = XC1A - G["la"]                                                          # J1 signal pad centre
track("/RF_IN", [(XC1A - E, YR), (XJ1 + E, YR)], W50)
j1 = load("J1", *UFL); j1.SetOrientationDegrees(180); j1.SetPosition(P(XJ1 - 1.525, YR)); CJ1 = XJ1 - 1.525
for sy in (-1.475, 1.475): gnd((CJ1, YR + sy), (CJ1 - 1.775, YR + sy), (CJ1 + 1.625, YR + sy * 1.75), why="J1 U.FL ground")
# ---------------- RF output: pad 6 - neck - 50 ohm - L1 tee - 50 ohm - C2 - 50 ohm - J2 ----------------
track("/LNA_OUT", [padpos(u1, "6"), (XN, YR)], WN)
XT = XN + G["lc1"]; XC2 = XT + G["lc2"]
track("/LNA_OUT", [(XN, YR), (XC2 - E, YR)], W50)
l1 = place2("L1", *L, (XT, YR - 0.30), "N", a="2", b="1"); YL1 = padpos(l1, "1")[1]     # pad 2 sits on the RF line, pad 1 = VDD
c2 = place2("C2", *C, (XC2, YR), "E"); XC2B = padpos(c2, "2")[0]
XJ2 = XC2B + G["ld"]
track("/RF_OUT", [(XC2B + E, YR), (XJ2 - E, YR)], W50)
j2 = load("J2", *UFL); j2.SetPosition(P(XJ2 + 1.525, YR)); CJ2 = XJ2 + 1.525
for sy in (-1.475, 1.475): gnd((CJ2, YR + sy), (CJ2 + 1.775, YR + sy), (CJ2 - 1.625, YR + sy * 1.75), why="J2 U.FL ground")
# ---------------- VDD feed: L1 - C3 (RF ground of the choke, two vias) - C4 - header ----------------
YH = -7.0
track("/VDD", [(XT, YL1), (XT, -5.3), (2.54, -5.3 - (XT - 2.54)), (2.54, YH)], 0.5)
c3 = place2("C3", *C, (XT, -2.2), "E"); c4 = place2("C4", *C, (XT, -3.5), "E")
gnd(padpos(c3, "2"), (XT + 1.9, -1.75), (XT + 1.9, -2.85), why="C3 (RF ground of the bias choke)")
track("GND", [padpos(c4, "2"), (XT + 1.9, -2.85)], 0.4)
# ---------------- VIADJ: pad 1 straight to the header, nothing else on it (as the eval board) ----------------
x1, y1 = padpos(u1, "1")
track("/VIADJ", [(x1, y1), (-1.7, y1), (-2.54, y1 - 0.84), (-2.54, YH)], 0.25)
# ---------------- header: 1 = VDD, 2 = GND, 3 = VIADJ (mount from the bottom, solder on top) ----------------
place2("J3", "Connector_PinHeader_2.54mm", "PinHeader_1x03_P2.54mm_Vertical", (2.54, YH), "W")
# ---------------- outline, zones, pour keep-outs ----------------
X0, X1, Y0, Y1 = round(CJ1 - 3.2, 1), round(CJ2 + 3.2, 1), -9.2, 4.6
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
box = lambda a, b, c, d: [(a, c), (b, c), (b, d), (a, d)]
zone(pcbnew.F_Cu, box(X0, X1, Y0, Y1), "GND", name="GND_top"); zone(pcbnew.B_Cu, box(X0, X1, Y0, Y1), "GND", name="GND_bottom")
GAP = 0.8   # pour pulled back 0.8 mm from the 50-ohm lines so they stay microstrip rather than coplanar (as the PA board)
zone(pcbnew.F_Cu, box(XJ1 - 0.2, -XPAD - 0.1, YR - W50 / 2 - GAP, YR + W50 / 2 + GAP), keepout=True, name="RF in corridor")
zone(pcbnew.F_Cu, box(XPAD + 0.1, XJ2 + 0.2, YR - W50 / 2 - GAP, YR + W50 / 2 + GAP), keepout=True, name="RF out corridor")
zone(pcbnew.F_Cu, box(XT - 1.0, XT + 1.0, -1.75, YR - W50 / 2 - GAP), keepout=True, name="bias choke corridor")
pcbnew.ZONE_FILLER(board).Fill(board.Zones())
out = os.path.join(HERE, NAME + ".kicad_pcb"); pcbnew.SaveBoard(out, board)
print("saved", out, "| footprints", len(board.GetFootprints()), "| wire vias", len(vias), "| board %.1f x %.1f mm" % (X1 - X0, Y1 - Y0))
print("geometry check vs ADS model (mm): J1-C1 %.2f, C1-neck %.2f, neck %.2f, neck-tee %.2f, tee-C2 %.2f, C2-J2 %.2f" %
      (XC1A - XJ1, -XN - XC1, XN - XPAD, XT - XN, XC2 - XT, XJ2 - XC2B))
open(os.path.join(HERE, "wire_vias.csv"), "w").write("x_mm_from_left,y_mm_from_top,purpose,drill_mm,wire_mm\n" +
    "".join("%.2f,%.2f,%s,%.1f,%.1f\n" % (x - X0, y - Y0, w, d, d - 0.1) for x, y, w, d in vias))

# ---------------- DRC ----------------
rep = os.path.join(HERE, "drc.json")
subprocess.run([CLI, "pcb", "drc", "--format", "json", "--severity-all", "--schematic-parity", "-o", rep, out], capture_output=True)
d = json.load(open(rep)); viol = d.get("violations", []); unc = d.get("unconnected_items", []); par = d.get("schematic_parity", [])
kinds = {}
for v in viol: kinds[(v["severity"], v["type"])] = kinds.get((v["severity"], v["type"]), 0) + 1
clear = [v for v in viol if v["type"] in ("clearance", "shorting_items", "hole_clearance", "copper_edge_clearance", "tracks_crossing")]
print("DRC: %d unconnected, %d clearance/short errors, %d schematic-parity issues, other: %s" % (len(unc), len(clear), len(par), kinds or "none"))
# ---------------- fabrication outputs ----------------
fab = os.path.join(HERE, "fab"); os.makedirs(fab, exist_ok=True)
for fn in os.listdir(fab): os.remove(os.path.join(fab, fn))
for cmd in ([CLI, "pcb", "export", "gerbers", "-o", fab + os.sep, "-l", "F.Cu,B.Cu,Edge.Cuts", "--no-protel-ext", out],
            [CLI, "pcb", "export", "drill", "-o", fab + os.sep, "--format", "excellon", "--excellon-separate-th", "--excellon-units", "mm", out],
            [CLI, "pcb", "export", "pdf", "-o", os.path.join(fab, "top_copper.pdf"), "-l", "F.Cu,Edge.Cuts", "--black-and-white", "--mode-single", out]):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode: print("EXPORT FAILED:", " ".join(cmd[1:4]), (r.stderr or r.stdout).strip()[:300])
print("fab:", sorted(os.listdir(fab)))
