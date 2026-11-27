"""Check the T/R-revision schematic netlist against the intended circuit.
LNA core = PMA2-63LN+ datasheet Fig. 2 (TB-PMA2-63LNE+); switches = RFSW6024 datasheet pad table and truth table
(RF1 = LNA side, RF2 = PA side, VEN and unused pads grounded); load switch = TPS22917 (CT and QOD open).
Expected connectivity is typed in here; the schematic netlist comes from kicad-cli. Any difference fails."""
import os, subprocess, sys, xml.etree.ElementTree as ET
HERE = os.path.dirname(os.path.abspath(__file__))
xmlp = os.path.join(HERE, "_net.xml")
subprocess.run([r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe", "sch", "export", "netlist", "--format", "kicadxml", "-o", xmlp,
                os.path.join(HERE, "PMA2_63LN_LNA_SW.kicad_sch")], check=True, capture_output=True)
root = ET.parse(xmlp).getroot(); os.remove(xmlp)
got = {frozenset((nd.get("ref"), nd.get("pin")) for nd in n.iter("node")) for n in root.iter("net")}
vals = {c.get("ref"): c.findtext("value") for c in root.iter("comp")}
P = lambda ref, *pins: {(ref, str(p)) for p in pins}
SW_GND = (4, 5, 6, 7, 8, 10, 11, 13, 14, 15, 16, 17)          # NC pads, VEN (tied low) and the paddle
EXPECT = {
    "J1 antenna to U2 common":            P("J1", 1) | P("U2", 3),
    "U2 RF1 to C1 (receive path)":        P("U2", 9) | P("C1", 1),
    "C1 to LNA pad 3":                    P("C1", 2) | P("U1", 3),
    "LNA pad 6 to C2 and L1":             P("U1", 6) | P("C2", 1) | P("L1", 2),
    "C2 to U3 RF1 (receive path)":        P("C2", 2) | P("U3", 9),
    "U3 common to J2 radio":              P("U3", 3) | P("J2", 1),
    "J4 (from PA output) to U2 RF2":      P("J4", 1) | P("U2", 12),
    "U3 RF2 to J5 (to PA input)":         P("U3", 12) | P("J5", 1),
    "switched LNA supply":                P("U4", 6) | P("L1", 1) | P("C3", 1) | P("C4", 1),
    "+5 V":                               P("J3", 6) | P("U4", 1) | P("C5", 1) | P("U2", 1) | P("U3", 1) | P("C8", 1) | P("C9", 1),
    "LNA_EN":                             P("J3", 5) | P("R1", 1) | P("U4", 3),
    "SW_ANT (header side of R4)":         P("J3", 1) | P("R2", 1) | P("R4", 1),
    "SW_ANT_U2 (switch side of R4)":      P("R4", 2) | P("U2", 2) | P("C6", 1),
    "SW_RADIO":                           P("J3", 7) | P("R3", 1) | P("U3", 2) | P("C7", 1),
    "VIADJ to LNA pad 1":                 P("J3", 3) | P("U1", 1),
    "Ground":                             P("U1", 2, 4, 5, 7, 8, 9) | P("U2", *SW_GND) | P("U3", *SW_GND) | P("U4", 2) | P("J3", 2, 4)
                                          | {(c, "2") for c in ("C3", "C4", "C5", "C6", "C7", "C8", "C9", "R1", "R2", "R3", "J1", "J2", "J4", "J5")},
}
OPEN = [P("U4", 4), P("U4", 5)]                                # CT and QOD deliberately unconnected
VALUES = {"C1": "150pF", "C2": "150pF", "C3": "100pF", "C4": "1uF", "C5": "1uF", "C6": "100pF", "C7": "100pF", "C8": "100pF", "C9": "100pF",
          "L1": "56nH", "R1": "100k", "R2": "100k", "R3": "100k", "R4": "1k", "U1": "PMA2-63LN+", "U2": "RFSW6024", "U3": "RFSW6024", "U4": "TPS22917DBV"}
ok = True
for name, pins in EXPECT.items():
    hit = frozenset(pins) in got; ok &= hit; print("%-34s %s" % (name, "OK" if hit else "MISMATCH"))
extra = got - {frozenset(p) for p in EXPECT.values()} - {frozenset(p) for p in OPEN}
if extra: ok = False; print("unexpected nets:", [sorted(e) for e in extra])
bad = {r: (vals.get(r), v) for r, v in VALUES.items() if vals.get(r) != v}
if bad: ok = False; print("value mismatches (got, want):", bad)
unexpected = set(vals) - set(VALUES) - {"J1", "J2", "J3", "J4", "J5"}
if unexpected: ok = False; print("unexpected parts:", unexpected)
print("PASS: %d nets, %d parts match the intended circuit" % (len(got), len(vals)) if ok else "FAIL"); sys.exit(0 if ok else 1)
