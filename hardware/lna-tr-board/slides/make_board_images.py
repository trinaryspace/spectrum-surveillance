"""Slide-ready schematic and board images for PMA2_63LN_LNA_SW, from the KiCad files.
Needs kicad-cli (KiCad 10) and pymupdf (pip install pymupdf). Run with any Python that has pymupdf."""
import os, subprocess, sys
import pymupdf
HERE = os.path.dirname(os.path.abspath(__file__)); PRJ = os.path.join(HERE, "..", "PMA2_63LN_LNA_SW"); NAME = "PMA2_63LN_LNA_SW"
CLI = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
PCB, SCH = os.path.join(PRJ, NAME + ".kicad_pcb"), os.path.join(PRJ, NAME + ".kicad_sch")
MM = 72 / 25.4
def run(*a):
    r = subprocess.run([CLI, *a], capture_output=True, text=True)
    if r.returncode: sys.exit("kicad-cli failed: %s\n%s" % (" ".join(a[:3]), (r.stderr or r.stdout)[-400:]))
def crop_pdf(pdf, out, box_mm, dpi, page=0):
    """render the box (x0, y0, x1, y1 in mm from the page's top-left) of a PDF page to a PNG."""
    doc = pymupdf.open(pdf); pg = doc[page]; x0, y0, x1, y1 = box_mm
    pix = pg.get_pixmap(dpi=dpi, clip=pymupdf.Rect(x0 * MM, y0 * MM, x1 * MM, y1 * MM), alpha=False); pix.save(out); print("wrote", os.path.basename(out), "%dx%d" % (pix.width, pix.height))
tmp = os.path.join(HERE, "_tmp"); os.makedirs(tmp, exist_ok=True)
# schematic: the drawing occupies about x 22-268, y 22-156 mm of the A4 sheet
run("sch", "export", "pdf", "-o", os.path.join(tmp, "sch.pdf"), SCH)
crop_pdf(os.path.join(tmp, "sch.pdf"), os.path.join(HERE, "schematic_full.png"), (22, 22, 268, 156), 300)
crop_pdf(os.path.join(tmp, "sch.pdf"), os.path.join(HERE, "schematic_rf_chain.png"), (48, 84, 262, 156), 330)
# board: origin of the layout is at (100, 100) mm; outline x 80.9-121.1, y 84.7-110.4
BOARD = (79.4, 83.2, 122.6, 111.9)
for name, layers, extra in (("board_copper_top.png", "F.Cu,Edge.Cuts", ["--black-and-white"]), ("board_copper_bottom.png", "B.Cu,Edge.Cuts", ["--black-and-white"]),
                            ("board_layout_colour.png", "B.Cu,F.Cu,Edge.Cuts", [])):
    pdf = os.path.join(tmp, name[:-4] + ".pdf"); run("pcb", "export", "pdf", "-o", pdf, "-l", layers, "--mode-single", *extra, PCB)
    crop_pdf(pdf, os.path.join(HERE, name), BOARD, 1100)
for name, extra in (("board_3d_top.png", ["--side", "top"]), ("board_3d_angle.png", ["--side", "top", "--perspective", "--rotate", "-40,0,25", "--zoom", "0.85"])):
    run("pcb", "render", "-o", os.path.join(HERE, name), "-w", "1920", "-h", "1080", "--background", "transparent", "--quality", "high", *extra, PCB); print("wrote", name)
for fn in os.listdir(tmp): os.remove(os.path.join(tmp, fn))
os.rmdir(tmp)
