"""
Spectrum surveillance lamp - full mechanical mock-up v3 (CadQuery), excluding caustic domes and lamp shade.
All dimensions in mm. Edit PARAMETERS and re-run to regenerate every STEP / STL / DXF.

Coordinate system: Z = 0 is the TOP face of the outer-cage bottom disk. Rotation axis = Z.
Front of the lamp (power button) faces -Y. Back (DC jack, cable spine) faces +Y.
Antenna beam (tip) points +Y at the calibrated home position, toward the cable cover.
"""
import math
import os
import cadquery as cq

# ============================== PARAMETERS ==============================
IN = 25.4
T = 3.175                       # acrylic sheet (1/8")

# Shell (square frustum, one continuous taper interrupted by the cage)
SHELL_BOT_W = 6.5 * IN
LOWER_H = 4.5 * IN
CAGE_H = 3.0 * IN               # outer cage: bottom disk underside -> top disk top
UPPER_H = 4.5 * IN
SHELL_TOP_W = 2.5 * IN
TAPER = (SHELL_BOT_W - SHELL_TOP_W) / (LOWER_H + CAGE_H + UPPER_H)

# Lazy susan (6")
LS_T = 7.94                     # 5/16" - measure yours
LS_SIZE = 6 * IN
LS_OPEN_D = 90.0                # REFERENCE ONLY - must clear the 40 mm hub, measure yours

# Cages: one-piece printed rings, acrylic disks rest on their top/bottom faces
INNER_WALL_RI, INNER_WALL_RO = 156.0, 160.0
OUTER_WALL_RI, OUTER_WALL_RO = 168.0, 172.0
FLANGE_W, FLANGE_T = 5.0, 6.0   # inward ledge the disks sit on / screw into
LIP_W = 2.0                     # rim of the printed cage that wraps the disk edge
DISK_CLR = 0.1                  # radial clearance disk -> lip (tune to your laser kerf / printer)
INNER_DISK_D = 2 * (INNER_WALL_RO - LIP_W - DISK_CLR)
OUTER_DISK_D = 2 * (OUTER_WALL_RO - LIP_W - DISK_CLR)
CAGE_CLEAR = 3.0
WIN_W, WIN_PITCH = 20.0, 12.0   # cage windows (swap in your own pattern later)

# Drive
MOD, Z_GEAR, Z_PINION, FACE, BACKLASH = 1.5, 60, 14, 8.0, 0.15
HUB_OD, HUB_ID = 40.0, 26.0
INSERT_D = 4.0                  # M3 heat-set insert hole
CLR = 3.4                       # M3 clearance
GEAR_TOP_Z = -8.0
MOTOR_ANGLE, FORK_ANGLE = 45.0, 225.0
GB_D, GB_L, MOTOR_BODY_D, MOTOR_BODY_L, ENCODER_L = 37.0, 29.0, 33.5, 22.0, 15.0
SHAFT_OFFSET, SHAFT_L, MOTOR_HOLE_PCD = 7.0, 15.0, 31.0
SR_BODY_D, SR_BODY_L, SR_FLANGE_D, SR_FLANGE_T, SR_HOLE_PCD = 22.0, 20.0, 44.0, 3.0, 34.0

# Antenna
ANT_LEN, ANT_BASE_W, ANT_TIP_W, ANT_T = 264.07, 202.72, 20.0, 0.58
ANT_AXIS_FROM_BASE = 112.77
ANT_HEIGHT_ABOVE_DISK = 32.0    # raised (was 24) to leave room for electronics underneath
HOME_ANGLE = 90.0               # antenna tip direction when calibrated = toward the cable cover (+Y)

# Raspberry Pi 4, standing on its short edge, spinning in the upper shell
PI_W, PI_L = 56.0, 85.0
PI_BOARD_Y = -3.0               # board mid-plane offset from the axis
PI_BOTTOM_ABOVE_SHELL = 2.0
TUBE_D, TUBE_TOP = 8.0, 265.0

# Top platform + LED scaffold
TOP_PLAT_D = INNER_DISK_D          # same as the inner cage disks
SCAF_R = 52.0
N_RIBS = 8
RIB_W = 10.0                    # set to your LED strip width

# Front-panel controls (s = mm from panel centre, + = right when facing the front)
BUTTON_D = 16.2                 # all four buttons: 16 mm panel-mount
BUTTONS = [("motor_left", -40.5, BUTTON_D), ("motor_right", -13.5, BUTTON_D),
           ("frequency", 13.5, BUTTON_D), ("power", 40.5, BUTTON_D)]
BUTTON_L = 30.0                 # height up the panel
JACK_D = 11.0

OUT = "/mnt/user-data/outputs/lamp_v3"
for sub in ("", "/stl", "/dxf"):
    os.makedirs(OUT + sub, exist_ok=True)

# ============================== DERIVED ==============================
LOWER_Z0 = -T - LOWER_H
LOWER_A = SHELL_BOT_W / 2
LOWER_B = LOWER_A - TAPER / 2 * LOWER_H
OUTER_TOP_Z = -T + CAGE_H
OUTER_TOP_Z0 = OUTER_TOP_Z - T
UPPER_Z0 = OUTER_TOP_Z
UPPER_A = LOWER_A - TAPER / 2 * (LOWER_H + CAGE_H)
UPPER_B = SHELL_TOP_W / 2
TOP_PLAT_Z0 = UPPER_Z0 + UPPER_H
TOP_PLAT_Z1 = TOP_PLAT_Z0 + T

INNER_BOT_Z0 = LS_T
INNER_BOT_Z1 = INNER_BOT_Z0 + T
INNER_TOP_Z1 = OUTER_TOP_Z0 - CAGE_CLEAR
INNER_TOP_Z0 = INNER_TOP_Z1 - T
ANT_Z = INNER_BOT_Z1 + ANT_HEIGHT_ABOVE_DISK

CENTER_DIST = MOD * (Z_GEAR + Z_PINION) / 2
GB_U = CENTER_DIST - SHAFT_OFFSET
GEAR_BOT_Z = GEAR_TOP_Z - FACE
MOTOR_FACE_Z = GEAR_TOP_Z - SHAFT_L

# ============================== HELPERS ==============================
def box(x0, x1, y0, y1, z0, z1):
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def cyl(d, z0, z1, x=0.0, y=0.0):
    return cq.Workplane("XY").center(x, y).circle(d / 2).extrude(z1 - z0).translate((0, 0, z0))


def rotz(wp, deg):
    return wp.rotate((0, 0, 0), (0, 0, 1), deg)


def polar(r, deg):
    a = math.radians(deg)
    return r * math.cos(a), r * math.sin(a)


def loc(u, v, deg):
    a = math.radians(deg)
    return u * math.cos(a) - v * math.sin(a), u * math.sin(a) + v * math.cos(a)


def sector(ri, ro, a0, a1, z0, z1, n=24):
    pts = [polar(ro, a0 + (a1 - a0) * i / n) for i in range(n + 1)]
    pts += [polar(ri, a1 - (a1 - a0) * i / n) for i in range(n + 1)]
    return cq.Workplane("XY").polyline(pts).close().extrude(z1 - z0).translate((0, 0, z0))


def inv(a):
    return math.tan(a) - a


def gear_points(m, z, backlash=0.0, pa_deg=20.0, nf=10):
    pa = math.radians(pa_deg)
    rp, rb = m * z / 2, m * z / 2 * math.cos(pa)
    ra, rf = rp + m, rp - 1.25 * m
    hp = math.pi / (2 * z) - (backlash / 2) / (2 * rp)
    th = lambda r: hp + inv(pa) - inv(math.acos(rb / max(r, rb)))
    r0 = max(rf, rb)
    fr = [r0 + (ra - r0) * i / nf for i in range(nf + 1)]
    pts = []
    for i in range(z):
        c = 2 * math.pi * i / z
        if rf < rb:
            pts.append((rf * math.cos(c - th(rb)), rf * math.sin(c - th(rb))))
        pts += [(r * math.cos(c - th(r)), r * math.sin(c - th(r))) for r in fr]
        tt = th(ra)
        pts += [(ra * math.cos(c - tt + 2 * tt * k / 3), ra * math.sin(c - tt + 2 * tt * k / 3)) for k in (1, 2)]
        pts += [(r * math.cos(c + th(r)), r * math.sin(c + th(r))) for r in reversed(fr)]
        if rf < rb:
            pts.append((rf * math.cos(c + th(rb)), rf * math.sin(c + th(rb))))
        a0, a1 = c + th(rf), 2 * math.pi * (i + 1) / z - th(rf)
        pts += [(rf * math.cos(a0 + (a1 - a0) * k / 3), rf * math.sin(a0 + (a1 - a0) * k / 3)) for k in (1, 2)]
    return pts


def gear_solid(m, z, face, backlash):
    return cq.Workplane("XY").polyline(gear_points(m, z, backlash)).close().extrude(face)


PARTS = []          # (name, workplane, colour, export_kind)


def add(name, wp, color, kind=None):
    PARTS.append((name, wp, color, kind))
    return wp


GREY = (0.35, 0.35, 0.4)
ACRYL = (0.8, 0.85, 0.9, 0.55)
SHELL = (0.25, 0.45, 0.8)
SHELL2 = (0.6, 0.6, 0.65)
ROT = (0.1, 0.6, 0.45)
REF = (0.75, 0.75, 0.75)

# ============================== SHELL PANELS ==============================
ROT_OF = {"front": 0, "right": 90, "back": 180, "left": 270}


def shell_geometry(a, b, H):
    th = math.atan((a - b) / H)
    return th, H / math.cos(th)


def panel_points(a, b, H, off, tabs_bot, tabs_top, lb, lt):
    th, L = shell_geometry(a, b, H)
    hw = lambda l: a - (a - b) * l / L - off
    pts = [(-hw(0), 0)]
    for c, w in sorted(tabs_bot):
        pts += [(c - w / 2, 0), (c - w / 2, -lb), (c + w / 2, -lb), (c + w / 2, 0)]
    pts += [(hw(0), 0), (hw(L), L)]
    for c, w in sorted(tabs_top, reverse=True):
        pts += [(c + w / 2, L), (c + w / 2, L + lt), (c - w / 2, L + lt), (c - w / 2, L)]
    pts.append((-hw(L), L))
    return pts


def make_shell(prefix, a, b, H, z0, tabs, holes, below_depth, color_fb, color_side):
    """tabs: {'fb': (bot, top), 'side': (bot, top)} lists of (s_centre, width)
       holes: {panel: [(s, l, d), ...]}  below_depth: how deep bottom tabs go"""
    th, L = shell_geometry(a, b, H)
    off_side = T / math.cos(th)
    dz = T * math.sin(th)                       # inner bottom corner sits on the part below
    a_r, H_r, z0_r = a - (a - b) * dz / H, H - dz, z0 + dz
    lb, lt = (below_depth + dz) / math.cos(th), T / math.cos(th)
    panels, slots_below, slots_above = {}, [], []
    for name, rz in ROT_OF.items():
        kind = "fb" if name in ("front", "back") else "side"
        off = 0.0 if kind == "fb" else off_side
        tb, tt = tabs[kind]
        pts = panel_points(a_r, b, H_r, off, tb, tt, lb, lt)
        flat = cq.Workplane("XY").polyline(pts).close().extrude(T)
        for s, l, d in holes.get(name, []):
            flat = flat.cut(cyl(d, -1, T + 1, s, l))
        cq.exporters.export(flat.section(T / 2), f"{OUT}/dxf/{prefix}_{name}_panel.dxf")
        solid = (flat.translate((0, 0, -T))
                 .rotate((0, 0, 0), (1, 0, 0), 90 - math.degrees(th))
                 .translate((0, -a_r, z0_r)))
        panels[name] = rotz(solid, rz)
        add(f"{prefix}_{name}_panel_acrylic", panels[name],
            color_fb if kind == "fb" else color_side)
        c = 0.15
        for s, w in tb:   # bottom tabs go DOWN into the part below (shift outward)
            y0, y1 = -(a + below_depth * math.tan(th) + c), -(a - off_side - c)
            slots_below.append(rotz(box(s - w / 2 - c, s + w / 2 + c, y0, y1, z0 - 50, z0 + 1), rz))
        for s, w in tt:   # top tabs go UP through a disk (shift inward)
            y0, y1 = -(b + c), -(b - off_side - T * math.tan(th) - c)
            slots_above.append(rotz(box(s - w / 2 - c, s + w / 2 + c, y0, y1, z0 + H - 1, z0 + H + 50), rz))
    def to_global(wp, rz):
        return rotz(wp.rotate((0, 0, 0), (1, 0, 0), 90 - math.degrees(th)).translate((0, -a_r, z0_r)), rz)
    return panels, slots_below, slots_above, to_global


def ycyl(d, x, y0, y1, z):
    return cq.Workplane("XY").add(cq.Solid.makeCylinder(d / 2, y1 - y0, cq.Vector(x, y0, z), cq.Vector(0, 1, 0)))


def yz_prism(pts, x0, x1):
    """pts are (y, z) pairs; extruded along X from x0 to x1"""
    return (cq.Workplane("XY").polyline(pts).close().extrude(x1 - x0)
            .rotate((0, 0, 0), (1, 1, 1), 120).translate((x0, 0, 0)))


def revolve_rz(pts):
    """pts are (r, z) pairs; revolved about Z"""
    return cq.Workplane("XZ").polyline(pts).close().revolve(360, (0, 0, 0), (0, 1, 0))


# ============================== SHELLS ==============================
lower_th, lower_L = shell_geometry(LOWER_A, LOWER_B, LOWER_H)
upper_th, upper_L = shell_geometry(UPPER_A, UPPER_B, UPPER_H)

lower_panels, base_slots, outer_bot_shell_slots, lower_to_global = make_shell(
    "lower", LOWER_A, LOWER_B, LOWER_H, LOWER_Z0,
    tabs={"fb": ([(-45, 20), (45, 20)], [(-35, 20), (35, 20)]),
          "side": ([(-40, 20), (40, 20)], [(-30, 20), (30, 20)])},
    holes={"front": [(s, BUTTON_L, d) for _, s, d in BUTTONS],
           "back": [(-40, 25, JACK_D), (0, lower_L - 8, 6.0)]},
    below_depth=4.0, color_fb=SHELL2, color_side=SHELL)

upper_panels, outer_top_shell_slots, top_plat_slots, upper_to_global = make_shell(
    "upper", UPPER_A, UPPER_B, UPPER_H, UPPER_Z0,
    tabs={"fb": ([(-25, 16), (25, 16)], [(0, 16)]),
          "side": ([(-22, 16), (22, 16)], [(0, 14)])},
    holes={"back": [(0, 8, 6.0)]},
    below_depth=T, color_fb=SHELL2, color_side=SHELL)

# ============================== BASE (printed) ==============================
BASE_W, BASE_T = SHELL_BOT_W + 12, 8.0
base = box(-BASE_W / 2, BASE_W / 2, -BASE_W / 2, BASE_W / 2, LOWER_Z0 - BASE_T, LOWER_Z0)
for sx in (-1, 1):
    for sy in (-1, 1):
        base = base.union(cyl(16, LOWER_Z0 - BASE_T - 3, LOWER_Z0 - BASE_T, sx * 70, sy * 70))
for p in lower_panels.values():
    base = base.cut(p)
# cradle rails for the base ESP32 dev board (28 mm wide PCB slides in)
ESP_X0, ESP_X1 = -72.0, -15.0
for y0, y1 in ((-17.5, -13.2), (13.2, 17.5)):
    base = base.union(box(ESP_X0, ESP_X1, y0, y1, LOWER_Z0, LOWER_Z0 + 8))
base = base.cut(box(ESP_X0 - 1, ESP_X1 + 1, -14.6, 14.6, LOWER_Z0 + 3, LOWER_Z0 + 4.8))
base = base.cut(box(ESP_X0 - 1, ESP_X1 + 1, -12.5, 12.5, LOWER_Z0 + 3, LOWER_Z0 + 9))
add("base_print", base, (0.15, 0.2, 0.45), "stl")

# ============================== CAGE RINGS (one piece each) ==============================
def angdiff(a, b):
    return abs((a - b + 180) % 360 - 180)


def cage_ring(ri, ro, zb, zt, skip_angles, skip_thr):
    """zb = underside of bottom disk, zt = top of top disk. Disks drop into the lips at both ends."""
    fw, ft, lw = FLANGE_W, FLANGE_T, LIP_W
    prof = [(ri - fw, zb + T), (ro - lw, zb + T), (ro - lw, zb), (ro, zb), (ro, zt), (ro - lw, zt),
            (ro - lw, zt - T), (ri - fw, zt - T), (ri - fw, zt - T - ft), (ri, zt - T - ft - fw),
            (ri, zb + T + ft), (ri - fw, zb + T + ft)]
    ring = revolve_rz(prof)
    rm = (ri + ro) / 2
    half = math.degrees(WIN_W / 2 / rm)
    n = int(round(360 / WIN_PITCH))
    for k in range(n):
        a = WIN_PITCH / 2 + k * WIN_PITCH
        if any(angdiff(a, s_) < skip_thr for s_ in skip_angles):
            continue
        ring = ring.cut(sector(ri - 1, ro + 1, a - half, a + half, zb + T + ft + 2, zt - T - ft - fw - 2, 6))
    return ring


# antenna footprint (tip toward HOME_ANGLE)
ax0 = -ANT_AXIS_FROM_BASE
ant_local = [(ax0, -ANT_BASE_W / 2), (ax0 + ANT_LEN, -ANT_TIP_W / 2),
             (ax0 + ANT_LEN, ANT_TIP_W / 2), (ax0, ANT_BASE_W / 2)]
ant_pts = [loc(x, y, HOME_ANGLE) for x, y in ant_local]
corner_angles = [math.degrees(math.atan2(y, x)) for x, y in ant_pts]

inner_ring = cage_ring(INNER_WALL_RI, INNER_WALL_RO, INNER_BOT_Z0, INNER_TOP_Z1,
                                      corner_angles, 7.0)
ant_pocket = (cq.Workplane("XY").polyline(ant_pts).close().offset2D(0.3)
              .extrude(30).translate((0, 0, ANT_Z)))
for ang in corner_angles:          # antenna corner seats, printed as part of the ring (45 deg underside)
    ri = INNER_WALL_RI
    prof = [(ri + 0.5, ANT_Z - 12), (ri + 0.5, ANT_Z + 2.5), (146, ANT_Z + 2.5), (146, ANT_Z - 1.5)]
    seat = (cq.Workplane("XY").polyline(prof).close().extrude(12)
            .rotate((0, 0, 0), (1, 0, 0), 90).translate((0, 6, 0)))
    inner_ring = inner_ring.union(rotz(seat, ang))
inner_ring = inner_ring.cut(ant_pocket)
add("inner_cage_ring_print", inner_ring, (0.3, 0.8, 0.9), "stl")

SPINE_R0 = OUTER_WALL_RO - 0.5
SPINE_C = OUTER_WALL_RO + 3.75
outer_ring = cage_ring(OUTER_WALL_RI, OUTER_WALL_RO, -T, OUTER_TOP_Z, [HOME_ANGLE], 8.5)
add("outer_cage_ring_print", outer_ring, (0.2, 0.55, 0.25), "stl")
SPINE_OUT = OUTER_WALL_RO + 8
spine = box(SPINE_R0, SPINE_OUT, -6, 6, -T, OUTER_TOP_Z).cut(
    box(OUTER_WALL_RO + 1.5, OUTER_WALL_RO + 6, -3.5, 3.5, -T - 1, OUTER_TOP_Z + 1))
spine = spine.cut(cyl(OUTER_WALL_RO * 2 + 0.2, -T - 1, OUTER_TOP_Z + 1))   # match ring curvature
add("cable_spine_print", rotz(spine, HOME_ANGLE), (0.2, 0.55, 0.25), "stl")
SPX, SPY = polar(SPINE_C, HOME_ANGLE)

# ============================== DRIVE ==============================
hub = gear_solid(MOD, Z_GEAR, FACE, BACKLASH / 2).translate((0, 0, GEAR_BOT_Z))
hub = hub.union(cyl(HUB_OD, GEAR_TOP_Z, INNER_BOT_Z0)).cut(cyl(HUB_ID, -60, 60))
for k in range(3):
    hub = hub.cut(cyl(INSERT_D, INNER_BOT_Z0 - 8, INNER_BOT_Z0, *polar(16.5, 90 + 120 * k)))
    hub = hub.cut(cyl(INSERT_D, GEAR_BOT_Z, GEAR_BOT_Z + 6, *polar(SR_HOLE_PCD / 2, 90 + 120 * k)))
add("hub_gear_60T_print", hub, ROT, "stl")

pin = gear_solid(MOD, Z_PINION, FACE, BACKLASH / 2)
pin = pin.cut(cyl(6.15, -1, FACE + 1).cut(box(2.6, 10, -10, 10, -2, FACE + 2)))
_f = (MOTOR_ANGLE * Z_GEAR / 360.0) % 1.0
pin = rotz(pin, 180.0 + (_f + 0.5) * 360.0 / Z_PINION).translate((CENTER_DIST, 0, GEAR_BOT_Z))
add("pinion_14T_print", rotz(pin, MOTOR_ANGLE), (0.9, 0.5, 0.1), "stl")

# Motor bracket: 3 posts + 3 screw tabs + face plate + clamping collar around the gearbox
MF = MOTOR_FACE_Z
PL_T = 5.0
mb = cyl(46, MF, MF + PL_T, GB_U, 0)
mb = mb.union(box(GB_U, 75.5, -7, 7, MF, MF + PL_T))
mb = mb.union(box(40, 50, -34, 34, MF, MF + PL_T))
mb = mb.union(box(69.5, 75.5, -7, 7, MF + PL_T, -T - 4))                 # centre post
mb = mb.union(box(66, 77, -6, 6, -T - 4, -T))                            # centre tab
for sv in (-1, 1):
    mb = mb.union(box(40, 50, min(28 * sv, 34 * sv), max(28 * sv, 34 * sv), MF + PL_T, -T - 4))   # side posts
    mb = mb.union(box(40, 50, min(26 * sv, 34 * sv), max(26 * sv, 34 * sv), -T - 4, -T))         # side tabs
COL_H2 = 16.0
mb = mb.union(cyl(48, MF - COL_H2, MF, GB_U, 0))
mb = mb.union(box(GB_U + 19, GB_U + 27, -9, 9, MF - COL_H2 + 2, MF - 2))  # pinch ears
mb = mb.cut(cyl(GB_D + 1.5, MF - COL_H2 - 1, MF, GB_U, 0))
mb = mb.cut(box(GB_U + 17, GB_U + 28, -1.5, 1.5, MF - COL_H2 - 1, MF))     # clamp slit
mb = mb.cut(ycyl(CLR, GB_U + 23, -10, 10, MF - COL_H2 / 2))
mb = mb.cut(cyl(13, -60, 10, CENTER_DIST, 0))
for k in range(6):
    a = math.radians(30 + 60 * k)
    hx, hy = GB_U + MOTOR_HOLE_PCD / 2 * math.cos(a), MOTOR_HOLE_PCD / 2 * math.sin(a)
    mb = mb.cut(cq.Workplane("XY").center(hx, hy).slot2D(CLR + 3, CLR, 0).extrude(20)
                .translate((0, 0, MF - 5)))
MB_INSERTS = [(71.5, 0), (45, 30), (45, -30)]
for u, v in MB_INSERTS:
    mb = mb.cut(cyl(INSERT_D, -T - 4, -T, u, v))
add("motor_bracket_print", rotz(mb, MOTOR_ANGLE), GREY, "stl")

motor = (cyl(GB_D, -GB_L, 0).union(cyl(MOTOR_BODY_D, -GB_L - MOTOR_BODY_L - ENCODER_L, -GB_L))
         .union(cyl(6, 0, SHAFT_L, SHAFT_OFFSET, 0)).translate((GB_U, 0, MOTOR_FACE_Z)))
add("REF_motor_JGB37_520_with_encoder", rotz(motor, MOTOR_ANGLE), REF)

slipring = cyl(SR_FLANGE_D, GEAR_BOT_Z - SR_FLANGE_T, GEAR_BOT_Z).union(
    cyl(SR_BODY_D, GEAR_BOT_Z - SR_FLANGE_T - SR_BODY_L, GEAR_BOT_Z - SR_FLANGE_T))
add("REF_slip_ring_1196", slipring, (0.95, 0.95, 0.9))
SR_BOT = GEAR_BOT_Z - SR_FLANGE_T - SR_BODY_L

COL_Z0, COL_H = SR_BOT + 2, 8.0
collar = (cq.Workplane("XY").circle(16).circle(SR_BODY_D / 2 + 0.1).extrude(COL_H)
          .union(box(14, 28, -3, 3, 0, COL_H)).cut(box(-20, -9, -0.75, 0.75, 0, COL_H)))
collar = collar.cut(cq.Workplane("XY").circle(17).circle(14.6).extrude(3).translate((0, 0, 2.5))
                    .cut(box(13, 30, -4, 4, 0, 10)))
add("slip_ring_collar_print", rotz(collar.translate((0, 0, COL_Z0)), FORK_ANGLE), (0.9, 0.3, 0.3), "stl")

ARM_Z0 = COL_Z0 - 8
fb = box(50, 72, -6, 6, -T - 5, -T).union(box(50, 58, -6, 6, ARM_Z0, -T - 5))
fb = fb.union(box(22, 58, -10, 10, ARM_Z0, ARM_Z0 + 4))
for v0, v1 in ((-10, -3.8), (3.8, 10)):
    fb = fb.union(box(22, 34, v0, v1, ARM_Z0 + 4, COL_Z0 + COL_H + 6))
for u in (56, 66):
    fb = fb.cut(cyl(INSERT_D, -T - 5, -T, u, 0))
add("slip_ring_fork_bracket_print", rotz(fb, FORK_ANGLE), GREY, "stl")


# ============================== ACRYLIC DISKS ==============================
def holes_cut(wp, holes, z0, z1):
    for (x, y), d in holes:
        wp = wp.cut(cyl(d, z0 - 1, z1 + 1, x, y))
    return wp


ob = cyl(OUTER_DISK_D, -T, 0)
ob = holes_cut(ob, [((0, 0), HUB_OD + 6)]
               + [(loc(u, v, MOTOR_ANGLE), CLR) for u, v in MB_INSERTS]
               + [(loc(u, 0, FORK_ANGLE), CLR) for u in (56, 66)], -T, 0)
for s in outer_bot_shell_slots:
    ob = ob.cut(s)
add("outer_cage_bottom_disk_acrylic", ob, ACRYL, ("dxf", -T / 2))

ot = cyl(OUTER_DISK_D, OUTER_TOP_Z0, OUTER_TOP_Z)
ot = holes_cut(ot, [((0, 0), 88.0)],
               OUTER_TOP_Z0, OUTER_TOP_Z)
for s in outer_top_shell_slots:
    ot = ot.cut(s)
add("outer_cage_top_disk_acrylic", ot, ACRYL, ("dxf", OUTER_TOP_Z0 + T / 2))

ib = cyl(INNER_DISK_D, INNER_BOT_Z0, INNER_BOT_Z1)
ib = holes_cut(ib, [((0, 0), 20.0)] + [(polar(16.5, 90 + 120 * k), CLR) for k in range(3)],
               INNER_BOT_Z0, INNER_BOT_Z1)
add("inner_cage_bottom_disk_acrylic", ib, (0.55, 0.85, 0.95, 0.55), ("dxf", INNER_BOT_Z0 + T / 2))

PI_CRADLE_SCREWS = [polar(32, 90 * k) for k in range(4)]
PI_WIRE_HOLE = loc(0, -22, HOME_ANGLE - 90)
it = cyl(INNER_DISK_D, INNER_TOP_Z0, INNER_TOP_Z1)
it = holes_cut(it, [(p, CLR) for p in PI_CRADLE_SCREWS] + [(PI_WIRE_HOLE, 14.0)],
               INNER_TOP_Z0, INNER_TOP_Z1)
R_ = INNER_DISK_D / 2                                              # calibration notch at antenna tip
notch = cq.Workplane("XY").polyline([(R_ - 6, 0), (R_ + 1, -3), (R_ + 1, 3)]).close().extrude(T + 2)
it = it.cut(rotz(notch.translate((0, 0, INNER_TOP_Z0 - 1)), HOME_ANGLE))
add("inner_cage_top_disk_acrylic", it, (0.55, 0.85, 0.95, 0.55), ("dxf", INNER_TOP_Z0 + T / 2))

# ============================== ANTENNA + ELECTRONICS UNDER IT ==============================
antenna = cq.Workplane("XY").polyline(ant_pts).close().extrude(ANT_T).translate((0, 0, ANT_Z))
add("REF_antenna_LPDA", antenna, (0.95, 0.8, 0.1))
Z_E = INNER_BOT_Z1
for name, (x0, x1, y0, y1, h), col in [
        ("REF_rf_board_1_switch_lna", (-15, 15, -132, -112, 6), (0.1, 0.4, 0.1)),
        ("REF_rf_board_2_splitter", (-17.5, 17.5, -100, -70, 6), (0.1, 0.4, 0.1)),
        ("REF_xiao_esp32_1", (25, 46, -100, -82.5, 5), (0.2, 0.2, 0.2)),
        ("REF_xiao_esp32_2", (-46, -25, -100, -82.5, 5), (0.2, 0.2, 0.2)),
        ("REF_xiao_esp32_3", (25, 46, -75, -57.5, 5), (0.2, 0.2, 0.2)),
        ("REF_xiao_esp32_4", (-46, -25, -75, -57.5, 5), (0.2, 0.2, 0.2)),
        ("REF_buck_12v_to_5v_5A", (-20, 20, -50, -30, 12), (0.1, 0.3, 0.6))]:
    b = box(x0, x1, y0, y1, Z_E, Z_E + h)
    add(name, rotz(b, HOME_ANGLE - 90), col)

# ============================== RASPBERRY PI CRADLE (rotating, upper shell) ==============================
PI_Z0 = UPPER_Z0 + PI_BOTTOM_ABOVE_SHELL
PI_Z1 = PI_Z0 + PI_L
BRD0, BRD1 = PI_BOARD_Y - 0.8, PI_BOARD_Y + 0.8
BP0, BP1 = BRD0 - 8.0, BRD0 - 5.0                     # backplate (5 mm standoffs)
PLATE_Z1 = INNER_TOP_Z1 + 4
pc = cyl(80, INNER_TOP_Z1, PLATE_Z1)
pc = pc.union(box(-PI_W / 2, PI_W / 2, BP0, BP1, PLATE_Z1 - 1, PI_Z1 + 1))
for sx in (-1, 1):
    pc = pc.union(yz_prism([(BP0, PLATE_Z1 - 1), (-32, PLATE_Z1 - 1), (BP0, PLATE_Z1 + 45)],
                           sx * 20 - 2, sx * 20 + 2))
for hz in (PI_Z1 - 3.5, PI_Z1 - 61.5):
    for hx in (-24.5, 24.5):
        pc = pc.union(ycyl(6, hx, BP1 - 0.5, BRD0, hz)).cut(ycyl(2.5, hx, BP0 - 1, BRD0 + 1, hz))
pc = pc.union(box(-8, 8, BP0, 8, PI_Z1 + 1, PI_Z1 + 12))
pc = pc.cut(cyl(TUBE_D + 0.1, PI_Z1 + 3, PI_Z1 + 13))
pc = pc.cut(cyl(14, INNER_TOP_Z1 - 1, PLATE_Z1 + 1, 0, -22))
for p in PI_CRADLE_SCREWS:
    pc = pc.cut(cyl(CLR, INNER_TOP_Z1 - 1, PLATE_Z1 + 1, *p))
pi_cradle = rotz(pc, HOME_ANGLE - 90)
add("pi_cradle_print", pi_cradle, ROT, "stl")
add("REF_raspberry_pi_4", rotz(box(-PI_W / 2, PI_W / 2, BRD0, BRD1 + 16, PI_Z0, PI_Z1), HOME_ANGLE - 90),
    (0.1, 0.5, 0.2))
add("REF_tube_8mm", cyl(TUBE_D, PI_Z1 + 3, TUBE_TOP), (0.8, 0.6, 0.3))

# ============================== STATIONARY ELECTRONICS + CONTROLS ==============================
add("REF_esp32_devkit_base", box(ESP_X0 + 1, ESP_X1 - 1, -14.3, 14.3, LOWER_Z0 + 3.1, LOWER_Z0 + 4.7)
    .union(box(ESP_X0 + 3, ESP_X1 - 3, -12, 12, LOWER_Z0 + 4.7, LOWER_Z0 + 15)), (0.2, 0.2, 0.2))
add("REF_motor_driver_DRV8871", box(30, 55, -50, -30, LOWER_Z0 + 3, LOWER_Z0 + 11), (0.6, 0.1, 0.1))
for name, s_, d in BUTTONS:
    depth = 25
    btn = cyl(d + 4, 0, 2, s_, BUTTON_L).union(cyl(d - 0.2, -depth, 0, s_, BUTTON_L))
    add(f"REF_button_{name}", lower_to_global(btn, ROT_OF["front"]), (0.85, 0.1, 0.1))
jack = cyl(14, 0, 2, -40, 25).union(cyl(11, -20, 0, -40, 25))
add("REF_dc_jack", lower_to_global(jack, ROT_OF["back"]), (0.1, 0.1, 0.1))

# ============================== CABLE COVERS (run to the centre of the back panels) ==============================
cov_b = box(-7, 7, LOWER_B + 2.5, SPINE_OUT, -T - 11, -T)
cov_b = cov_b.cut(box(-5, 5, LOWER_B + 1, OUTER_WALL_RO + 6, -T - 9, -T + 1))
add("cable_cover_under_outer_disk_print", rotz(cov_b, HOME_ANGLE - 90), GREY, "stl")
cov_t = box(-7, 7, UPPER_A + 1.2, SPINE_OUT, OUTER_TOP_Z, OUTER_TOP_Z + 10)
cov_t = cov_t.cut(box(-5, 5, UPPER_A, OUTER_WALL_RO + 6, OUTER_TOP_Z - 1, OUTER_TOP_Z + 8))
add("cable_cover_on_outer_top_disk_print", rotz(cov_t, HOME_ANGLE - 90), GREY, "stl")

# ============================== TOP PLATFORM + LED SCAFFOLD ==============================
tp = cyl(TOP_PLAT_D, TOP_PLAT_Z0, TOP_PLAT_Z1)
tp = holes_cut(tp, [((0, 0), 12.0), ((22, 22), 6.0)]
               + [(polar(50, 90 * k), CLR) for k in range(4)], TOP_PLAT_Z0, TOP_PLAT_Z1)
for s in top_plat_slots:
    tp = tp.cut(s)
add("top_platform_acrylic", tp, (0.9, 0.2, 0.2, 0.7), ("dxf", TOP_PLAT_Z0 + T / 2))

Z_S = TOP_PLAT_Z1
scaf = cq.Workplane("XY").circle(56).circle(45).extrude(4).translate((0, 0, Z_S))
scaf = scaf.union(cyl(30, Z_S, Z_S + 12))
for k in range(4):
    scaf = scaf.union(rotz(box(13, 46, -3, 3, Z_S, Z_S + 4), 90 * k))
ELEV_TOP = 80.0
rib_pts = [(SCAF_R * math.cos(math.radians(a)), SCAF_R * math.sin(math.radians(a)))
           for a in [ELEV_TOP * i / 16 for i in range(17)]]
rib_pts += [((SCAF_R - 4) * math.cos(math.radians(a)), (SCAF_R - 4) * math.sin(math.radians(a)))
            for a in [ELEV_TOP * (16 - i) / 16 for i in range(17)]]
rib0 = (cq.Workplane("XY").polyline(rib_pts).close().extrude(RIB_W)
        .rotate((0, 0, 0), (1, 0, 0), 90).translate((0, RIB_W / 2, Z_S)))
apex_z = Z_S + SCAF_R * math.sin(math.radians(ELEV_TOP))
scaf = scaf.union(cq.Workplane("XY").circle(11).circle(5).extrude(4).translate((0, 0, apex_z - 3)))
for k in range(N_RIBS):
    scaf = scaf.union(rotz(rib0, 360 / N_RIBS * k + 22.5))
scaf = scaf.cut(cyl(22.05, Z_S + 5, Z_S + 13)).cut(cyl(10, Z_S - 1, Z_S + 13))
scaf = scaf.cut(cyl(10, apex_z - 5, apex_z + 5))
for k in range(4):
    scaf = scaf.cut(cyl(INSERT_D, Z_S, Z_S + 4, *polar(50, 90 * k)))
add("led_scaffold_print", scaf, (0.5, 0.5, 0.55), "stl")
add("REF_608_bearing", cq.Workplane("XY").circle(11).circle(4).extrude(7).translate((0, 0, Z_S + 6)), REF)

ls = rotz(cq.Workplane("XY").rect(LS_SIZE, LS_SIZE).circle(LS_OPEN_D / 2).extrude(LS_T), 45)
add("REF_lazy_susan_6in", ls, (0.5, 0.5, 0.5))

# ============================== EXPORT ==============================
if __name__ == "__main__":
    asm = cq.Assembly(name="spectrum_lamp")
    for name, wp, col, kind in PARTS:
        asm.add(wp, name=name, color=cq.Color(*col))
        if kind == "stl":
            cq.exporters.export(wp, f"{OUT}/stl/{name}.stl", tolerance=0.03, angularTolerance=0.15)
        elif isinstance(kind, tuple) and kind[0] == "dxf":
            cq.exporters.export(wp.section(kind[1]), f"{OUT}/dxf/{name}.dxf")
    asm.export(f"{OUT}/spectrum_lamp_assembly.step")
    print("parts:", len(PARTS))
