"""Generate SKY65900_PA.kicad_pcb from the schematic netlist (run with the python.exe that ships with KiCad).
All coordinates are mm, relative to U1 centre, y down. RO4350B 0.508 mm, 2 layers, wire vias.
50-ohm width from the ADS MLIN model (the model LineCalc runs on): 1.078 mm -> 1.08 mm.
Output-match spacings equal the ADS-simulated geometry in ../ads_sim (d1..d5, feed 0.5 x 2.4 mm)."""
import subprocess, os, xml.etree.ElementTree as ET
import pcbnew
from pcbnew import FromMM as MM, VECTOR2I as V

HERE = os.path.dirname(os.path.abspath(__file__))
KLIB = r"C:\Program Files\KiCad\10.0\share\kicad\footprints"
OX, OY = 100.0, 100.0
W50, WFEED, VIA_D, VIA_DRILL = 1.08, 0.50, 1.0, 0.6
P = lambda x, y: V(MM(OX + x), MM(OY + y))

xmlp = os.path.join(HERE, "_net.xml")
subprocess.run([r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe", "sch", "export", "netlist", "--format", "kicadxml", "-o", xmlp,
                os.path.join(HERE, "SKY65900_PA.kicad_sch")], check=True, capture_output=True)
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
    path = os.path.join(HERE, "lib", lib + ".pretty") if lib == "SKY65900" else os.path.join(KLIB, lib + ".pretty")
    fp = pcbnew.FootprintLoad(path, name); assert fp, (lib, name)
    fp.SetFPID(pcbnew.LIB_ID(lib, name)); board.Add(fp); fp.SetReference(ref)
    c = comps[ref]; fp.SetValue(c.findtext("value"))
    ts = c.find("tstamps").text.strip() if c.find("tstamps") is not None else None
    if ts: fp.SetPath(pcbnew.KIID_PATH("/" + ts))
    for pad in fp.Pads():
        nn = padnet.get((ref, pad.GetNumber()))
        if nn: pad.SetNet(net(nn))
    fp.Value().SetVisible(False)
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

vias = []
def via(x, y, why):
    v = pcbnew.PCB_VIA(board); v.SetPosition(P(x, y)); v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    v.SetWidth(pcbnew.F_Cu, MM(VIA_D)); v.SetDrill(MM(VIA_DRILL)); v.SetNet(net("GND")); board.Add(v); vias.append((x, y, why))

def gnd(pad_xy, *via_xy, why="", w=0.4):
    for vx, vy in via_xy:
        via(vx, vy, why); track("GND", [pad_xy, (vx, vy)], w)

C, R, L = ("Capacitor_SMD", "C_0402_1005Metric"), ("Resistor_SMD", "R_0402_1005Metric"), ("Inductor_SMD", "L_0402_1005Metric")
UFL = ("Connector_Coaxial", "U.FL_Hirose_U.FL-R-SMT-1_Vertical")
net("GND")
# ---------------- U1 ----------------
u1 = load("U1", "SKY65900", "SKY6590011_SLUG"); u1.SetPosition(P(0, 0))
for x, y, ex, ey in [(-1.875, -0.325, -1.0, -0.325), (-1.875, 0.975, -1.0, 0.975), (1.875, 0.975, 1.0, 0.975), (1.875, -0.975, 1.0, -0.975), (0.975, 1.875, 0.975, 1.0)]:
    track("GND", [(x, y), (ex, ey)], 0.3)
for x in (-0.975, -0.325, 0.325, 0.975): track("GND", [(x, -1.0), (x, -2.75)], 0.3)
track("GND", [(-0.975, -2.75), (0.975, -2.75)], 0.4); gnd((0, -2.75), (0, -3.7), why="U1 top ground pins 13-16")
# ---------------- RF input ----------------
YI = 0.325
track("/RF_IN", [(-1.875, YI), (-3.1, YI)], 0.35); track("/RF_IN", [(-3.1, YI), (-4.4, YI)], W50)
place2("C12", *R, (-5.52, YI), "E")
track("Net-(J2-In)", [(-5.7, YI), (-8.9, YI)], W50)
j2 = load("J2", *UFL); j2.SetOrientationDegrees(180); j2.SetPosition(P(-10.525, YI))
for sy in (-1.475, 1.475): gnd((-10.525, YI + sy), (-12.3, YI + sy), (-8.9, YI + sy * 1.75), why="J2 U.FL ground")
via(-6.3, YI - 2.2, "input line stitching"); via(-6.3, YI + 2.2, "input line stitching")
# ---------------- RF output + match (spacings = ADS model) ----------------
track("/PA_OUT", [(2.2, 0), (5.95, 0)], W50)
place2("C8", *C, (3.05, 0.30), "S"); place2("C9", *C, (4.25, -0.30), "N")
gnd((3.05, 1.26), (2.45, 2.15), (3.65, 2.15), why="C8"); track("GND", [(2.0, 0.975), (3.05, 1.26)], 0.35)
gnd((4.25, -1.26), (3.65, -2.15), (4.85, -2.15), why="C9"); track("GND", [(2.0, -0.975), (3.3, -1.26), (4.25, -1.26)], 0.35)
place2("NT1", "NetTie", "NetTie-2_SMD_Pad0.5mm", (5.25, 0.25), "S", a="2", b="1")       # pad 2 on the RF line, pad 1 = VCC3 feed
track("/VCC3", [(5.25, 1.25), (5.25, 3.1)], WFEED)                                       # feed stub 0.5 mm wide
place2("C3", *C, (5.25, 3.1), "E"); gnd((6.21, 3.1), (7.15, 2.65), (7.15, 3.75), why="C3 (RF ground of feed stub)")
track("/VCC3", [(5.25, 3.1), (5.25, 11.4), (3.81, 12.84), (3.81, 14.0)], 0.6)
place2("C2", *C, (5.25, 4.4), "E"); place2("C1", "Capacitor_SMD", "C_0603_1608Metric", (5.25, 5.9), "E")
gnd((6.8, 5.9), (7.9, 5.9), why="C1 bulk"); track("GND", [(6.21, 4.4), (7.15, 3.75)], 0.4)
place2("C13", *C, (6.13, 0), "E"); track("Net-(C13-Pad2)", [(7.25, 0), (8.4, 0)], W50)
place2("C7", *C, (7.85, -0.30), "N"); gnd((7.85, -1.26), (7.25, -2.15), (8.45, -2.15), why="C7")
place2("L1", *L, (8.6, 0), "E"); track("/RF_OUT", [(9.75, 0), (13.4, 0)], W50)
place2("C6", *C, (10.85, 0.30), "S"); gnd((10.85, 1.26), (10.25, 2.15), (11.45, 2.15), why="C6")
j1 = load("J1", *UFL); j1.SetPosition(P(15.025, 0))
for sy in (-1.475, 1.475): gnd((15.025, sy), (16.8, sy), (13.4, sy * 1.75), why="J1 U.FL ground")
# ---------------- VCC1 (pin 5) ----------------
track("Net-(U1-VCC1)", [(-0.975, 1.875), (-0.975, 2.9), (-3.21, 2.9), (-3.81, 3.5), (-3.81, 6.4)], 0.3)
place2("C14", *C, (-3.81, 4.2), "W"); place2("C10", *C, (-3.81, 5.3), "W"); place2("R6", *R, (-3.81, 6.4), "S", a="2", b="1")
gnd((-4.77, 4.2), (-5.75, 4.75), why="C14/C10 (DNI positions)"); track("GND", [(-4.77, 5.3), (-5.75, 4.75)], 0.4)
track("/VCC1", [(-3.81, 7.42), (-3.81, 16.2), (-1.78, 16.2)], 0.5)
# ---------------- VDET (pin 6) ----------------
track("/VDET", [(-0.325, 1.875), (-0.325, 3.7), (-1.27, 4.65), (-1.27, 14.0)], 0.3)
place2("C16", *C, (-1.27, 5.0), "W"); place2("C5", *C, (-1.27, 6.2), "W"); place2("R1", *R, (-1.27, 7.4), "W")
track("GND", [(-2.23, 5.0), (-2.23, 6.2), (-2.29, 7.4), (-2.54, 8.7)], 0.4); via(-2.54, 8.7, "VDET filter ground")
# ---------------- VCC2 (pin 7) ----------------
track("Net-(U1-VCC2)", [(0.325, 1.875), (0.325, 3.4), (1.27, 4.35), (1.27, 5.6)], 0.3)
place2("C15", *C, (1.27, 4.6), "E"); place2("R8", *R, (1.27, 5.6), "S")
track("Net-(C11-Pad1)", [(1.27, 6.62), (1.27, 8.6)], 0.4)
place2("C11", *C, (1.27, 7.6), "E"); place2("R7", *R, (1.27, 8.6), "S")
gnd((2.23, 4.6), (3.2, 5.2), why="C15 (DNI position)"); gnd((2.23, 7.6), (3.2, 8.2), why="C11")
track("/VCC2", [(1.27, 9.62), (1.27, 16.2)], 0.5)
via(0.0, 9.5, "ground strip between VDET and VCC2 traces")
# ---------------- header, rail links ----------------
place2("J3", "Connector_PinHeader_2.54mm", "PinHeader_1x06_P2.54mm_Vertical", (-6.35, 14.0), "E")
place2("R3", *R, (-1.78, 16.2), "E"); place2("R2", *R, (2.03, 16.2), "E")
track("/VCC2", [(-0.76, 16.2), (2.03, 16.2)], 0.5); track("/VCC3", [(3.05, 16.2), (3.81, 16.2), (3.81, 14.0)], 0.5)
# ---------------- PA_EN ----------------
track("/PA_EN", [(-1.875, -0.975), (-2.8, -0.975), (-3.6, -1.775), (-3.6, -7.5)], 0.3)
place2("R9", *R, (-3.6, -3.2), "W"); place2("C4", *C, (-3.6, -4.4), "W")
gnd((-4.62, -3.2), (-5.6, -3.8), why="R9/C4"); track("GND", [(-4.56, -4.4), (-5.6, -3.8)], 0.4)
place2("J4", "Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical", (-3.6, -7.5), "E")
# ---------------- outline, zones, pour keep-outs ----------------
X0, X1, Y0, Y1 = -13.6, 18.0, -9.6, 17.8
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
G = 0.8   # pour pulled back 0.8 mm from the 50-ohm lines so they stay microstrip rather than coplanar
zone(pcbnew.F_Cu, box(2.3, 13.0, -W50 / 2 - G, W50 / 2 + G), keepout=True, name="RF out corridor")
zone(pcbnew.F_Cu, box(-9.1, -2.3, YI - W50 / 2 - G, YI + W50 / 2 + G), keepout=True, name="RF in corridor")
zone(pcbnew.F_Cu, box(5.25 - 1.0, 5.25 + 1.0, 0, 2.75), keepout=True, name="feed stub corridor")
pcbnew.ZONE_FILLER(board).Fill(board.Zones())
out = os.path.join(HERE, "SKY65900_PA.kicad_pcb"); pcbnew.SaveBoard(out, board)
print("saved", out, "| footprints", len(board.GetFootprints()), "| wire vias", len(vias), "| board %.1f x %.1f mm" % (X1 - X0, Y1 - Y0))
open(os.path.join(HERE, "wire_vias.csv"), "w").write("x_mm_from_left,y_mm_from_top,purpose\n" + "".join("%.2f,%.2f,%s\n" % (x - X0, y - Y0, w) for x, y, w in vias))
