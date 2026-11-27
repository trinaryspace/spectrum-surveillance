"""Write BOM_DigiKey_PMA2_63LN_LNA_SW.xlsx (T/R revision; same layout as the PA board's BOM workbook).
Needs openpyxl. Every line was read on a live DigiKey US page on 2026-11-11: Active, in stock, shipping from
DigiKey's own stock (no Marketplace listings), orderable from 1 piece. Mouser could not be checked (site timed out)."""
import os
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = os.path.dirname(os.path.abspath(__file__))
KW = "https://www.digikey.com/en/products/result?keywords="
D = "https://www.digikey.com/en/products/detail/"
# (part name, purpose / description, URL, quantity, price per unit)
BOARD = [
    ("PMA2-63LN+", "U1: 0.4-6 GHz low-noise amplifier MMIC, DigiKey 3157-PMA2-63LN+CT-ND (1 spare; 250 V ESD rating)", D + "mini-circuits/PMA2-63LN/16565815", 2, 6.56),
    ("RFSW6024TR13", "U2, U3: SPDT T/R switches, 5 MHz-6 GHz, 4x4 mm QFN 0.65 mm pitch, +33 dBm on path (1 spare). Replaces SKY13351-378LF (1x1 mm, +30 dBm)", D + "qorvo/RFSW6024TR13/24367329", 3, 3.21),
    ("TPS22917DBVR", "U4: load switch for the LNA +5 V supply, SOT-23-6, reads 3.3 V logic (1 spare)", D + "texas-instruments/TPS22917DBVR/9685637", 2, 0.58),
    ("U.FL-R-SMT-1(10)", "J1, J2, J4, J5: U.FL connectors (antenna, radio, from PA output, to PA input)", KW + "H11891CT-ND", 4, 1.67),
    ("GRM1555C1H151JA01D", "C1, C2: 150 pF C0G DC blocks around the LNA", KW + "GRM1555C1H151JA01D", 10, 0.030),
    ("GRM1555C1H101JA01J", "C3, C6, C7, C8, C9: 100 pF C0G (choke RF ground; switch control and supply bypass)", KW + "490-7754-1-ND", 10, 0.021),
    ("CL05A105KA5NQNC", "C4, C5: 1 uF 25 V X5R (LNA supply bypass; load-switch input)", KW + "CL05A105KA5NQNC", 10, 0.109),
    ("LQW15AN56NG80D", "L1: 56 nH 2 % wirewound bias choke (replaces eval-board Coilcraft 0402CS-56NXGLW)", KW + "LQW15AN56NG80D", 5, 0.16),
    ("RC1206FR-07100KL", "R1, R2, R3: 100 k 1206 pull-downs on LNA_EN, SW_ANT, SW_RADIO (default = transmit path, LNA off)", KW + "RC1206FR-07100KL", 10, 0.053),
    ("RC1206FR-071KL", "R4: 1 k 1206 in series with SW_ANT; also carries it over the +5 V trace (1 spare)", KW + "RC1206FR-071KL", 2, 0.11),
    ("TSW-107-07-G-S", "J3: 1x7 header: SW_ANT, GND, VIADJ, GND, LNA_EN, VDD, SW_RADIO (mount from the bottom, solder on top)", KW + "612-TSW-107-07-G-S-ND", 1, 0.76),
]
TUNE = [
    ("GRM1555C1H221JA01D", "Tuning: 220 pF for C1/C2 (more gain and better match below 0.6 GHz)", KW + "GRM1555C1H221JA01D", 10, 0.034),
    ("GRM1555C1H102JA01D", "Tuning: 1000 pF for C1/C2 (extends the low end further) or C3", KW + "GRM1555C1H102JA01D", 10, 0.034),
    ("LQW15AN47NG80D", "Tuning: 47 nH for L1 (higher self-resonance, better above 3 GHz)", KW + "LQW15AN47NG80D", 5, 0.16),
    ("LQW15AN33NG80D", "Tuning: 33 nH for L1 (best above 3 GHz, costs gain below 1 GHz)", KW + "LQW15AN33NG80D", 5, 0.16),
    ("LQW15AN68NG80D", "Tuning: 68 nH for L1 (favours 0.4-1 GHz)", KW + "LQW15AN68NG80D", 5, 0.16),
]
OPT = [
    ("A-1PA-113-100B2", "U.FL to U.FL jumper, 100 mm, 6 GHz: J5 to the PA input and the PA output to J4 (skip if you have jumpers)", D + "A-1PA-113-100B2/ARF1580-ND/1012541", 2, 7.14),
    ("CAB.721", "U.FL to SMA jack pigtail, 100 mm, 6 GHz, for the VNA (skip if you have the PA board's)", D + "taoglas-limited/CAB-721/3664641", 2, 5.69),
]
NOTES = [
    "Prices are DigiKey US list prices seen on 2026-11-11 at the quantity shown; shipping, tax and tariffs are not included.",
    "Every line was Active, in stock and shipping from DigiKey's own stock on that date (no Marketplace listings). Mouser could not be checked: its site timed out.",
    "0402 capacitors and the 100 k resistors are priced at the 10-piece break, which costs less than buying a few singly and leaves spares.",
    "Not listed: tinned copper wire for the ground vias (0.5 mm for 31 holes, 0.25-0.3 mm for the 2 under U1). DigiKey's own-stock spools cost $90+; a strand of hook-up wire works.",
    "Substitutions from the eval-board BOM: C4/C5 (Murata part out of stock) and L1 (Coilcraft is Marketplace-only at DigiKey).",
]
wb = Workbook(); ws = wb.active; ws.title = "DigiKey BOM"
F, FB = Font(name="Arial", size=10), Font(name="Arial", size=10, bold=True)
HEAD = PatternFill("solid", fgColor="D9E1F2"); SEC = PatternFill("solid", fgColor="F2F2F2")
SECTIONS = ("Board parts", "Bench tuning parts", "Optional")
ws.append(["Part name", "Purpose / description", "Supplier", "URL", "Quantity", "Price / unit (USD)", "Total price (USD)"])
subs = []
def section(title, rows, sub_label):
    ws.append([title]); first = ws.max_row + 1
    for name, why, url, qty, price in rows:
        r = ws.max_row + 1; ws.append([name, why, "DigiKey", url, qty, price, "=E%d*F%d" % (r, r)]); ws.cell(r, 4).hyperlink = url
    last = ws.max_row; ws.append([sub_label, None, None, None, None, None, "=SUM(G%d:G%d)" % (first, last)]); subs.append(ws.max_row); ws.append([])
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
        c.font = FB if (c.row in bold_rows or (c.column == 1 and c.value in SECTIONS)) else F
        if c.column == 2: c.alignment = Alignment(wrap_text=True, vertical="top")
        if c.column == 6 and c.row > 1: c.number_format = "$0.000"
        if c.column == 7 and c.row > 1: c.number_format = "$0.00"
    if row[0].row == 1:
        for c in row: c.fill = HEAD
    elif row[0].value in SECTIONS:
        for c in row: c.fill = SEC
for col, w in zip("ABCDEFG", (24, 62, 10, 70, 9, 12, 12)): ws.column_dimensions[col].width = w
ws.freeze_panes = "A2"
out = os.path.join(HERE, "BOM_DigiKey_PMA2_63LN_LNA_SW.xlsx"); wb.save(out)
exp = lambda rows: sum(q * p for *_, q, p in rows)
print("saved", out); print("expected: board %.2f, tuning %.2f, optional %.2f, board+tuning %.2f, all %.2f" % (exp(BOARD), exp(TUNE), exp(OPT), exp(BOARD) + exp(TUNE), exp(BOARD) + exp(TUNE) + exp(OPT)))
