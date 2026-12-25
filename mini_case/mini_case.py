"""Parametric mini HAL 9000 case: shell, faceplate, eye ring, grill, display holder, camera clip and strap, backplate, stand.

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
from collections import Counter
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
# expressed relative to the display centre, seen from BEHIND, with USB-C at -y.
# This is the holder's own frame; in the case the holder is turned half a turn so
# USB-C points up, away from the grill (see eye_to_face). z values are distances behind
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
    depth: float = 23.0  # the tilted camera needs 22.5, speaker 19.6, display stack ~18.5; 0.70 x 25 would be 17.5
    trim: float = 2.5  # wall thickness as seen from the front
    ledge: float = 2.0  # walls thicken by this behind the panels; panels seat on the step
    recess: float = 1.0  # panels sit this far behind the shell front
    panel_t: float = 2.4
    fit: float = 0.2  # clearance per side between panels and shell

    # Snap tabs taper from root to tip and are long for their bump: a thicker tab of the same
    # length would only crack sooner when it bends over the ledge.
    tab_w: float = 14.0
    tab_t: float = 2.0  # at the root
    tab_tip_t: float = 1.1
    tab_root: float = 1.0  # 45 degree wedge inside the root
    tab_len: float = 9.5
    tab_bump: float = 0.6
    tab_bump_z: float = 7.5  # bump centre above the panel back

    # Film prop: lens ring 96.4 mm across, its lower edge 98.4 mm above the bottom of the
    # 346 mm frame, black plate 265 mm tall -> lens centre 0.26 of the way up the plate.
    eye_pos: float = 0.26  # eye centre, fraction of faceplate length from the grill end
    eye_keepout: float = 31.0  # radius around the eye kept clear on the faceplate front
    dome_hole_dia: float = 50.0  # through the faceplate; the dome pokes through from behind
    flange_pocket_dia: float = 56.4  # inside of the ring that locates the dome flange
    ring_wall: float = 1.6  # ring on the faceplate back, as tall as the flange is thick
    # Silver ring on the faceplate front, close around the dome; it hides the edge of the dome hole.
    dome_front_dia: float = 49.0  # dome where it leaves the faceplate, measured by the owner
    eye_ring_fit: float = 0.2  # gap per side between ring and dome
    eye_ring_w: float = 3.0
    eye_ring_t: float = 2.5  # stands this far proud of the faceplate, 1.5 proud of the shell
    eye_ring_chamfer: float = 0.6
    display_bore: float = 50.0  # holder bore for the 49 mm display glass
    holder_od: float = 55.6  # rim lands on the dome flange, inside the ring
    holder_preload: float = 0.2  # rim reaches the flange this much before the glass does
    holder_ear_w: float = 9.0
    holder_usb_z: float = 4.0  # USB plug notch starts this far behind the glass front
    post_radius: float = 31.0
    # Holder frame, degrees from +x. Kept off the horizontal so a 6 mm cable passes between
    # the holder and either side wall, and off the USB-C side (270).
    post_angles: tuple[float, ...] = (90.0, 220.0, 320.0)
    post_dia: float = 8.0  # screw posts; the holder's are trimmed to clear its cylinder
    post_flare: float = 1.5  # posts and clip bosses widen by this much radius at the root, at 45 degrees
    post_flare_h: float = 1.0  # straight part of the flare above the faceplate back
    pilot_dia: float = 1.7  # M2 self-tapping into plastic
    m2_clear: float = 2.4
    clamp_t: float = 2.0  # holder floor

    label_full_w: float = 93.0  # sticker on the full-size model; scaled with the case
    label_full_h: float = 18.0
    label_depth: float = 0.0  # 0 = solid face, sticker goes on the surface; >0 cuts a recess

    # White inlay, flush in the faceplate front, that shows through a sticker on clear stock. Toner on
    # clear film is see-through, so the inlay is the label you see; the sticker overlaps it all round
    # and its overlap, blue on black, looks black.
    label_inlay_t: float = 0.8  # four 0.2 layers
    label_overlap: tuple[float, float] = (1.0, 0.5)  # clear sticker past the inlay, per side: across, up; 0, 0 for a white sticker
    # Jig that places the label: drops into the shell's top corners, on the faceplate.
    jig_t: float = 2.0  # half sits in the recess, half stands proud
    jig_bar: float = 10.0  # bar below the label; ends above the camera hole
    jig_fit: float = 0.2  # clearance per side to the shell
    jig_window_fit: float = 0.3  # clearance per side around the label
    jig_chamfer: float = 0.25  # bed-side outer edges, against elephant's foot
    jig_lead_in: float = 0.6  # top edges of the window; its bottom edge stays sharp to guide the thin sticker
    jig_grip: tuple[float, float, float] = (24.0, 3.0, 8.0)  # width, thickness, height

    grill_hole: float = 1.8
    grill_pitch: float = 3.0
    grill_margin: float = 2.0

    # Speaker: body sits against the grill back, side tabs bolt to posts.
    mic_port_dia: float = 2.0
    mic_port_radius: float = 36.0  # from the eye centre; clear of the silver ring
    # Camera: Seeed XIAO ESP32S3 Sense behind the faceplate, looking through a small
    # hole between the eye and the label, tilted to look up. The whole stack tilts
    # with the lens: camera head in a stepped pocket, expansion board and XIAO behind
    # it, USB-C end DOWN toward the eye. A clip bolts across the back of the camera
    # head; a strap bolts across the back of the XIAO just above it. Sizes are from
    # Seeed's STEP model (ref/xiao_sense), not from a measured part: check them with
    # calipers before printing. Camera-local frame: x across, v up the board, w back
    # along the lens axis from the front of the lens barrel.
    cam_pos: float = 0.72  # lens centre, fraction of the way from the eye keep-out to the label
    cam_tilt: float = 20.0  # degrees the lens looks up; sets the depth: the XIAO's top corner ends 0.4 mm off the backplate
    cam_skin: float = 2.7  # barrel front sits this far behind the faceplate front; set back so the USB-C plug clears the faceplate
    cam_aperture_dia: float = 5.5  # takes the 5.3 lens tip; the barrel front stops on the step around it
    cam_aperture_flare: float = 0.35  # the hole widens toward the front by this much radius per mm, to keep the view clear
    cam_barrel_dia: float = 6.6  # bore for the 6.3 barrel
    cam_barrel_len: float = 1.5
    cam_collar_dia: float = 8.4  # bore for the 7.9 collar behind the barrel
    cam_body_front: float = 3.2  # the 8 mm square body starts 3.4 behind the barrel front
    cam_head: float = 8.0  # camera head, square
    cam_head_fit: float = 0.3  # clearance per side in the pocket
    cam_boss_top: float = 5.6  # pocket walls end here; the flex plate behind the head starts at 6.1
    cam_boss_wall: float = 1.6
    cam_flex_relief: float = 5.0  # the wall on the USB-C side stops here, under the wide end of the flex plate
    cam_fold_w: float = 6.8  # notch in the opposite wall for the flex fold, which starts 4.95 back
    cam_fold_relief: float = 4.6
    cam_head_back: float = 6.85  # barrel front to the back of the flex plate under the head
    cam_stack_h: float = 13.7  # barrel front to the back of the XIAO
    cam_lens_up: float = 6.95  # lens off the middle of the XIAO, toward its USB-C end
    cam_lens_side: float = 0.64  # middle of the XIAO off the lens, toward +x
    cam_board_w: float = 17.8
    cam_board_fit: float = 0.4  # clearance per side between the board and the strap lips
    cam_clip_preload: float = 0.2  # the clip seats this far before the flex plate does
    cam_clip_drop: float = 2.5  # bosses this much shorter than Seeed's model says, to take up the play behind the lens
    cam_clip_t: float = 1.6
    cam_clip_screw: float = 8.0  # M2 screw length; bolsters on the clip ends take up what the bosses cannot
    cam_clip_bite: float = 4.4  # screw length in the boss; the pilot is 5.5 deep
    cam_clip_w: float = 4.4  # fits between the end of the expansion board and the USB-C shell
    cam_clip_spacing: float = 24.0  # clip screws, outside the 17.8 mm wide boards
    cam_clip_boss_dia: float = 7.0
    cam_clip_end_dia: float = 5.0  # rounded ends of the clip, between the strap posts
    cam_clip_gap: float = 0.3  # clearance around the clip where it crosses the pocket walls
    cam_strap_up: float = 5.0  # strap centre above the lens, up the board
    cam_strap_spacing: float = 33.0  # strap screws; the posts clear the clip ends and the strap lips
    cam_strap_w: float = 6.0
    cam_strap_t: float = 1.6
    cam_strap_lip: float = 2.0  # lips reach this far forward over the XIAO's side edges
    cam_strap_lip_t: float = 1.2
    cam_screw_head: float = 1.3  # M2 pan head
    cam_plug: tuple[float, float, float] = (15.0, 8.5, 40.0)  # relief for the USB-C plug: width, from, to below the lens
    cam_plug_w: float = 7.3  # front of the plug, behind the barrel front
    cam_plug_skin: float = 1.0  # faceplate left in front of the plug relief

    speaker_w: float = 28.0
    speaker_h: float = 31.0
    speaker_d: float = 16.0
    speaker_tab_t: float = 3.0  # tabs centred on the depth
    speaker_hole_offset: float = 5.0  # hole centre from the body side
    speaker_insert_dia: float = 4.0  # hole for an M2.5 heat-set insert (OD ~4.6, up to 5.7 long)
    speaker_rib_in: float = 4.3  # rib edge from the screw, on the speaker side
    speaker_rib_out: float = 6.0  # and on the wall side
    speaker_rib_gap: float = 0.5  # rib front to grill back
    speaker_gap: float = 0.2  # speaker front to grill back

    # Two M3 socket head bolts come up through the stand into heat-set inserts in the shell's
    # bottom wall, at the speaker ribs, where the wall, rib and gusset are one thick block.
    base_bolt_x: float = 19.0
    base_bolt_z: float = 11.0  # behind the shell front
    base_insert_dia: float = 4.0  # hole for an M3 heat-set insert (OD 4.6 to 5, up to 5.7 long)
    base_insert_depth: float = 10.0  # deeper than the insert, so an M3x12 still does not bottom out
    base_bolt_clear: float = 3.4
    base_head_dia: float = 6.2  # recess for the 5.5 x 3.0 head
    base_head_depth: float = 3.4

    # Backplate: caps the shell back, tabs snap into a second groove.
    back_t: float = 1.6
    vent_count: int = 5  # per end
    vent_len: float = 44.0
    vent_w: float = 2.0
    vent_pitch: float = 5.0
    vent_top: float = 12.0  # outermost slot centre in from the case end
    back_tab_z: float = 7.5  # groove centre, in from the shell's back edge
    usb_notch_w: float = 12.5  # cable slot in a side wall, closed by the backplate; two 6 mm cables side by side
    usb_notch_d: float = 6.2
    pass_w: float = 13.0  # wiring pass-through under the divider, against the cable-side wall
    pass_d: float = 6.5
    usb_notch_y: float = 12.0  # slot centre above the case bottom
    usb_side: int = -1  # -1 = right-hand side seen from the front, +1 = left

    # Stand: a solid flat base. The case sits upright in a shallow pocket and two bolts from below hold it.
    # Print it solid (100% infill): its weight is what keeps the case from tipping.
    stand_w: float = 110.0
    stand_l: float = 110.0  # front to back, centred on the case's own weight
    stand_mid: float = 13.0  # base centre behind the case front, under the combined weight
    stand_t: float = 8.0  # leaves 2.6 mm between the bolt heads and the case
    stand_corner: float = 12.0  # base corner radius
    stand_bevel: float = 2.0
    stand_recess: float = 2.0  # how deep the case bottom sits in the base, below the grill
    stand_fit: float = 0.3  # clearance per side across the case
    stand_fit_depth: float = 0.2  # clearance per side front to back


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
    pass_x0, pass_x1 = sorted((p.usb_side * d.pocket_w / 2, p.usb_side * (d.pocket_w / 2 - p.pass_w)))
    shell = shell.cut(box(pass_x0, pass_x1, d.grill_y1 - p.ledge, d.face_y0 + p.ledge, p.depth - p.pass_d, p.depth))
    shell = shell.union(speaker_mounts(p, d))
    for x, z in base_bolts(p):
        insert = cq.Workplane("XZ").center(x, z).circle(p.base_insert_dia / 2).extrude(-p.base_insert_depth)
        shell = shell.cut(insert)
    return shell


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


def pass_clearance(p: Params, d: Dims, side: int) -> cq.Workplane:
    """Keeps the rib gussets out of the wiring pass-through; the 45 degree floor prints without support."""
    x_edge = d.pocket_w / 2 - p.pass_w
    z_pass = p.depth - p.pass_d
    run = 6.0
    profile = [(side * x_edge, z_pass), (side * (x_edge + run), z_pass - run), (side * (x_edge + run), p.depth), (side * x_edge, p.depth)]
    return cq.Workplane("XZ").polyline(profile).close().extrude(-d.length)


def speaker_mounts(p: Params, d: Dims) -> cq.Workplane:
    """Two ribs in front of the speaker tabs, from the bottom wall up to the divider.

    The speaker drops in from the back and M2.5 screws go through its tabs into
    heat-set inserts in the ribs. Gussets at both ends leave a short bridge when
    the shell is printed back-edge-down.
    """
    z0 = p.recess + p.panel_t + p.speaker_rib_gap
    z1 = speaker_tab_front_z(p)
    y_lo, y_hi = p.trim + p.ledge, d.grill_y1 - p.ledge
    mounts = cq.Workplane("XY")
    for x, y in speaker_holes(p, d):
        side = 1 if x > 0 else -1
        x0, x1 = sorted((x - side * p.speaker_rib_in, x + side * p.speaker_rib_out))
        rib = box(x0, x1, y_lo - 0.5, y_hi + 0.5, z0, z1)
        rib = rib.union(gusset(x0, x1, y_lo - 0.5, 1, z1, p.depth))
        rib = rib.union(gusset(x0, x1, y_hi + 0.5, -1, z1, p.depth))
        rib = rib.cut(pass_clearance(p, d, side))
        mounts = mounts.add(rib.cut(cyl(p.speaker_insert_dia, x, y, z0, z1)))
    return mounts.combine()


def snap_tab(p: Params, x_edge: float, side: int, y_mid: float, z_base: float, bump_z: float) -> cq.Workplane:
    """Tapered cantilever rising from z_base at the long edge; bump snaps into a shell groove."""
    root, tip = x_edge - side * p.tab_t, x_edge - side * p.tab_tip_t
    z_tip = z_base + p.tab_len
    taper = [(x_edge, z_base), (x_edge, z_tip), (tip, z_tip), (root, z_base)]
    wedge = [(x_edge, z_base), (x_edge, z_base + p.tab_root), (root, z_base + p.tab_root), (root - side * p.tab_root, z_base)]
    tab = cq.Workplane("XZ").polyline(taper).close().extrude(-p.tab_w)
    tab = tab.union(cq.Workplane("XZ").polyline(wedge).close().extrude(-p.tab_w)).translate((0, y_mid - p.tab_w / 2, 0))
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
    """Holder screw centres in the holder's frame (USB-C at -y)."""
    return [(p.post_radius * math.cos(math.radians(a)), p.post_radius * math.sin(math.radians(a))) for a in p.post_angles]


def eye_to_face(xy: tuple[float, float]) -> tuple[float, float]:
    """Holder frame to faceplate, relative to the eye centre: the holder sits half a turn round, USB-C up."""
    return (-xy[0], -xy[1])


def mic_ports(p: Params) -> list[tuple[float, float]]:
    """Sound holes just outside the eye mount, on the ray from the eye centre through each mic.

    The mics sit under the glass, so the holes feed the cavity behind the faceplate.
    """
    ports = []
    for mx, my in MIC_XY:
        k = p.mic_port_radius / math.hypot(mx, my)
        ports.append((mx * k, my * k))
    return ports


def cam_place(p: Params, d: Dims, solid: cq.Workplane) -> cq.Workplane:
    """Camera-local solid (x across, v up the board, w back along the lens axis) into the faceplate frame."""
    return solid.rotate((0, 0, 0), (1, 0, 0), p.cam_tilt).translate((0, d.cam_y, p.cam_skin))


def cam_depth(p: Params, v: float, w: float) -> float:
    """Distance behind the faceplate front of a camera-local point."""
    tilt = math.radians(p.cam_tilt)
    return p.cam_skin + v * math.sin(tilt) + w * math.cos(tilt)


def cam_clip_seat(p: Params) -> float:
    """Top of the clip bosses, camera-local w."""
    return p.cam_head_back - p.cam_clip_preload - p.cam_clip_drop


def cam_clip_positions(p: Params) -> list[tuple[float, float]]:
    half = p.cam_clip_spacing / 2
    return [(-half, 0.0), (half, 0.0)]


def cam_strap_positions(p: Params) -> list[tuple[float, float]]:
    half = p.cam_strap_spacing / 2
    return [(-half, p.cam_strap_up), (half, p.cam_strap_up)]


def flared_post(p: Params, dia: float, x: float, y: float, z0: float, z_root: float, z1: float) -> cq.Workplane:
    """Screw post from z0 to z1, wider up to z_root and then tapering in at 45 degrees."""
    wide = dia / 2 + p.post_flare
    cone = cq.Solid.makeCone(wide, dia / 2, p.post_flare, cq.Vector(x, y, z_root), cq.Vector(0, 0, 1))
    return cyl(dia, x, y, z0, z1).union(cyl(2 * wide, x, y, z0, z_root)).union(cq.Workplane(obj=cone))


def cam_root_w(p: Params, v: float) -> float:
    """Camera-local w where a post at v leaves the faceplate back, plus the straight part of its flare."""
    tilt = math.radians(p.cam_tilt)
    return (p.panel_t + p.post_flare_h - p.cam_skin - v * math.sin(tilt)) / math.cos(tilt)


def camera_mount(p: Params, d: Dims) -> cq.Workplane:
    """Tilted pocket walls for the camera head, two clip bosses beside it and two strap posts above it."""
    root = -12.0  # start in front of the faceplate; everything is trimmed to its back face below
    outer = p.cam_head / 2 + p.cam_head_fit + p.cam_boss_wall
    mount = box(-outer, outer, -outer, outer, root, p.cam_boss_top)
    for x, v in cam_clip_positions(p):
        mount = mount.union(flared_post(p, p.cam_clip_boss_dia, x, v, root, cam_root_w(p, v), cam_clip_seat(p)))
    for x, v in cam_strap_positions(p):
        mount = mount.union(flared_post(p, p.post_dia, x, v, root, cam_root_w(p, v), p.cam_stack_h))
    behind_panel = box(-d.panel_w, d.panel_w, d.cam_y - 60.0, d.cam_y + 60.0, p.panel_t - 0.2, 60.0)
    return cam_place(p, d, mount).intersect(behind_panel)


def camera_cuts(p: Params, d: Dims) -> cq.Workplane:
    """Lens aperture, stepped head pocket, flex relief, screw pilots and the USB-C plug relief."""
    inner = p.cam_head / 2 + p.cam_head_fit
    outer = inner + p.cam_boss_wall
    reach = 12.0
    flare = cq.Solid.makeCone(
        p.cam_aperture_dia / 2 + reach * p.cam_aperture_flare, p.cam_aperture_dia / 2, reach, cq.Vector(0, 0, -reach), cq.Vector(0, 0, 1)
    )
    cuts = cq.Workplane(obj=flare)
    cuts = cuts.union(cyl(p.cam_barrel_dia, 0, 0, 0.0, p.cam_barrel_len))
    cuts = cuts.union(cyl(p.cam_collar_dia, 0, 0, p.cam_barrel_len, p.cam_body_front))
    cuts = cuts.union(box(-inner, inner, -inner, inner, p.cam_body_front, p.cam_boss_top + 1.0))
    # the flex plate comes forward with the clip, so its reliefs and the clip slot follow cam_clip_drop
    cuts = cuts.union(box(-outer, outer, -outer, -inner, p.cam_flex_relief - p.cam_clip_drop, p.cam_boss_top + 1.0))
    fold = p.cam_fold_w / 2
    cuts = cuts.union(box(-fold, fold, inner, outer, p.cam_fold_relief - p.cam_clip_drop, p.cam_boss_top + 1.0))
    seat = cam_clip_seat(p)
    clip_half = p.cam_clip_w / 2 + p.cam_clip_gap
    cuts = cuts.union(box(-outer, outer, -clip_half, clip_half, seat - p.cam_clip_gap, p.cam_boss_top + 1.0))
    for x, v in cam_clip_positions(p):
        cuts = cuts.union(cyl(p.pilot_dia, x, v, seat - 5.5, seat))
    for x, v in cam_strap_positions(p):
        cuts = cuts.union(cyl(p.pilot_dia, x, v, p.cam_stack_h - 8.0, p.cam_stack_h))
    plug_w, plug_from, plug_to = p.cam_plug
    plug = box(p.cam_lens_side - plug_w / 2, p.cam_lens_side + plug_w / 2, -plug_to, -plug_from, p.cam_plug_w, 40.0)
    keep_skin = box(-d.panel_w, d.panel_w, d.cam_y - 80.0, d.cam_y + 80.0, p.cam_plug_skin, 80.0)
    return cam_place(p, d, cuts).union(cam_place(p, d, plug).intersect(keep_skin))


def cam_clip_end_t(p: Params) -> float:
    """Clip thickness under the screw heads, bolster included."""
    return max(p.cam_clip_t, p.cam_clip_screw - p.cam_clip_bite)


def build_camclip(p: Params) -> cq.Workplane:
    """Strap across the back of the camera head: 2x M2x8 self-tapping into the faceplate bosses.

    Printed as drawn, flat side down and bolsters up; the bolsters face the back of the case. It presses the flex plate under the head, and with it
    the lens barrel, into the faceplate pocket, independent of the board strap.
    """
    length = p.cam_clip_spacing + p.cam_clip_end_dia
    clip = cq.Workplane("XY").slot2D(length, p.cam_clip_end_dia).extrude(p.cam_clip_t)
    waist = p.cam_clip_spacing / 2 - p.cam_clip_end_dia / 2
    trim = (p.cam_clip_end_dia - p.cam_clip_w) / 2
    for side in (-1, 1):
        y0, y1 = sorted((side * p.cam_clip_w / 2, side * (p.cam_clip_w / 2 + trim)))
        clip = clip.cut(box(-waist, waist, y0, y1, 0, p.cam_clip_t))
    for side in (-1, 1):
        x = side * p.cam_clip_spacing / 2
        clip = clip.union(cyl(p.cam_clip_end_dia, x, 0, 0, cam_clip_end_t(p)))
        clip = clip.cut(cyl(p.m2_clear, x, 0, 0, cam_clip_end_t(p)))
    return clip


def build_camcradle(p: Params) -> cq.Workplane:
    """Strap across the back of the XIAO: 2x M2x8 self-tapping into the two tall faceplate posts.

    Printed plate-down, lips up. It presses the board stack toward the camera head;
    the two lips sit over the XIAO's side edges and stop it sliding or turning. It
    is turned over when fitted, so +x here is -x on the faceplate. Only this low
    part of the board is capped: higher up the tilted board is too close to the backplate.
    """
    t = p.cam_strap_t
    length = p.cam_strap_spacing + p.cam_strap_w
    strap = cq.Workplane("XY").slot2D(length, p.cam_strap_w).extrude(t)
    half_board = p.cam_board_w / 2 + p.cam_board_fit
    for side in (-1, 1):
        x0, x1 = sorted((-p.cam_lens_side + side * half_board, -p.cam_lens_side + side * (half_board + p.cam_strap_lip_t)))
        strap = strap.union(box(x0, x1, -p.cam_strap_w / 2, p.cam_strap_w / 2, t, t + p.cam_strap_lip))
    for side in (-1, 1):
        strap = strap.cut(cyl(p.m2_clear, side * p.cam_strap_spacing / 2, 0, 0, t))
    return strap


def eye_ring_dia(p: Params) -> float:
    """Outside diameter; the inside follows the dome."""
    return p.dome_front_dia + 2 * (p.eye_ring_fit + p.eye_ring_w)


def build_eyering(p: Params) -> cq.Workplane:
    """Trim ring around the eye. Visible face down at z=0; the flat back glues to the faceplate front."""
    outer = eye_ring_dia(p)
    ring = cq.Workplane("XY").circle(outer / 2).circle(outer / 2 - p.eye_ring_w).extrude(p.eye_ring_t)
    return ring.faces("<Z").edges().chamfer(p.eye_ring_chamfer)


def build_faceplate(p: Params, d: Dims) -> cq.Workplane:
    length = d.face_y1 - d.face_y0 - 2 * p.fit
    ey = d.eye_y
    plate = panel_blank(p, d, length, [15.0, length * 0.72, length - 20.0])
    ring_top = p.panel_t + DOME_FLANGE_T
    plate = plate.union(cyl(p.flange_pocket_dia + 2 * p.ring_wall, 0, ey, p.panel_t, ring_top))
    post_top = d.clamp_z - 0.3  # the holder's rim meets the flange before its ears meet the posts
    face_posts = [eye_to_face(xy) for xy in post_positions(p)]
    for px, py in face_posts:
        plate = plate.union(flared_post(p, p.post_dia, px, ey + py, p.panel_t, p.panel_t + p.post_flare_h, post_top))
    plate = plate.cut(cyl(p.dome_hole_dia, 0, ey, 0, p.panel_t))
    plate = plate.cut(cyl(p.flange_pocket_dia, 0, ey, p.panel_t, post_top))  # also trims the posts clear of the holder
    for px, py in face_posts:
        plate = plate.cut(cyl(p.pilot_dia, px, ey + py, post_top - 8.0, post_top))
    for mx, my in map(eye_to_face, mic_ports(p)):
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
    ear_reach = p.post_radius + p.post_dia / 2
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


def build_stand(p: Params, d: Dims) -> cq.Workplane:
    """Upright table stand. Frame: X across, Y=0 at the case front and + toward its back, Z up from the table."""
    seat = stand_seat_z(p)
    inner = d.width / 2 + p.stand_fit
    front, back = -p.stand_fit_depth, p.depth + p.back_t + p.stand_fit_depth

    stand = box(-p.stand_w / 2, p.stand_w / 2, p.stand_mid - p.stand_l / 2, p.stand_mid + p.stand_l / 2, 0, p.stand_t)
    stand = stand.edges("|Z").fillet(p.stand_corner).faces(">Z").edges().chamfer(p.stand_bevel)
    stand = stand.cut(box(-inner, inner, front, back, seat, p.stand_t))
    for x, y in base_bolts(p):
        stand = stand.cut(cyl(p.base_head_dia, x, y, 0, p.base_head_depth)).cut(cyl(p.base_bolt_clear, x, y, 0, p.stand_t))
        # two bridged 0.2 mm layers, so the recess prints face down without support
        head, hole = p.base_head_dia / 2, p.base_bolt_clear / 2
        bridge = box(x - head, x + head, y - hole, y + hole, 0, p.base_head_depth + 0.2)
        stand = stand.cut(bridge.intersect(cyl(p.base_head_dia, x, y, 0, p.stand_t)))
        stand = stand.cut(box(x - hole, x + hole, y - hole, y + hole, 0, p.base_head_depth + 0.4))
    return stand


def base_bolts(p: Params) -> list[tuple[float, float]]:
    """Bolt centres: across, and behind the case front (the stand's x and y, the shell's x and z)."""
    return [(-p.base_bolt_x, p.base_bolt_z), (p.base_bolt_x, p.base_bolt_z)]


def stand_seat_z(p: Params) -> float:
    """Height of the case bottom above the table."""
    return p.stand_t - p.stand_recess


def build_assembly(p: Params, d: Dims, parts: dict[str, cq.Workplane]) -> dict[str, cq.Workplane]:
    """Parts placed in shell coordinates (front at z=0) for preview renders."""
    face_origin = (0, d.face_y0 + p.fit, p.recess)
    eye = (0, face_origin[1] + d.eye_y, 0)
    return {
        "stand": parts["stand"],
        "shell": parts["shell"],
        "faceplate": parts["faceplate"].translate(face_origin),
        "eyering": parts["eyering"].translate((eye[0], eye[1], p.recess - p.eye_ring_t)),
        "grill": parts["grill"].translate((0, d.grill_y0 + p.fit, p.recess)),
        "holder": parts["holder"].rotate((0, 0, 0), (0, 0, 1), 180).translate((eye[0], eye[1], p.recess + d.glass_z)),
        # strap behind the XIAO, lips pointing forward
        "camcradle": cam_place(
            p, d, parts["camcradle"].rotate((0, 0, 0), (0, 1, 0), 180).translate((0, p.cam_strap_up, p.cam_stack_h + p.cam_strap_t))
        ).translate(face_origin),
        "camclip": cam_place(p, d, parts["camclip"].translate((0, 0, cam_clip_seat(p)))).translate(face_origin),
        "backplate": parts["backplate"].rotate((0, 0, 0), (0, 1, 0), 180).translate((0, 0, p.depth + p.back_t)),
    }


def label_size(p: Params) -> tuple[float, float]:
    return p.label_full_w * p.scale, p.label_full_h * p.scale


def build_label_inlay(p: Params, d: Dims) -> cq.Workplane:
    """White plate that fills the faceplate front where the label goes, in faceplate coordinates."""
    width, height = label_size(p)
    top = d.face_y1 - d.face_y0 - 2 * p.fit - label_margin(p, d.panel_w)
    return box(-width / 2, width / 2, top - height, top, 0, p.label_inlay_t)


def build_label_jig(p: Params, d: Dims) -> cq.Workplane:
    """Frame that drops into the shell's top corners, on the faceplate, with a window for the label.

    y=0 is the jig's top edge, against the shell's top wall; z=0 lies on the faceplate and on the bed.
    """
    half_w = d.panel_w / 2 - p.jig_fit
    label_w, label_h = (side + 2 * overlap for side, overlap in zip(label_size(p), p.label_overlap))
    label_top = label_margin(p, d.panel_w) - p.label_overlap[1]
    bottom = -(label_top + label_h + p.jig_bar)
    win_w, win_h = label_w + 2 * p.jig_window_fit, label_h + 2 * p.jig_window_fit
    window = cq.Workplane("XY").box(win_w, win_h, p.jig_t, centered=(True, True, False))
    window = window.translate((0, -label_top - label_h / 2, 0))
    lead_in = (
        cq.Workplane("XY", origin=(0, -label_top - label_h / 2, p.jig_t - p.jig_lead_in))
        .rect(win_w, win_h).workplane(offset=p.jig_lead_in)
        .rect(win_w + 2 * p.jig_lead_in, win_h + 2 * p.jig_lead_in).loft(combine=True)
    )
    jig = box(-half_w, half_w, bottom, 0, 0, p.jig_t).faces("<Z").edges().chamfer(p.jig_chamfer)
    jig = jig.cut(window).cut(lead_in)
    bar_mid = bottom + p.jig_bar / 2
    grip_w, grip_t, grip_h = p.jig_grip
    jig = jig.union(box(-grip_w / 2, grip_w / 2, bar_mid - grip_t / 2, bar_mid + grip_t / 2, p.jig_t - 0.5, p.jig_t + grip_h))
    for x in (-25.0, 25.0):  # arrows engraved in the front, pointing up
        arrow = cq.Workplane("XY").polyline([(x - 3, bar_mid - 2.5), (x + 3, bar_mid - 2.5), (x, bar_mid + 2.5)]).close()
        jig = jig.cut(arrow.extrude(0.6).translate((0, 0, p.jig_t - 0.6)))
    return jig


def report(p: Params, d: Dims) -> None:
    log.info(f"shell      {d.width:.1f} x {d.length:.1f} x {p.depth:.1f} mm, walls {p.trim:.1f} front / {p.trim + p.ledge:.1f} back")
    log.info(f"faceplate  {d.panel_w - 2 * p.fit:.1f} x {d.face_y1 - d.face_y0 - 2 * p.fit:.1f}, sunk {p.recess:.1f}")
    log.info(f"eye ring   {eye_ring_dia(p):.1f} outside, {eye_ring_dia(p) - 2 * p.eye_ring_w:.1f} inside, {p.eye_ring_t - p.recess:.1f} proud of the shell")
    label_w = p.label_full_w * p.scale
    log.info(f"label      {label_w:.1f} x {p.label_full_h * p.scale:.1f} {'recess' if p.label_depth > 0 else 'area (no recess)'}, {(d.panel_w - 2 * p.fit - label_w) / 2:.2f} from top and sides")
    log.info(f"grill      {d.panel_w - 2 * p.fit:.1f} x {d.grill_y1 - d.grill_y0 - 2 * p.fit:.1f}, sunk {p.recess:.1f}")
    stack = p.recess + d.clamp_z + p.clamp_t
    log.info(f"eye stack  holder back {stack:.1f} mm behind shell front (depth {p.depth:.1f})")
    if stack + 1.6 > p.depth:
        log.warning("holder screw heads will stand proud of the shell back; increase --depth")
    board_top = p.recess + cam_depth(p, p.cam_lens_up + 10.5, p.cam_stack_h)
    strap_back = p.recess + cam_depth(p, p.cam_strap_up + 1.9, p.cam_stack_h + p.cam_strap_t + p.cam_screw_head)
    log.info(
        f"camera     lens {d.cam_y:.1f} up the faceplate ({d.cam_y - d.eye_y:.1f} above the eye), looks up {p.cam_tilt:.0f} deg; "
        f"XIAO top corner {board_top:.1f}, strap screw heads {strap_back:.1f} mm behind shell front"
    )
    if max(board_top, strap_back) > p.depth - 0.2:
        log.warning("camera stack will touch the backplate; reduce cam_tilt or increase --depth")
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
    "stand": (0, 170.0, 62.0, 0.0),
    "holder": (0, 150.0, 155.0, 0.0),
    "camcradle": (0, 215.0, 140.0, 90.0),
    "camclip": (0, 236.0, 95.0, 90.0),
    "eyering": (0, 150.0, 218.0, 0.0),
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


def welded_mesh(part: cq.Workplane) -> tuple[list[tuple[str, str, str]], list[tuple[int, int, int]]]:
    """Triangle mesh with shared corners. tessellate() repeats them per face, and Bambu Studio slices that with half-closed holes."""
    vertices, triangles = part.val().tessellate(0.02, 0.2)
    index: dict[tuple[str, str, str], int] = {}
    remap = [index.setdefault((f"{v.x:.5f}", f"{v.y:.5f}", f"{v.z:.5f}"), len(index)) for v in vertices]
    faces = [(remap[a], remap[b], remap[c]) for a, b, c in triangles]
    faces = [face for face in faces if len(set(face)) == 3]
    edges = Counter(edge for a, b, c in faces for edge in ((a, b), (b, c), (c, a)))
    if any(count != 1 or edges[b, a] != 1 for (a, b), count in list(edges.items())):
        raise ValueError("mesh is not watertight")
    return list(index), faces


def mesh_xml(object_id: int, part: cq.Workplane) -> str:
    vertices, triangles = welded_mesh(part)
    points = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in vertices)
    faces = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in triangles)
    return f'<object id="{object_id}" type="model"><mesh><vertices>{points}</vertices><triangles>{faces}</triangles></mesh></object>'


# object name, bed x and y of the model origin, [(part name, filament slot in the template project)]
LABEL_PLATE = (
    ("faceplate white label", 70.0, 33.0, (("faceplate white label", 1), ("label inlay", 2))),
    ("label jig", 175.0, 215.0, (("label jig", 1),)),
)
LABEL_PLATE_TOWER = ("150", "90")


def export_label_3mf(parts: dict[str, cq.Workplane], template: Path, target: Path) -> None:
    """One plate: the two-colour faceplate and the jig, with the template project's printer and filaments."""
    with zipfile.ZipFile(template) as archive:
        settings = json.loads(archive.read("Metadata/project_settings.config"))
        content_types = archive.read("[Content_Types].xml")
        rels = archive.read("_rels/.rels")
    settings["wipe_tower_x"], settings["wipe_tower_y"] = [LABEL_PLATE_TOWER[0]], [LABEL_PLATE_TOWER[1]]
    settings["support_filament"] = settings["support_interface_filament"] = "1"  # no white in the camera hole
    objects = items = config = instances = ""
    next_id = 1
    for name, bed_x, bed_y, members in LABEL_PLATE:
        components = part_config = ""
        for part_name, slot in members:
            objects += mesh_xml(next_id, parts[part_name])
            components += f'<component objectid="{next_id}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
            part_config += (
                f'<part id="{next_id}" subtype="normal_part"><metadata key="name" value="{part_name}"/>'
                f'<metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/><metadata key="extruder" value="{slot}"/>'
                f'<metadata key="sparse_infill_density" value="{"100%" if part_name == "label inlay" else settings["sparse_infill_density"]}"/></part>'
            )
            next_id += 1
        objects += f'<object id="{next_id}" type="model"><components>{components}</components></object>'
        items += f'<item objectid="{next_id}" transform="1 0 0 0 1 0 0 0 1 {bed_x} {bed_y} 0" printable="1"/>'
        config += (
            f'<object id="{next_id}"><metadata key="name" value="{PART_PREFIX}{name}"/>'
            f'<metadata key="extruder" value="{members[0][1]}"/>{part_config}</object>'
        )
        instances += INSTANCE_XML.format(object_id=next_id, identify_id=100 + next_id)
        next_id += 1
    model = (
        '<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">'
        '<metadata name="Application">BambuStudio-02.09.02.65</metadata><metadata name="BambuStudio:3mfVersion">1</metadata>'
        f"<resources>{objects}</resources><build>{items}</build></model>"
    )
    plate = PLATE_XML.format(number=1, title="faceplate with white label + jig", instances=instances)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("3D/3dmodel.model", model)
        archive.writestr("Metadata/project_settings.config", json.dumps(settings, indent=1))
        archive.writestr("Metadata/model_settings.config", f'<?xml version="1.0" encoding="UTF-8"?>\n<config>\n{config}\n{plate}</config>\n')
    log.info(f"wrote {target}")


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
    parser.add_argument("--label-only", action="store_true", help="export only the white-label faceplate, its inlay, the jig and their project")
    parser.add_argument("--dry-run", action="store_true", help="print dimensions, write nothing")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    p = Params(scale=args.scale, depth=args.depth)
    d = derive(p)
    report(p, d)
    if args.dry_run:
        return
    inlay = build_label_inlay(p, d)
    label_parts = {
        "faceplate white label": build_faceplate(p, d).cut(inlay),
        "label inlay": inlay,
        "label jig": build_label_jig(p, d),
    }
    export(label_parts, args.out)
    export_label_3mf(label_parts, args.out / "Hal9000 mini - 3 plates.3mf", args.out / "Hal9000 mini - faceplate white label.3mf")
    if args.label_only:
        return
    parts = {
        "shell": build_shell(p, d),
        "faceplate": build_faceplate(p, d),
        "eyering": build_eyering(p),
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
