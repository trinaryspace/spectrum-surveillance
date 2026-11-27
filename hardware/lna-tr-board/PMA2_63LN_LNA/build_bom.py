"""Write BOM_DigiKey_PMA2_63LN_LNA.xlsx (same layout as ../../2.4G_PA/SKY65900_PA/BOM_DigiKey_SKY65900_PA.xlsx).
Needs openpyxl. Prices, stock and status were read on live DigiKey US pages on 2026-11-11."""
import os
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = os.path.dirname(os.path.abspath(__file__))
KW = "https://www.digikey.com/en/products/result?keywords="
D = "https://www.digikey.com/en/products/detail/"
# (part name, purpose / description, URL, quantity, price per unit)
BOARD = [
    ("PMA2-63LN+", "U1: 0.4-6 GHz low-noise amplifier MMIC, DigiKey 3157-PMA2-63LN+CT-ND (1 spare; 250 V ESD rating)", D + "mini-circuits/PMA2-63LN/16565815", 2, 6.56),
    ("U.FL-R-SMT-1(10)", "J1, J2: U.FL RF connectors (input, output)", KW + "H11891CT-ND", 2, 1.67),
    ("GRM1555C1H151JA01D", "C1, C2: 150 pF C0G DC blocks (eval board part, other reel suffix)", KW + "GRM1555C1H151JA01D", 10, 0.030),
    ("GRM1555C1H101JA01J", "C3: 100 pF C0G RF bypass of the bias choke (eval ...JA01D suffix is out of stock; same capacitor)", KW + "490-7754-1-ND", 10, 0.021),
    ("CL05A105KA5NQNC", "C4: 1 uF 25 V X5R supply bypass. Replaces eval GRM155R61E105KA12D (0 in stock); same value, voltage, dielectric, size", KW + "CL05A105KA5NQNC", 10, 0.109),
    ("LQW15AN56NG80D", "L1: 56 nH 2 % wirewound bias choke, 340 mA, 1.0 ohm. Replaces eval Coilcraft 0402CS-56NXGLW (see Optional)", KW + "LQW15AN56NG80D", 5, 0.16),
    ("TSW-103-07-G-S", "J3: 1x3 header, VDD / GND / VIADJ (mount from the bottom, solder on top)", D + "samtec-inc/TSW-103-07-G-S/1101324", 1, 0.27),
]
TUNE = [
    ("GRM1555C1H221JA01D", "Tuning: 220 pF for C1/C2 (more gain and better match below 0.6 GHz)", KW + "GRM1555C1H221JA01D", 10, 0.034),
    ("GRM1555C1H102JA01D", "Tuning: 1000 pF for C1/C2 (extends the low end further) or C3", KW + "GRM1555C1H102JA01D", 10, 0.034),
    ("LQW15AN47NG80D", "Tuning: 47 nH for L1 (higher self-resonance, better above 3 GHz)", KW + "LQW15AN47NG80D", 5, 0.16),
    ("LQW15AN33NG80D", "Tuning: 33 nH for L1 (best above 3 GHz, costs gain below 1 GHz)", KW + "LQW15AN33NG80D", 5, 0.16),
    ("LQW15AN68NG80D", "Tuning: 68 nH for L1 (favours 0.4-1 GHz)", KW + "LQW15AN68NG80D", 5, 0.16),
]
OPT = [
    ("FIT0833", "U.FL to SMA jack pigtail, 100 mm, 6 GHz, for connecting the VNA (skip if you have the PA board's)", D + "dfrobot/FIT0833/15283062", 2, 4.90),
    ("30TCW25", "30 AWG (0.25 mm) tinned copper wire, 25 ft, for the two vias under U1 (a strand of hook-up wire also works)", D + "remington-industries/30TCW25/11614884", 1, 17.23),
    ("24TCW25", "24 AWG (0.51 mm) tinned copper wire, 25 ft, for the other 14 ground vias (skip if left over from the PA board)", D + "remington-industries/24TCW25/11613751", 1, 19.12),
    ("0402CS-56NXGRW", "Exact eval-board L1 (Coilcraft, DigiKey Marketplace). Adds a separate $10.00 shipping fee, not in this total", KW + "0402CS-56NXGRW", 1, 2.48),
]
NOTES = [
    "Prices are DigiKey US list prices seen on 2026-11-11 at the quantity shown; shipping, tax and tariffs are not included.",
    "0402 capacitors are priced at the 10-piece break, which costs less than buying 2 or 3 singly and leaves spares.",
    "All board and tuning parts were Active and in stock on that date. Substitutions from the eval-board BOM: C4 and L1 (reasons in column B).",
    "The eval board has no unpopulated (DNI) positions.",
]
wb = Workbook(); ws = wb.active; ws.title = "DigiKey BOM"
F, FB = Font(name="Arial", size=10), Font(name="Arial", size=10, bold=True)
HEAD = PatternFill("solid", fgColor="D9E1F2"); SEC = PatternFill("solid", fgColor="F2F2F2")
ws.append(["Part name", "Purpose / description", "Supplier", "URL", "Quantity", "Price / unit (USD)", "Total price (USD)"])
subs = []
def section(title, rows, sub_label):
    ws.append([title]); first = ws.max_row + 1
    for name, why, url, qty, price in rows:
        r = ws.max_row + 1; ws.append([name, why, "DigiKey", url, qty, price, "=E%d*F%d" % (r, r)]); ws.cell(r, 4).hyperlink = url
    last = ws.max_row; ws.append([sub_label, None, None, None, None, None, "=SUM(G%d:G%d)" % (first, last)]); subs.append(ws.max_row); ws.append([])
    return ws.max_row - 1
section("Board parts", BOARD, "Board parts subtotal")
section("Bench tuning parts", TUNE, "Bench tuning parts subtotal")
section("Optional", OPT, "Optional subtotal")
ws.append(["Total, board + tuning parts", None, None, None, None, None, "=G%d+G%d" % (subs[0], subs[1])]); t1 = ws.max_row
ws.append(["Total including optional", None, None, None, None, None, "=G%d+G%d+G%d" % tuple(subs)]); t2 = ws.max_row
ws.append([])
for n in NOTES: ws.append([n])
bold_rows = {1, t1, t2, *subs}
for row in ws.iter_rows():
    for c in row:
        c.font = FB if (c.row in bold_rows or (c.column == 1 and c.value in ("Board parts", "Bench tuning parts", "Optional"))) else F
        if c.column == 2: c.alignment = Alignment(wrap_text=True, vertical="top")
        if c.column == 6 and c.row > 1: c.number_format = "$0.000"
        if c.column == 7 and c.row > 1: c.number_format = "$0.00"
    if row[0].row == 1:
        for c in row: c.fill = HEAD
    elif row[0].value in ("Board parts", "Bench tuning parts", "Optional"):
        for c in row: c.fill = SEC
for col, w in zip("ABCDEFG", (24, 62, 10, 70, 9, 12, 12)): ws.column_dimensions[col].width = w
ws.freeze_panes = "A2"
out = os.path.join(HERE, "BOM_DigiKey_PMA2_63LN_LNA.xlsx"); wb.save(out)
exp = lambda rows: sum(q * p for *_, q, p in rows)
print("saved", out); print("expected: board %.2f, tuning %.2f, optional %.2f, board+tuning %.2f, all %.2f" % (exp(BOARD), exp(TUNE), exp(OPT), exp(BOARD) + exp(TUNE), exp(BOARD) + exp(TUNE) + exp(OPT)))
