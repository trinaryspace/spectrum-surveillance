"""Check the schematic netlist against the vendor circuit (PMA2-63LN+ datasheet Fig. 2 = TB-PMA2-63LNE+ drawing).
Expected connectivity is typed in from the figure; the schematic netlist comes from kicad-cli. Any difference fails."""
import os, subprocess, sys, xml.etree.ElementTree as ET
HERE = os.path.dirname(os.path.abspath(__file__))
xmlp = os.path.join(HERE, "_net.xml")
subprocess.run([r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe", "sch", "export", "netlist", "--format", "kicadxml", "-o", xmlp,
                os.path.join(HERE, "PMA2_63LN_LNA.kicad_sch")], check=True, capture_output=True)
root = ET.parse(xmlp).getroot(); os.remove(xmlp)
got = {frozenset((nd.get("ref"), nd.get("pin")) for nd in n.iter("node")) for n in root.iter("net")}
vals = {c.get("ref"): c.findtext("value") for c in root.iter("comp")}

# Fig. 2: RF-IN - C1 - pad 3 ; pad 6 - C2 - RF-OUT ; pad 6 - L1 - VDD ; C3, C4 from VDD to ground ;
# VIadj - pad 1 ; pads 2,4,5,7,8 and paddle (9) to ground.  J1/J2/J3 are our connectors.
A, B = "1", "2"   # two-terminal parts are symmetric; pin choice below matches the drawn schematic
EXPECT = {
    "RF-IN connector to C1":      {("J1", "1"), ("C1", A)},
    "C1 to DUT pad 3 (RF-IN)":    {("C1", B), ("U1", "3")},
    "DUT pad 6 to C2 and L1":     {("U1", "6"), ("C2", A), ("L1", B)},
    "C2 to RF-OUT connector":     {("C2", B), ("J2", "1")},
    "VDD: L1, C3, C4, header":    {("L1", A), ("C3", A), ("C4", A), ("J3", "1")},
    "VIadj to DUT pad 1":         {("U1", "1"), ("J3", "3")},
    "Ground":                     {("U1", "2"), ("U1", "4"), ("U1", "5"), ("U1", "7"), ("U1", "8"), ("U1", "9"),
                                   ("C3", B), ("C4", B), ("J1", "2"), ("J2", "2"), ("J3", "2")},
}
VALUES = {"C1": "150pF", "C2": "150pF", "C3": "100pF", "C4": "1uF", "L1": "56nH", "U1": "PMA2-63LN+"}
ok = True
for name, pins in EXPECT.items():
    hit = frozenset(pins) in got
    ok &= hit; print("%-28s %s" % (name, "OK" if hit else "MISMATCH"))
extra = got - {frozenset(p) for p in EXPECT.values()}
if extra: ok = False; print("unexpected nets:", [sorted(e) for e in extra])
for r, v in VALUES.items():
    hit = vals.get(r) == v; ok &= hit; print("%-4s value %-12s %s" % (r, vals.get(r), "OK" if hit else "MISMATCH (want %s)" % v))
unexpected = set(vals) - set(VALUES) - {"J1", "J2", "J3"}
if unexpected: ok = False; print("parts not on the vendor circuit:", unexpected)
print("PASS: %d nets, %d parts match Fig. 2" % (len(got), len(vals)) if ok else "FAIL"); sys.exit(0 if ok else 1)
