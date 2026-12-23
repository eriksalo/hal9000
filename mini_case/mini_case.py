"""Parametric mini HAL 9000 case: shell, faceplate, grill, display holder, camera cradle, backplate, stand.

Panels, holder and backplate are modelled in print orientation: visible face
on the bed (z=0), +z toward the back of the case. The shell shares that frame but
prints flipped, back edge on the bed. X is across the width, Y runs up the length
(grill at the bottom, y=0).

Usage:
    python mini_case.py              # export STEP + STL to ./out
    python mini_case.py --dry-run    # print derived dimensions only
    python mini_case.py --scale 0.75
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import re
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

import cadquery as cq

log = logging.getLogger("mini_case")

# Full-size frame (Main Body full size hal9000.f3d), mm.
FULL_WIDTH = 116.0
FULL_LENGTH = 347.7
FULL_FACE_OPENING = 267.4
FULL_GRILL_OPENING = 64.7

# Waveshare ESP32-S3-Touch-AMOLED-1.75, measured from the vendor model and
# expressed relative to the display centre, seen from BEHIND, with the board
# rotated so USB-C points down toward the grill. z values are distances behind
# the front of the display glass.
GLASS_DIA = 48.96
STANDOFFS_XY: tuple[tuple[float, float], ...] = ((-14.70, 13.75), (-14.70, -13.75), (20.50, 0.0))
STANDOFF_END_Z = 10.4
HEADER_CUT = (-20.6, -17.0, -11.2, 11.2)  # x0, x1, y0, y1
CONNECTOR_CUTS = ((15.3, 20.8, -11.3, -2.3), (15.3, 20.8, 2.0, 11.0))
USB_NOTCH = (-7.5, 7.5, -40.0, -13.0)
MIC_XY: tuple[tuple[float, float], ...] = ((10.96, -17.5), (-11.74, -17.35))

# 2" clear dome: 50 mm hemisphere on a 56 x 1.5 mm flange.
DOME_FLANGE_DIA = 56.0
DOME_FLANGE_T = 1.5
DOME_DIA = 50.0


@dataclass(frozen=True)
class Params:
    scale: float = 0.70
    depth: float = 20.0  # speaker needs 19.4, display stack ~18.5; 0.70 x 25 would be 17.5
    trim: float = 2.5  # wall thickness as seen from the front
    ledge: float = 2.0  # walls thicken by this behind the panels; panels seat on the step
    recess: float = 1.0  # panels sit this far behind the shell front
    panel_t: float = 2.4
    fit: float = 0.2  # clearance per side between panels and shell

    tab_w: float = 10.0
    tab_t: float = 1.4
    tab_len: float = 8.0
    tab_bump: float = 0.6
    tab_bump_z: float = 6.0  # bump centre above the panel back

    eye_pos: float = 0.40  # eye centre, fraction of faceplate length from the grill end
    eye_keepout: float = 31.0  # radius around the eye kept clear on the faceplate front
    dome_hole_dia: float = 50.0  # through the faceplate; the dome pokes through from behind
    flange_pocket_dia: float = 56.4  # inside of the ring that locates the dome flange
    ring_wall: float = 1.6  # ring on the faceplate back, as tall as the flange is thick
    display_bore: float = 50.0  # holder bore for the 49 mm display glass
    holder_od: float = 55.6  # rim lands on the dome flange, inside the ring
    holder_preload: float = 0.2  # rim reaches the flange this much before the glass does
    holder_ear_w: float = 9.0
    holder_usb_z: float = 4.0  # USB plug notch starts this far behind the glass front
    post_radius: float = 31.0
    post_dia: float = 6.0
    pilot_dia: float = 1.7  # M2 self-tapping into plastic
    m2_clear: float = 2.4
    clamp_t: float = 2.0  # holder floor

    label_full_w: float = 93.0  # sticker on the full-size model; scaled with the case
    label_full_h: float = 18.0
    label_depth: float = 0.0  # 0 = solid face, sticker goes on the surface; >0 cuts a recess

    grill_hole: float = 1.8
    grill_pitch: float = 3.0
    grill_margin: float = 2.0

    # Speaker: body sits against the grill back, side tabs bolt to posts.
    mic_port_dia: float = 2.0
    mic_port_radius: float = 34.0  # from the eye centre; the ring on the back ends at 29.8
    # Camera: Seeed XIAO ESP32S3 Sense behind the faceplate, lens looking through a
    # small hole between the eye and the label. The camera head sits in a pocket
    # with the rest of the stack (expansion board, XIAO) behind it. A cradle caps the
    # back of the XIAO, grips its four corners and bolts to two posts at the middle
    # of the boards, which hang off-centre from the lens. A separate clip bolts
    # across the back of the camera head and holds the lens in its pocket. Sizes are from
    # Seeed's STEP model (ref/xiao_sense), not from a measured part: check them with
    # calipers before printing. The XIAO goes in with its USB-C end toward the label.
    cam_pos: float = 0.5  # lens centre, fraction of the way from the eye keep-out to the label
    cam_head: float = 8.0  # camera head, square
    cam_head_fit: float = 0.3  # clearance per side in the pocket
    cam_skin: float = 0.8  # faceplate left in front of the lens
    cam_aperture_dia: float = 5.5  # takes the 5.3 lens tip (0.3 long); the 6.3 barrel front stops against the skin
    cam_boss_h: float = 3.0  # locating walls behind the panel back; the 11 mm wide flex plate passes 1.5 behind them
    cam_boss_wall: float = 1.6
    cam_flex_w: float = 6.5  # slots in the boss for the flex, toward and away from the eye
    cam_stack_h: float = 13.7  # barrel front (seated on the skin) to the back of the XIAO
    cam_lens_up: float = 6.95  # lens above the middle of the XIAO, toward its USB-C end
    cam_lens_side: float = 0.64  # lens off the XIAO's long centreline, toward +x
    cam_post_spacing: float = 30.0  # cradle posts, either side of the 17.8 mm wide boards
    cam_board_l: float = 21.0  # XIAO, long edge up the faceplate
    cam_board_w: float = 17.8
    cam_board_fit: float = 0.4  # clearance per side between the board and the cradle corners
    cam_cradle_t: float = 1.2  # plate over the back of the XIAO; thin so it gives over a tall stack
    cam_cradle_wall: float = 1.6
    cam_cradle_grip: float = 3.0  # how far the corners reach forward past the back of the XIAO
    cam_cradle_corner: float = 4.5  # leg length of each corner; the edges between stay open for USB and wires
    cam_cradle_travel: float = 2.0  # the ear slots let the cradle sit this far up or down from nominal
    cam_cradle_vent: tuple[float, float] = (10.0, 12.0)  # window in the plate, across x up
    cam_screw_head: float = 1.3  # M2 pan head
    cam_head_back: float = 6.85  # barrel front to the back of the flex plate under the head
    cam_clip_preload: float = 0.2  # the clip seats this far before the flex plate does
    cam_clip_t: float = 1.6
    cam_clip_w: float = 4.4  # fits between the end of the expansion board and the USB-C shell
    cam_clip_spacing: float = 24.0  # clip screws, outside the 17.8 mm wide boards
    cam_clip_boss_dia: float = 5.0

    speaker_w: float = 28.0
    speaker_h: float = 31.0
    speaker_d: float = 16.0
    speaker_tab_t: float = 3.0  # tabs centred on the depth
    speaker_hole_offset: float = 5.0  # hole centre from the body side
    speaker_insert_dia: float = 4.0  # hole for an M2.5 heat-set insert (OD ~4.6, up to 5.7 long)
    speaker_post_dia: float = 8.0  # rib width
    speaker_rib_gap: float = 0.5  # rib front to grill back
    speaker_gap: float = 0.2  # speaker front to grill back

    # Backplate: caps the shell back, tabs snap into a second groove.
    back_t: float = 1.6
    vent_count: int = 5  # per end
    vent_len: float = 44.0
    vent_w: float = 2.0
    vent_pitch: float = 5.0
    vent_top: float = 12.0  # outermost slot centre in from the case end
    back_tab_z: float = 6.0  # groove centre, in from the shell's back edge
    usb_notch_w: float = 5.5  # cable slot in a side wall, closed by the backplate
    usb_notch_d: float = 5.0
    usb_notch_y: float = 12.0  # slot centre above the case bottom
    usb_side: int = -1  # -1 = right-hand side seen from the front, +1 = left

    # Stand: low tray the case bottom drops into, with a fin behind it.
    stand_lean: float = 15.0  # degrees the case leans back
    stand_recess: float = 2.0  # how deep the case sits in the pocket
    stand_fin_t: float = 4.0
    stand_fin_gap: float = 48.0  # open middle between the two fins, for the backplate vents
    stand_fit: float = 0.3
    stand_floor: float = 2.5
    stand_cheek: float = 3.0
    stand_fin_h: float = 36.0  # fin top, up the back of the case
    stand_front: float = 20.0  # reach in front of the case
    stand_back: float = 72.0  # reach behind the case front


@dataclass(frozen=True)
class Dims:
    width: float
    length: float
    panel_w: float  # front pocket width (between the 2.5 mm walls)
    grill_vis: float
    face_vis: float
    pocket_w: float  # cavity width behind the ledge
    grill_y0: float
    grill_y1: float
    face_y0: float
    face_y1: float
    groove_z: float
    glass_z: float  # display glass front, behind the faceplate front
    clamp_z: float  # holder floor (standoff ends), behind the faceplate front
    eye_y: float  # eye centre in faceplate coordinates
    cam_y: float  # camera lens centre in faceplate coordinates


def derive(p: Params) -> Dims:
    width = FULL_WIDTH * p.scale
    length = FULL_LENGTH * p.scale
    vis_total = length - 3 * p.trim
    grill_vis = vis_total * FULL_GRILL_OPENING / (FULL_GRILL_OPENING + FULL_FACE_OPENING)
    face_y0 = 2 * p.trim + grill_vis
    face_y1 = length - p.trim
    glass_z = p.panel_t + DOME_FLANGE_T  # dome flange sits on the faceplate back
    face_len = face_y1 - face_y0 - 2 * p.fit
    eye_y = face_len * p.eye_pos
    keepout_top = eye_y + p.eye_keepout
    label_bottom = face_len - label_margin(p, width - 2 * p.trim) - p.label_full_h * p.scale
    return Dims(
        width=width,
        length=length,
        panel_w=width - 2 * p.trim,
        grill_vis=grill_vis,
        face_vis=vis_total - grill_vis,
        pocket_w=width - 2 * (p.trim + p.ledge),
        grill_y0=p.trim,
        grill_y1=p.trim + grill_vis,
        face_y0=face_y0,
        face_y1=face_y1,
        groove_z=p.recess + p.panel_t + p.tab_bump_z,
        glass_z=glass_z,
        clamp_z=glass_z + holder_height(p),
        eye_y=eye_y,
        cam_y=keepout_top + (label_bottom - keepout_top) * p.cam_pos,
    )


def holder_height(p: Params) -> float:
    """Holder rim (on the dome flange) to its floor (on the board's standoff ends)."""
    return STANDOFF_END_Z + p.holder_preload


def label_margin(p: Params, panel_w: float) -> float:
    """Gap from the label recess to the faceplate top, the same as to each side."""
    return (panel_w - 2 * p.fit - p.label_full_w * p.scale) / 2


def box(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> cq.Workplane:
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def cyl(dia: float, x: float, y: float, z0: float, z1: float) -> cq.Workplane:
    return cq.Workplane("XY").circle(dia / 2).extrude(z1 - z0).translate((x, y, z0))


def v_prism(x_wall: float, outward: float, z_mid: float, half_h: float, y0: float, y1: float) -> cq.Workplane:
    """Triangular prism along Y: base on the plane x=x_wall, apex at x_wall+outward."""
    tri = [(x_wall, y0, z_mid - half_h), (x_wall + outward, y0, z_mid), (x_wall, y0, z_mid + half_h)]
    wire = cq.Wire.makePolygon([cq.Vector(*pt) for pt in tri], close=True)
    solid = cq.Solid.extrudeLinear(cq.Face.makeFromWires(wire), cq.Vector(0, y1 - y0, 0))
    return cq.Workplane(obj=solid)


def build_shell(p: Params, d: Dims) -> cq.Workplane:
    """Walls are `trim` thick at the front and step out by `ledge` behind the panels.

    Print back-face-down: the ledges then face up and nothing overhangs.
    """
    half_w = d.width / 2
    seat = p.recess + p.panel_t
    groove = p.tab_bump + 0.1
    shell = box(-half_w, half_w, 0, d.length, 0, p.depth)
    for y0, y1 in ((d.grill_y0, d.grill_y1), (d.face_y0, d.face_y1)):
        shell = shell.cut(box(-d.panel_w / 2, d.panel_w / 2, y0, y1, 0, seat))
        shell = shell.cut(box(-d.pocket_w / 2, d.pocket_w / 2, y0 + p.ledge, y1 - p.ledge, seat, p.depth))
        for side in (-1, 1):
            for z_mid in (d.groove_z, p.depth - p.back_tab_z):
                shell = shell.cut(
                    v_prism(side * d.pocket_w / 2, side * groove, z_mid, groove + 0.2, y0 + p.ledge, y1 - p.ledge)
                )
    thick = p.trim + p.ledge
    x_out, x_in = sorted((p.usb_side * half_w, p.usb_side * (half_w - thick)))
    notch_y0 = p.usb_notch_y - p.usb_notch_w / 2
    shell = shell.cut(box(x_out, x_in, notch_y0, notch_y0 + p.usb_notch_w, p.depth - p.usb_notch_d, p.depth))
    # wiring pass-through under the divider on the cable side, for USB and speaker leads
    pass_x = p.usb_side * 28.0
    shell = shell.cut(box(pass_x - 5.0, pass_x + 5.0, d.grill_y1 - p.ledge, d.face_y0 + p.ledge, p.depth - 6.0, p.depth))
    return shell.union(speaker_mounts(p, d))


def speaker_tab_front_z(p: Params) -> float:
    """Front face of the speaker tabs, behind the shell front."""
    return p.recess + p.panel_t + p.speaker_gap + (p.speaker_d - p.speaker_tab_t) / 2


def speaker_holes(p: Params, d: Dims) -> list[tuple[float, float]]:
    """Speaker screw centres in shell coordinates; speaker centred in the grill bay."""
    x = p.speaker_w / 2 + p.speaker_hole_offset
    y = (d.grill_y0 + d.grill_y1) / 2
    return [(-x, y), (x, y)]


def gusset(x0: float, x1: float, y_wall: float, toward: int, z0: float, z1: float) -> cq.Workplane:
    """45 degree wedge on a wall at y_wall, so the rib above it prints without support."""
    run = z1 - z0
    profile = [(y_wall, z0), (y_wall + toward * run, z0), (y_wall, z1)]
    return cq.Workplane("YZ").polyline(profile).close().extrude(x1 - x0).translate((x0, 0, 0))


def speaker_mounts(p: Params, d: Dims) -> cq.Workplane:
    """Two ribs in front of the speaker tabs, from the bottom wall up to the divider.

    The speaker drops in from the back and M2.5 screws go through its tabs into
    heat-set inserts in the ribs. Gussets at both ends leave a short bridge when
    the shell is printed back-edge-down.
    """
    z0 = p.recess + p.panel_t + p.speaker_rib_gap
    z1 = speaker_tab_front_z(p)
    y_lo, y_hi = p.trim + p.ledge, d.grill_y1 - p.ledge
    half = p.speaker_post_dia / 2
    mounts = cq.Workplane("XY")
    for x, y in speaker_holes(p, d):
        rib = box(x - half, x + half, y_lo - 0.5, y_hi + 0.5, z0, z1)
        rib = rib.union(gusset(x - half, x + half, y_lo - 0.5, 1, z1, p.depth))
        rib = rib.union(gusset(x - half, x + half, y_hi + 0.5, -1, z1, p.depth))
        mounts = mounts.add(rib.cut(cyl(p.speaker_insert_dia, x, y, z0, z1)))
    return mounts.combine()


def snap_tab(p: Params, x_edge: float, side: int, y_mid: float, z_base: float, bump_z: float) -> cq.Workplane:
    """Cantilever tab rising from z_base at the long edge; bump snaps into a shell groove."""
    x_in = x_edge - side * p.tab_t
    tab = box(min(x_in, x_edge), max(x_in, x_edge), y_mid - p.tab_w / 2, y_mid + p.tab_w / 2, z_base, z_base + p.tab_len)
    bump = v_prism(x_edge, side * p.tab_bump, z_base + bump_z, p.tab_bump + 0.4, y_mid - p.tab_w / 2, y_mid + p.tab_w / 2)
    return tab.union(bump)


def panel_blank(p: Params, d: Dims, length: float, tab_ys: list[float]) -> cq.Workplane:
    half_w = d.panel_w / 2 - p.fit
    panel = box(-half_w, half_w, 0, length, 0, p.panel_t)
    for y_mid in tab_ys:
        for side in (-1, 1):
            panel = panel.union(snap_tab(p, side * (d.pocket_w / 2 - p.fit), side, y_mid, p.panel_t, p.tab_bump_z))
    return panel


def post_positions(p: Params) -> list[tuple[float, float]]:
    return [(-p.post_radius, 0.0), (p.post_radius, 0.0), (0.0, p.post_radius)]


def mic_ports(p: Params) -> list[tuple[float, float]]:
    """Sound holes just outside the eye mount, on the ray from the eye centre through each mic.

    The mics sit under the glass, so the holes feed the cavity behind the faceplate.
    """
    ports = []
    for mx, my in MIC_XY:
        k = p.mic_port_radius / math.hypot(mx, my)
        ports.append((mx * k, my * k))
    return ports


def cam_post_top(p: Params) -> float:
    """Top of the cradle posts above the faceplate front: level with the back of the XIAO."""
    return p.cam_skin + p.cam_stack_h


def cam_board_centre(p: Params, d: Dims) -> tuple[float, float]:
    """Middle of the XIAO on the faceplate: below the lens, USB-C end toward the label."""
    return (-p.cam_lens_side, d.cam_y - p.cam_lens_up)


def cam_post_positions(p: Params, d: Dims) -> list[tuple[float, float]]:
    half = p.cam_post_spacing / 2
    bx, by = cam_board_centre(p, d)
    return [(bx - half, by), (bx + half, by)]


def cam_clip_seat(p: Params) -> float:
    """Top of the clip bosses above the faceplate front."""
    return p.cam_skin + p.cam_head_back - p.cam_clip_preload


def cam_clip_positions(p: Params, d: Dims) -> list[tuple[float, float]]:
    half = p.cam_clip_spacing / 2
    return [(-half, d.cam_y), (half, d.cam_y)]


def camera_mount(p: Params, d: Dims) -> cq.Workplane:
    """Boss that locates the camera head, and two posts for the cradle behind the boards."""
    outer = p.cam_head / 2 + p.cam_head_fit + p.cam_boss_wall
    mount = box(-outer, outer, d.cam_y - outer, d.cam_y + outer, p.panel_t, p.panel_t + p.cam_boss_h)
    for px, py in cam_post_positions(p, d):
        mount = mount.union(cyl(p.post_dia, px, py, p.panel_t, cam_post_top(p)))
    for px, py in cam_clip_positions(p, d):
        mount = mount.union(cyl(p.cam_clip_boss_dia, px, py, p.panel_t, cam_clip_seat(p)))
    return mount


def camera_cuts(p: Params, d: Dims) -> cq.Workplane:
    """Lens aperture, head pocket, flex slots and screw pilots."""
    inner = p.cam_head / 2 + p.cam_head_fit
    outer = inner + p.cam_boss_wall
    boss_top = p.panel_t + p.cam_boss_h
    aperture = cyl(p.cam_aperture_dia, 0, d.cam_y, 0, p.cam_skin)
    cuts = aperture.union(box(-inner, inner, d.cam_y - inner, d.cam_y + inner, p.cam_skin, boss_top))
    cuts = cuts.union(box(-p.cam_flex_w / 2, p.cam_flex_w / 2, d.cam_y - outer, d.cam_y + outer, p.panel_t, boss_top))
    top = cam_post_top(p)
    for px, py in cam_post_positions(p, d):
        cuts = cuts.union(cyl(p.pilot_dia, px, py, top - 8.0, top))
    for px, py in cam_clip_positions(p, d):
        cuts = cuts.union(cyl(p.pilot_dia, px, py, 1.0, cam_clip_seat(p)))
    return cuts


def build_camclip(p: Params) -> cq.Workplane:
    """Strap across the back of the camera head: 2x M2x6 self-tapping into the faceplate bosses.

    Flat, printed as drawn. It presses the flex plate under the head, and with it
    the lens barrel, into the faceplate pocket, independent of the board cradle.
    """
    length = p.cam_clip_spacing + p.cam_clip_boss_dia
    clip = cq.Workplane("XY").slot2D(length, p.cam_clip_boss_dia).extrude(p.cam_clip_t)
    waist = p.cam_clip_spacing / 2 - p.cam_clip_boss_dia / 2
    trim = (p.cam_clip_boss_dia - p.cam_clip_w) / 2
    for side in (-1, 1):
        y0, y1 = sorted((side * p.cam_clip_w / 2, side * (p.cam_clip_w / 2 + trim)))
        clip = clip.cut(box(-waist, waist, y0, y1, 0, p.cam_clip_t))
    for side in (-1, 1):
        clip = clip.cut(cyl(p.m2_clear, side * p.cam_clip_spacing / 2, 0, 0, p.cam_clip_t))
    return clip


def build_camcradle(p: Params) -> cq.Workplane:
    """Cap over the back of the XIAO: 2x M2x6 self-tapping into the faceplate posts.

    Printed plate-down. The plate presses the stack, and with it the lens, toward
    the faceplate; four corner legs stop the boards sliding or turning. The ears
    are slotted up-down for tolerance.
    """
    t = p.cam_cradle_t
    in_x, in_y = p.cam_board_w / 2 + p.cam_board_fit, p.cam_board_l / 2 + p.cam_board_fit
    out_x, out_y = in_x + p.cam_cradle_wall, in_y + p.cam_cradle_wall
    half_post = p.cam_post_spacing / 2
    slot_half = p.cam_cradle_travel + p.m2_clear / 2
    ear_x, ear_y = half_post + 4.0, slot_half + 2.0
    cradle = box(-out_x, out_x, -out_y, out_y, 0, t).union(box(-ear_x, ear_x, -ear_y, ear_y, 0, t))
    cradle = cradle.edges("|Z").fillet(1.5)
    top = t + p.cam_cradle_grip
    legs = box(-out_x, out_x, -out_y, out_y, t, top).cut(box(-in_x, in_x, -in_y, in_y, t, top))
    c = p.cam_cradle_corner
    legs = legs.cut(box(-out_x + c, out_x - c, -out_y, out_y, t, top))
    legs = legs.cut(box(-out_x, out_x, -out_y + c, out_y - c, t, top))
    cradle = cradle.union(legs)
    vent_x, vent_y = p.cam_cradle_vent
    cradle = cradle.cut(box(-vent_x / 2, vent_x / 2, -vent_y / 2, vent_y / 2, 0, t))
    for side in (-1, 1):
        slot = cq.Workplane("XY").slot2D(2 * slot_half, p.m2_clear, 90).extrude(t).translate((side * half_post, 0, 0))
        cradle = cradle.cut(slot)
    return cradle


def build_faceplate(p: Params, d: Dims) -> cq.Workplane:
    length = d.face_y1 - d.face_y0 - 2 * p.fit
    ey = d.eye_y
    plate = panel_blank(p, d, length, [15.0, length * 0.72, length - 20.0])
    ring_top = p.panel_t + DOME_FLANGE_T
    plate = plate.union(cyl(p.flange_pocket_dia + 2 * p.ring_wall, 0, ey, p.panel_t, ring_top))
    post_top = d.clamp_z - 0.3  # the holder's rim meets the flange before its ears meet the posts
    for px, py in post_positions(p):
        plate = plate.union(cyl(p.post_dia, px, ey + py, p.panel_t, post_top))
    plate = plate.cut(cyl(p.dome_hole_dia, 0, ey, 0, p.panel_t))
    plate = plate.cut(cyl(p.flange_pocket_dia, 0, ey, p.panel_t, ring_top))
    for px, py in post_positions(p):
        plate = plate.cut(cyl(p.pilot_dia, px, ey + py, post_top - 8.0, post_top))
    for mx, my in mic_ports(p):
        plate = plate.cut(cyl(p.mic_port_dia, mx, ey + my, 0, p.panel_t))
    plate = plate.union(camera_mount(p, d)).cut(camera_cuts(p, d))
    label_w, label_h = p.label_full_w * p.scale, p.label_full_h * p.scale
    margin = label_margin(p, d.panel_w)
    label_y1 = length - margin
    if p.label_depth > 0:
        plate = plate.cut(box(-label_w / 2, label_w / 2, label_y1 - label_h, label_y1, 0, p.label_depth))
    return plate


def grill_window(p: Params, d: Dims, length: float) -> tuple[float, float]:
    """Y extent of the perforated area in grill-panel coordinates (clear of the ledge)."""
    inset = p.ledge + p.grill_margin
    return inset, length - inset


def grill_points(p: Params, d: Dims, length: float) -> list[tuple[float, float]]:
    half_x = d.panel_w / 2 - p.ledge - p.grill_margin
    y0, y1 = grill_window(p, d, length)
    row_h = p.grill_pitch * math.sin(math.radians(60))
    rows = int((y1 - y0) // row_h) + 1
    y_start = (y0 + y1) / 2 - (rows - 1) * row_h / 2
    points: list[tuple[float, float]] = []
    for row in range(rows):
        offset = p.grill_pitch / 2 if row % 2 else 0.0
        cols = int((half_x - offset) // p.grill_pitch)
        for col in range(-cols - (1 if offset else 0), cols + 1):
            points.append((col * p.grill_pitch + offset, y_start + row * row_h))
    return points


def build_grill(p: Params, d: Dims) -> cq.Workplane:
    length = d.grill_y1 - d.grill_y0 - 2 * p.fit
    grill = panel_blank(p, d, length, [length / 2])
    holes = cq.Workplane("XY").pushPoints(grill_points(p, d, length)).circle(p.grill_hole / 2).extrude(p.panel_t)
    return grill.cut(holes)


def build_holder(p: Params) -> cq.Workplane:
    """Cylinder around the display. Frame: z=0 at the rim (on the dome flange), +z rearward.

    The display drops into the bore and screws to the floor by its three M2
    standoffs; three ears screw to the faceplate posts. Prints flipped, floor down.
    """
    height = holder_height(p)
    back = height + p.clamp_t
    ear_reach = p.post_radius + p.holder_ear_w / 2
    holder = cyl(p.holder_od, 0, 0, 0, back)
    for px, py in post_positions(p):
        ear = box(-p.holder_ear_w / 2, p.holder_ear_w / 2, 0, ear_reach, height, back)
        ear = ear.rotate((0, 0, 0), (0, 0, 1), math.degrees(math.atan2(-px, py)))
        holder = holder.union(ear.intersect(cyl(2 * ear_reach, 0, 0, height, back)))
    holder = holder.cut(cyl(p.display_bore, 0, 0, 0, height))
    for x0, x1, y0, y1 in (HEADER_CUT, *CONNECTOR_CUTS):
        holder = holder.cut(box(x0, x1, y0, y1, height, back))
    usb_x0, usb_x1, usb_y0, usb_y1 = USB_NOTCH
    holder = holder.cut(box(usb_x0, usb_x1, usb_y0, usb_y1, p.holder_usb_z + p.holder_preload, back))
    for x, y in (*STANDOFFS_XY, *post_positions(p)):
        holder = holder.cut(cyl(p.m2_clear, x, y, height, back))
    for x, y in MIC_XY:
        holder = holder.cut(cyl(3.0, x, y, height, back))
    return holder


def build_backplate(p: Params, d: Dims) -> cq.Workplane:
    """Cap over the shell back. Printed outer face down; tabs and end keys point into the shell."""
    plate = box(-d.width / 2, d.width / 2, 0, d.length, 0, p.back_t)
    half_w = d.pocket_w / 2 - p.fit
    for frac in (0.12, 0.37, 0.63, 0.88):
        for side in (-1, 1):
            plate = plate.union(snap_tab(p, side * half_w, side, d.length * frac, p.back_t, p.back_tab_z))
    thick = p.trim + p.ledge
    for y0 in (thick + p.fit, d.length - thick - p.fit - p.tab_t):
        plate = plate.union(box(-8.0, 8.0, y0, y0 + p.tab_t, p.back_t, p.back_t + 4.0))
    return plate.cut(back_vents(p, d))


def back_vents(p: Params, d: Dims) -> cq.Workplane:
    """Horizontal slots near the top and bottom of the backplate: cool air in low, warm air out high."""
    offsets = [p.vent_top + index * p.vent_pitch for index in range(p.vent_count)]
    centres = [(0.0, y) for offset in offsets for y in (offset, d.length - offset)]
    return cq.Workplane("XY").pushPoints(centres).slot2D(p.vent_len, p.vent_w).extrude(p.back_t)


def stand_point(p: Params, u: float, v: float) -> tuple[float, float]:
    """Case frame (u back from the case front, v up the case) to the stand's (y, z)."""
    lean = math.radians(p.stand_lean)
    return (u * math.cos(lean) + v * math.sin(lean), stand_seat_z(p) - u * math.sin(lean) + v * math.cos(lean))


def build_stand(p: Params, d: Dims) -> cq.Workplane:
    """Table stand. Frame: X across, Y front(-) to back(+), Z up from the table.

    The case (with backplate) sits `stand_recess` deep in a tilted pocket and leans
    on two fins behind it. The fins leave the middle open for the backplate vents,
    and the rim stays below the side cable slot.
    """
    case_t = p.depth + p.back_t
    u_back = case_t + p.stand_fit
    half_w = d.width / 2 + p.stand_fit + p.stand_cheek
    rim_back = stand_point(p, u_back, p.stand_recess)
    profile = [
        (-p.stand_front, 0.0),
        (-p.stand_front, p.stand_floor),
        stand_point(p, -p.stand_fit - p.stand_cheek, p.stand_recess),
        rim_back,
        stand_point(p, u_back, p.stand_fin_h),
        stand_point(p, u_back + p.stand_fin_t, p.stand_fin_h),
        (p.stand_back, p.stand_floor),
        (p.stand_back, 0.0),
    ]
    body = cq.Workplane("YZ").polyline(profile).close().extrude(half_w, both=True).edges("|Z").fillet(4.0)
    pocket = box(-d.width / 2 - p.stand_fit, d.width / 2 + p.stand_fit, -p.stand_fit, u_back, 0, 300.0)
    pocket = pocket.rotate((0, 0, 0), (1, 0, 0), -p.stand_lean).translate((0, 0, stand_seat_z(p)))
    half_gap = p.stand_fin_gap / 2
    vent_gap = box(-half_gap, half_gap, rim_back[0], p.stand_back + 1.0, p.stand_floor, 300.0)
    return body.cut(pocket).cut(vent_gap)


def stand_seat_z(p: Params) -> float:
    """Height of the case's front-bottom edge above the table."""
    return p.stand_floor + (p.depth + p.back_t + p.stand_fit) * math.sin(math.radians(p.stand_lean))


def build_assembly(p: Params, d: Dims, parts: dict[str, cq.Workplane]) -> dict[str, cq.Workplane]:
    """Parts placed in shell coordinates (front at z=0) for preview renders."""
    face_origin = (0, d.face_y0 + p.fit, p.recess)
    eye = (0, face_origin[1] + d.eye_y, 0)
    return {
        "stand": parts["stand"],
        "shell": parts["shell"],
        "faceplate": parts["faceplate"].translate(face_origin),
        "grill": parts["grill"].translate((0, d.grill_y0 + p.fit, p.recess)),
        "holder": parts["holder"].translate((eye[0], eye[1], p.recess + d.glass_z)),
        # plate behind the XIAO, corner legs pointing forward
        "camcradle": parts["camcradle"]
        .rotate((0, 0, 0), (0, 1, 0), 180)
        .translate((-p.cam_lens_side, face_origin[1] + d.cam_y - p.cam_lens_up, p.recess + cam_post_top(p) + p.cam_cradle_t)),
        "camclip": parts["camclip"].translate((0, face_origin[1] + d.cam_y, p.recess + cam_clip_seat(p))),
        "backplate": parts["backplate"].rotate((0, 0, 0), (0, 1, 0), 180).translate((0, 0, p.depth + p.back_t)),
    }


def report(p: Params, d: Dims) -> None:
    log.info(f"shell      {d.width:.1f} x {d.length:.1f} x {p.depth:.1f} mm, walls {p.trim:.1f} front / {p.trim + p.ledge:.1f} back")
    log.info(f"faceplate  {d.panel_w - 2 * p.fit:.1f} x {d.face_y1 - d.face_y0 - 2 * p.fit:.1f}, sunk {p.recess:.1f}")
    label_w = p.label_full_w * p.scale
    log.info(f"label      {label_w:.1f} x {p.label_full_h * p.scale:.1f} {'recess' if p.label_depth > 0 else 'area (no recess)'}, {(d.panel_w - 2 * p.fit - label_w) / 2:.2f} from top and sides")
    log.info(f"grill      {d.panel_w - 2 * p.fit:.1f} x {d.grill_y1 - d.grill_y0 - 2 * p.fit:.1f}, sunk {p.recess:.1f}")
    stack = p.recess + d.clamp_z + p.clamp_t
    log.info(f"eye stack  holder back {stack:.1f} mm behind shell front (depth {p.depth:.1f})")
    if stack + 1.6 > p.depth:
        log.warning("holder screw heads will stand proud of the shell back; increase --depth")
    cam_back = p.recess + cam_post_top(p) + p.cam_cradle_t + p.cam_screw_head
    log.info(f"camera     lens {d.cam_y:.1f} up the faceplate ({d.cam_y - d.eye_y:.1f} above the eye), screw heads {cam_back:.1f} mm behind shell front")
    if cam_back > p.depth:
        log.warning("camera cradle screws will touch the backplate; reduce cam_stack_h or increase --depth")
    speaker_back = p.recess + p.panel_t + p.speaker_gap + p.speaker_d
    rib_z0, rib_z1 = p.recess + p.panel_t + p.speaker_rib_gap, speaker_tab_front_z(p)
    log.info(f"speaker    back {speaker_back:.1f} mm behind shell front, ribs z {rib_z0:.1f}..{rib_z1:.1f} ({rib_z1 - rib_z0:.1f} thick)")
    if speaker_back > p.depth:
        log.warning("speaker will stand proud of the shell back; increase --depth")


PART_PREFIX = "Hal9000 mini - "


def name_step_product(step_path: Path, label: str) -> None:
    """OpenCascade writes a generic product name; CAD tools show this as the part name."""
    text = step_path.read_text(encoding="utf-8")
    text, count = re.subn(r"PRODUCT\('[^']*',\s*'[^']*'", f"PRODUCT('{label}','{label}'", text)
    if count != 1:
        raise ValueError(f"{step_path}: expected one PRODUCT entity, found {count}")
    step_path.write_text(text, encoding="utf-8")


def export(parts: dict[str, cq.Workplane], out_dir: Path) -> None:
    """Write STEP + STL per part; the label is both the file name and the STEP product name."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, part in parts.items():
        label = f"{PART_PREFIX}{name}"
        step_path = out_dir / f"{label}.step"
        cq.exporters.export(part, str(step_path))
        name_step_product(step_path, label)
        cq.exporters.export(part, str(out_dir / f"{label}.stl"))
        log.info(f"wrote {out_dir / label}.step/.stl")


PLATE_PITCH = 256.0 * 1.2  # Bambu Studio's spacing between plate origins

# name -> (plate, bed x, bed y of the part centre, rotation about Z). Plate 0 is the
# silver print plus the hidden holder parts, plate 1 the black panels. x < 18 at the
# front is the P1S purge exclusion zone.
BED_LAYOUT: dict[str, tuple[int, float, float, float]] = {
    "shell": (0, 66.0, 128.0, 0.0),
    "stand": (0, 160.0, 60.0, 0.0),
    "holder": (0, 150.0, 150.0, 0.0),
    "camcradle": (0, 215.0, 140.0, 90.0),
    "camclip": (0, 215.0, 95.0, 90.0),
    "backplate": (1, 66.0, 128.0, 0.0),
    "faceplate": (1, 150.0, 128.0, 0.0),
    "grill": (1, 217.0, 128.0, 90.0),
}


def print_oriented(p: Params, parts: dict[str, cq.Workplane]) -> dict[str, cq.Workplane]:
    """Parts as they sit on the bed. The shell (back edge down) and holder (floor down) are flipped."""
    oriented = dict(parts)
    holder_top = holder_height(p) + p.clamp_t
    oriented["holder"] = parts["holder"].rotate((0, 0, 0), (0, 1, 0), 180).translate((0, 0, holder_top))
    oriented["shell"] = parts["shell"].rotate((0, 0, 0), (0, 1, 0), 180).translate((0, 0, p.depth))
    return oriented


def place_on_bed(name: str, part: cq.Workplane) -> cq.Workplane:
    plate, bed_x, bed_y, turn = BED_LAYOUT[name]
    part = part.rotate((0, 0, 0), (0, 0, 1), turn)
    bb = part.val().BoundingBox()
    centre_x, centre_y = (bb.xmin + bb.xmax) / 2, (bb.ymin + bb.ymax) / 2
    return part.translate((plate * PLATE_PITCH + bed_x - centre_x, bed_y - centre_y, -bb.zmin))


def export_print_stls(p: Params, parts: dict[str, cq.Workplane], out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, part in print_oriented(p, parts).items():
        path = out_dir / f"{PART_PREFIX}{name}.stl"
        cq.exporters.export(place_on_bed(name, part), str(path))
        paths.append(path)
    return paths


def resolved_preset(preset: Path, out_dir: Path) -> Path:
    """Flatten a Bambu system preset's `inherits` chain; the CLI does not resolve it itself."""
    chain = [json.loads(preset.read_text(encoding="utf-8"))]
    while chain[-1].get("inherits"):
        parent = preset.parent / f"{chain[-1]['inherits']}.json"
        if not parent.exists():
            raise FileNotFoundError(f"Bambu Studio preset missing: {parent}")
        chain.append(json.loads(parent.read_text(encoding="utf-8")))
    merged: dict[str, object] = {}
    for layer in reversed(chain):
        merged.update(layer)
    merged["inherits"] = ""
    flat = out_dir / preset.name
    flat.write_text(json.dumps(merged, indent=1), encoding="utf-8")
    return flat


def export_3mf(stl_paths: list[Path], target: Path, studio: Path) -> None:
    """Bambu Studio project for the P1S: parts in print orientation, laid out per BED_LAYOUT."""
    if not studio.exists():
        raise FileNotFoundError(f"Bambu Studio not found at {studio}; pass --bambu-studio")
    profiles = studio.parent / "resources" / "profiles" / "BBL"
    preset_dir = stl_paths[0].parent
    machine = resolved_preset(profiles / "machine" / "Bambu Lab P1S 0.4 nozzle.json", preset_dir)
    process = resolved_preset(profiles / "process" / "0.20mm Standard @BBL X1C.json", preset_dir)
    filament = resolved_preset(profiles / "filament" / "Bambu PLA Basic @BBL X1C.json", preset_dir)
    command = [
        str(studio), "--load-settings", f"{machine};{process}", "--load-filaments", str(filament),
        "--arrange", "0", "--orient", "0", "--export-3mf", str(target), *map(str, stl_paths),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=300, cwd=preset_dir)
    if result.returncode != 0 or not target.exists():
        raise RuntimeError(f"Bambu Studio exited {result.returncode}: {result.stdout[-2000:]} {result.stderr[-2000:]}")
    assign_plates(target)
    log.info(f"wrote {target}")


PLATE_XML = """  <plate>
    <metadata key="plater_id" value="{number}"/>
    <metadata key="plater_name" value="{title}"/>
    <metadata key="locked" value="false"/>
{instances}  </plate>
"""
INSTANCE_XML = """    <model_instance>
      <metadata key="object_id" value="{object_id}"/>
      <metadata key="instance_id" value="0"/>
      <metadata key="identify_id" value="{identify_id}"/>
    </model_instance>
"""
PLATE_TITLES = ("silver + holder parts", "black panels")


def assign_plates(project: Path) -> None:
    """The CLI keeps our positions but lists no objects per plate; write the plate table."""
    config_name = "Metadata/model_settings.config"
    with zipfile.ZipFile(project) as archive:
        entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
    config = next(data for info, data in entries if info.filename == config_name).decode("utf-8")
    object_ids = dict(
        (name.removeprefix(PART_PREFIX).removesuffix(".stl"), object_id)
        for object_id, name in re.findall(r'<object id="(\d+)">\s*<metadata key="name" value="([^"]+)"', config)
    )
    missing = set(BED_LAYOUT) - set(object_ids)
    if missing:
        raise ValueError(f"{project}: parts missing from the project: {sorted(missing)}")
    plates = ""
    for plate, title in enumerate(PLATE_TITLES):
        names = [name for name, layout in BED_LAYOUT.items() if layout[0] == plate]
        instances = "".join(
            INSTANCE_XML.format(object_id=object_ids[name], identify_id=100 * (plate + 1) + index)
            for index, name in enumerate(names)
        )
        plates += PLATE_XML.format(number=plate + 1, title=title, instances=instances)
    config, count = re.subn(r"  <plate>.*</plate>\n", lambda _: plates, config, flags=re.S)
    if count != 1:
        raise ValueError(f"{project}: no plate table found in {config_name}")
    with zipfile.ZipFile(project, "w", zipfile.ZIP_DEFLATED) as archive:
        for info, data in entries:
            if info.filename.startswith("Metadata/") and info.filename.endswith(".png"):
                continue  # stale single-plate thumbnails
            archive.writestr(info.filename, config.encode("utf-8") if info.filename == config_name else data)


def export_preview(parts: dict[str, cq.Workplane], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, part in parts.items():
        cq.exporters.export(part, str(out_dir / f"{name}_placed.stl"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scale", type=float, default=Params.scale)
    parser.add_argument("--depth", type=float, default=Params.depth)
    parser.add_argument("--out", type=Path, default=Path(__file__).parent / "out")
    parser.add_argument("--3mf", dest="make_3mf", action="store_true", help="also write a Bambu Studio P1S project")
    parser.add_argument("--bambu-studio", type=Path, default=Path("C:/Program Files/Bambu Studio/bambu-studio.exe"))
    parser.add_argument("--dry-run", action="store_true", help="print dimensions, write nothing")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    p = Params(scale=args.scale, depth=args.depth)
    d = derive(p)
    report(p, d)
    if args.dry_run:
        return
    parts = {
        "shell": build_shell(p, d),
        "faceplate": build_faceplate(p, d),
        "grill": build_grill(p, d),
        "holder": build_holder(p),
        "camcradle": build_camcradle(p),
        "camclip": build_camclip(p),
        "backplate": build_backplate(p, d),
        "stand": build_stand(p, d),
    }
    export(parts, args.out)
    export_preview(build_assembly(p, d, parts), args.out / "preview")
    if args.make_3mf:
        stl_paths = export_print_stls(p, parts, args.out / "preview" / "print")
        export_3mf(stl_paths, args.out / "Hal9000 mini.3mf", args.bambu_studio)


if __name__ == "__main__":
    main()
