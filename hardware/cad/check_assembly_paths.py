#!/usr/bin/env python3
"""
Assembly-path, motion and fit check for Kibble Dispenser Outdoor (chassis 6.4 + electronics module case 1.0).

For every assembly step of the build order (BUILD_STEPS, the same order as the "Build it yourself" flow of the assembly guide
and cad/v64.json build_order) it sweeps the incoming part along its real insertion path against the parts already placed, runs
the full motion sweeps (dosing disc, gate ring + blade, bayonet rise and twist, release button, latch drop) and measures the
mating clearances that are meant to slide, turn or locate, both nominal and as printed on a Bambu Lab A1:

    outer faces +0.15 mm per side, holes and slots -0.20 mm on the diameter (-0.10 per side), first-layer flare (elephant foot)
    +0.20 mm per side within 0.25 mm of the bed. Faces along the print Z (layer faces) do not grow.

Which faces grow follows each part's print orientation (PRINT_UP: the print +Z axis in the assembled frame), checked against the
print STL in plates/stl. Geometry is handled as planar sections every 0.25 mm (Z sections; the button fit also uses sections
across its own axis); a printed section grows by an ellipse that is exact for faces square to the section plane: an exterior
ring by 0.15, a hole by 0.10, plus 0.20 in the first-layer band. Bought parts do not grow; TPU lips and O-rings are designed
contacts and are left out of the collision sweeps.

Fit policy (hardware/README, design rules), enforced here:
    running    sliding and turning fits between rigid printed parts: >= +0.30 mm per side AS PRINTED, and still >= 0 with allowances
               twice as large (a printer twice as bad as assumed)
    located    screws or a snap already hold the part: +0.05 .. +0.15 per side as printed (no press fits between printed parts)
    snap       elastic contacts deflect <= 0.40 mm as printed, and still touch (>= 0.05 mm) on a printer that prints true to size
At the seat every pair of printed parts is scanned (step "seat_scan"): a gap below 0.30 as printed must be listed in SEAT_FITS with its
reason and its own limit. The coupling servo hub > shaft > disc is turned to measure its play (step "backlash").
A step passes when, as printed, nothing overlaps along the path or at the seat (tolerance 0.01 mm) except the designed contacts
listed with the step, each within its limit, and every fit is inside its band.

Usage (from anywhere):
    python hardware/cad/check_assembly_paths.py                      # committed meshes: hardware/assembly + hardware/plates/stl
    python hardware/cad/check_assembly_paths.py --asm DIR --stl DIR  # another set of meshes (e.g. an older release)
    python hardware/cad/check_assembly_paths.py --only disc ring_on  # some steps (prefix match)
    python hardware/cad/check_assembly_paths.py --json report.json
Exit status 1 when a step or a fit fails. Dependencies: numpy, trimesh, shapely (>= 2.1), scipy, networkx, rtree.
"""
import argparse
import hashlib
import json
import math
import os
import sys
import time

import numpy as np
import shapely
import shapely.prepared
import trimesh
from shapely import affinity
from shapely.geometry import Point, Polygon, box as sbox
import shapely.ops
from shapely.ops import unary_union

HERE = os.path.dirname(os.path.abspath(__file__))
HW = os.path.dirname(HERE)

# ---------------- print allowances (Bambu Lab A1, PETG) ----------------
GROW_OUT = 0.15          # exterior faces, per side
GROW_HOLE = 0.10         # holes and slots, per side (0.20 on the diameter)
EFOOT = 0.20             # first-layer flare, per side
EFOOT_BAND = 0.25        # height of the first-layer band above the bed
TOL = 0.01               # overlaps thinner than this are numerical contact
RUN_MIN = 0.30           # running / sliding fits: clearance as printed per side
LOC_MIN, LOC_MAX = 0.05, 0.15   # located fits: clearance as printed per side
SNAP_MAX = 0.40          # snaps and springs: deflection as printed, at most
SNAP_MIN = 0.05          # ... and contact at nominal size, at least
BACKLASH_MAX = 8.0       # disc against servo, deg either way as printed. The plate openings are 7.2 deg wider than the disc pocket on each
#                          side: up to there play costs nothing, beyond it the pocket mouth narrows by the excess; the seal margin is 47.8 deg
MEAS_TOL = 0.015         # measuring tolerance of the sections (polygon facets, 0.002 mm simplification)

DZ = 0.25                # section pitch (and the Z step of every path)
Z0 = 0.0137              # section grid offset (keeps the sections off the design planes)

# ---------------- design values the paths use (assembled frame: Z up, shaft axis x = y = 0, bayonet locked, gate OPEN) ----
LATCH_A = 76.5                                   # latch, release button and ring window angle (bd.LATCH_ANG)
U_BTN = np.array([math.cos(math.radians(LATCH_A)), math.sin(math.radians(LATCH_A)), 0.0])
CLOSED = -113.0                                  # gate ring and blade angle when CLOSED (b62.STROKE)
LOCK_TWIST = 30.0                                # bayonet: rise at -30 deg, twist +30 deg to lock (bd.LOCK_ROT)
RING_NOTCH_OFF = 6.0                             # ring entry: peg 6 deg past OPEN (b63.RING_NOTCH)
PEG_R, PEG_ANG = 85.75, 64.0                     # ring peg centre radius and angle when OPEN
BTN_STROKE = 2.0                                 # release button pressed in (mm along its axis)

# ---------------- parts ----------------
# name -> (assembled meshes, kind, print +Z in the assembled frame or None, print STL)
#   kind: printed | bought | soft (TPU, O-rings: designed contact, left out of the sweeps)
UP, DOWN = (0, 0, 1), (0, 0, -1)
RAD = tuple(U_BTN)
PARTS = {
    'chiocciola_v63': (['chiocciola_v63.stl'], 'printed', UP, 'chiocciola_v63_print.stl'),
    'linguetta_sicura_v63': (['linguetta_sicura_v63.stl'], 'printed', RAD, 'linguetta_sicura_v63_print.stl'),
    'colonna_v63': (['colonna_v63.stl'], 'printed', UP, 'colonna_v63_print.stl'),
    'albero_v6': (['albero_v6.stl'], 'printed', UP, 'albero_v6_print.stl'),
    'mozzo_v6': (['mozzo_v6.stl'], 'printed', UP, 'mozzo_v6_print.stl'),
    'scivolo_v611': (['scivolo_v611.stl'], 'printed', DOWN, 'scivolo_v611_print.stl'),
    'scatola_v64': (['scatola_v64.stl'], 'printed', DOWN, 'scatola_v64_print.stl'),
    'guscio_v64': (['guscio_v64_alto.stl', 'guscio_v64_basso.stl'], 'printed', DOWN, 'guscio_v64_print.stl'),
    'pulsante_v611': (['pulsante_v611.stl'], 'printed', tuple(-U_BTN), 'pulsante_v611_print.stl'),
    'fondello_v64': (['fondello_v64_bordo.stl', 'fondello_v64_fianco.stl', 'fondello_v64_fondo.stl'], 'printed', UP, 'fondello_v64_print.stl'),
    'modulo_vasca_v64': (['modulo_vasca_v64_alto.stl', 'modulo_vasca_v64_fondo.stl'] + [f'modulo_vasca_v64_pannello_{i}.stl' for i in range(1, 6)],
                         'printed', UP, 'modulo_vasca_v64_print.stl'),
    'modulo_coperchio_v64': (['modulo_coperchio_v64.stl'], 'printed', UP, 'modulo_coperchio_v64_print.stl'),
    'modulo_anello_speaker_v64': (['modulo_anello_speaker_v64.stl'], 'printed', UP, 'modulo_anello_speaker_v64_print.stl'),
    'piastra_gate_v62': (['piastra_gate_v62_black.stl', 'piastra_gate_v62_green.stl'], 'printed', UP, 'piastra_gate_v62_print.stl'),
    'piastra_finestra_v62': (['piastra_finestra_v62_black.stl', 'piastra_finestra_v62_green.stl'], 'printed', DOWN, 'piastra_finestra_v62_print.stl'),
    'disco_v61': (['disco_v61_orange.stl', 'disco_v61_black.stl'], 'printed', DOWN, 'disco_v61_print.stl'),
    'flangia_piano_v63': (['flangia_piano_v63.stl'], 'printed', DOWN, 'flangia_piano_v63_print.stl'),
    'flangia_alta_v63': (['flangia_alta_v63.stl'], 'printed', DOWN, 'flangia_alta_v63_print.stl'),
    'anello_saracinesca_v63': (['anello_saracinesca_v63.stl'], 'printed', UP, 'anello_saracinesca_v63_print.stl'),
    'saracinesca_v63': (['saracinesca_v63.stl'], 'printed', UP, 'saracinesca_v63_print.stl'),
    'colletto_v6': (['colletto_v6_v63pos.stl'], 'printed', DOWN, 'colletto_v6_print.stl'),
    'servo': (['bought_servo.stl'], 'bought', None, None),
    'dowel': (['bought_dowel_4x6.stl'], 'bought', None, None),
    'viti_m3x40': (['bought_m3x40_stack.stl'], 'bought', None, None),
    'inserti_ciotola': (['bought_inserts_bowl.stl'], 'bought', None, None),
    'pressacavo': (['bought_gland_m12.stl'], 'bought', None, None),
    'viti_scivolo': (['bought_pt_k30x10_chute.stl'], 'bought', None, None),
    'viti_guscio': (['bought_pt_k30x12_shell_tabs.stl'], 'bought', None, None),
    'vite_mozzo': (['bought_m3x8_hub.stl'], 'bought', None, None),
    'scheda': (['bought_board_70x50_A.stl'], 'bought', None, None),
    'altoparlante': (['bought_speaker_23mm.stl'], 'bought', None, None),
}

# ---------------- steps ----------------
# path: keys {off: [x, y, z] mm, rz: deg about the shaft axis}, relative to the seat, the last key is the seat.
# allow: designed contacts (moving, static, roi(x, y, z) -> bool or None, limit as printed in mm).
# fits: (label, moving, static, kind, roi) measured at the seat; kind running | located | shallow.


def lift(dz):
    return [dict(off=[0, 0, dz]), dict(off=[0, 0, 0])]


class Roi:
    """region of interest: a 2D region of the section plane (shaft-axis frame) between two section heights"""

    def __init__(self, region, z0=-1e9, z1=1e9, desc=''):
        self.region, self.z0, self.z1, self.desc = region, z0, z1, desc
        self._prep = shapely.prepared.prep(region)

    def __call__(self, x, y, z):
        return self.z0 <= z <= self.z1 and self._prep.contains(Point(x, y))


def ann(r0, r1, z0=-1e9, z1=1e9, a0=None, a1=None):
    """annulus r0..r1 between z0 and z1, optionally between the angles a0..a1 (deg)"""
    g = Point(0, 0).buffer(r1, resolution=256)
    if r0 > 0:
        g = g.difference(Point(0, 0).buffer(r0, resolution=256))
    if a0 is not None:
        a = np.radians(np.linspace(a0, a1, 64))
        g = g.intersection(Polygon(np.r_[[[0.0, 0.0]], np.c_[400 * np.cos(a), 400 * np.sin(a)]]))
    return Roi(g, z0, z1, f'r {r0}..{r1}, z {z0}..{z1}' + (f', {a0}..{a1} deg' if a0 is not None else ''))


def near(px, py, rad, z0=-1e9, z1=1e9):
    return Roi(Point(px, py).buffer(rad, resolution=64), z0, z1, f'within {rad} of ({px:.1f}, {py:.1f}), z {z0}..{z1}')


def at_angle(r, a):
    return r * math.cos(math.radians(a)), r * math.sin(math.radians(a))


PEG_XY = at_angle(PEG_R, PEG_ANG)
ARM_XY = PEG_XY
FPIN_XY = [at_angle(57.0, a) for a in (215.0, 255.0, 290.0)]
BARB = ann(86.4, 87.5, 65.9, 69.4)               # ring snap barb passing the finger lips (and the peg-slot lip) on its way up
_w = np.array([-U_BTN[1], U_BTN[0]])


def latch_box(r0, r1, w0, w1):
    """plan rectangle in the latch frame: r along the latch radius, w across it"""
    return Polygon([tuple(r * U_BTN[:2] + w * _w) for r, w in ((r0, w0), (r1, w0), (r1, w1), (r0, w1))])


SPRING = Roi(unary_union([latch_box(58.9, 62.3, 3.4, 4.9), latch_box(58.9, 62.3, -4.9, -3.4)]), desc='latch side springs on the walls of the slot')
FOOT = Roi(latch_box(58.2, 60.1, -6.4, 6.4).difference(SPRING.region), -1, 41.5, 'latch foot between the radial walls of its slot (1.3 deep: the slot limits it)')
NUB = ann(61.5, 66.0, 51.9, 56.6, LATCH_A - LOCK_TWIST - 15, LATCH_A + 15)   # latch spring nub during the twist (designed spring)
# gate end stops: the blade edges against the ends of its pocket in the upper plate, at OPEN (trailing edge) and CLOSED (leading)
STOPS = Roi(unary_union([ann(2.0, 72.0, a0=166.0, a1=173.0).region, ann(2.0, 72.0, a0=-66.0, a1=-59.5).region]), 70.2, 73.5,
           'blade edges at the two ends of the upper-plate pocket (designed stops)')

UNIT = ['chiocciola_v63', 'linguetta_sicura_v63', 'colonna_v63', 'albero_v6', 'scivolo_v611', 'scatola_v64', 'servo', 'mozzo_v6',
        'guscio_v64', 'pulsante_v611', 'fondello_v64', 'modulo_vasca_v64', 'modulo_coperchio_v64', 'piastra_gate_v62', 'disco_v61',
        'piastra_finestra_v62']
FLANGE = ['flangia_piano_v63', 'flangia_alta_v63', 'anello_saracinesca_v63', 'saracinesca_v63', 'dowel']

BUILD_STEPS = [
    # --- drive and housing (unit upside down on the bench in the guide; the frame here is always the hung pose) ---
    dict(id='shaft_in_tower', title='shaft into the tower bushing (from below)', moving=['albero_v6'], static=['colonna_v63'], path=lift(-40),
         fits=[('shaft in the tower bushing', 'albero_v6', 'colonna_v63', 'running', ann(0, 7.5, -12, 5))]),
    dict(id='latch_in_bowl', title='safety latch up into the bowl T-slot (from below)', moving=['linguetta_sicura_v63'],
         static=['chiocciola_v63'], path=lift(-60),
         allow=[('linguetta_sicura_v63', 'chiocciola_v63', SPRING, SNAP_MAX, SNAP_MIN)],
         fits=[('latch rail in the neck of the T-slot', 'linguetta_sicura_v63', 'chiocciola_v63', 'running', Roi(latch_box(60.2, 64, -6, 6), 24, 39.5)),
               ('latch foot in the T-slot, sideways', 'linguetta_sicura_v63', 'chiocciola_v63', 'running', Roi(unary_union([latch_box(58.7, 59.6, 5, 6.5), latch_box(58.7, 59.6, -6.5, -5)]), 24, 39.5)),
               ('latch foot in the T-slot, radially (limited by the slot)', 'linguetta_sicura_v63', 'chiocciola_v63', 'shallow', Roi(latch_box(58.2, 60.1, -5.4, 5.4), 24, 39.5))]),
    dict(id='chute_on_bowl', title='chute onto the funnel outlet, BEFORE the tower (from below)', moving=['scivolo_v611'],
         static=['chiocciola_v63', 'linguetta_sicura_v63'], path=lift(-90)),
    dict(id='tower_on_bowl', title='tower with the shaft onto the bowl (from below)', moving=['colonna_v63', 'albero_v6'],
         static=['chiocciola_v63', 'linguetta_sicura_v63', 'inserti_ciotola', 'scivolo_v611', 'viti_scivolo'], path=lift(-45)),
    dict(id='bay_on_tower', title='servo bay with servo and hub onto the tower, BEFORE the shell (from below)',
         moving=['scatola_v64', 'servo', 'mozzo_v6', 'vite_mozzo', 'pressacavo'],
         static=['chiocciola_v63', 'colonna_v63', 'albero_v6', 'scivolo_v611', 'linguetta_sicura_v63', 'viti_scivolo'], path=lift(-60),
         fits=[('shaft tang in the hub pocket', 'mozzo_v6', 'albero_v6', 'running', ann(0, 6.5, -33.4, -26.1)),
               ('hub neck in the tower bore', 'mozzo_v6', 'colonna_v63', 'running', ann(6.8, 9.0, -31, -26))]),
    dict(id='bay_after_shell', title='(why the bay goes first) servo bay from below with the shell already on: must be blocked',
         kind='blocked', moving=['scatola_v64', 'servo', 'mozzo_v6', 'vite_mozzo', 'pressacavo'], static=['guscio_v64'], path=lift(-60)),
    dict(id='button_in_shell', title='release button into the shell bore (from inside)', moving=['pulsante_v611'], static=['guscio_v64'],
         path=[dict(off=list(-14.0 * U_BTN)), dict(off=[0, 0, 0])], axis='button',
         fits=[('button head in the shell bore', 'pulsante_v611', 'guscio_v64', 'running', None)]),
    dict(id='shell_on', title='shell with the button over bowl, tower, chute and servo bay (from below)',
         moving=['guscio_v64', 'pulsante_v611'],
         static=['chiocciola_v63', 'colonna_v63', 'albero_v6', 'scivolo_v611', 'linguetta_sicura_v63', 'scatola_v64', 'servo', 'mozzo_v6',
                 'pressacavo', 'viti_scivolo', 'viti_m3x40'], path=lift(-150),
         allow=[('pulsante_v611', 'linguetta_sicura_v63', NUB, 0.6)]),
    dict(id='cap_on', title='cap onto the servo bay and the chute (from below)', moving=['fondello_v64'],
         static=['scatola_v64', 'scivolo_v611', 'guscio_v64', 'servo', 'mozzo_v6', 'pressacavo', 'viti_m3x40'], path=lift(-60),
         fits=[('cap upstand | bay bosses', 'fondello_v64', 'scatola_v64', 'running', Roi(Point(0, 0).buffer(200), -96.0, -73.5)),
               ('cap spigot in the shell mouth', 'fondello_v64', 'guscio_v64', 'running', Roi(Point(0, 0).buffer(200), -71.7, -67.5)),
               ('chute end in the cap socket', 'fondello_v64', 'scivolo_v611', 'running', None)]),
    dict(id='module_in', title='electronics module up into the opening (from below)', moving=['modulo_vasca_v64', 'modulo_coperchio_v64'],
         static=['scatola_v64', 'fondello_v64', 'guscio_v64', 'scivolo_v611', 'pressacavo', 'viti_m3x40'], path=lift(-130),
         fits=[('module in the shell opening', 'modulo_vasca_v64', 'guscio_v64', 'running', Roi(Point(0, 0).buffer(200), -71.5, -37.5)),
               ('module in the cap opening', 'modulo_vasca_v64', 'fondello_v64', 'running', Roi(Point(0, 0).buffer(200), -102.0, -73.5)),
               ('holder posts in the module sockets', 'modulo_vasca_v64', 'scatola_v64', 'running', Roi(Point(0, 0).buffer(200), -88.5, -72.0))]),
    dict(id='latch_retention', title='latch stop with the shell on: free drop onto the release-button shaft',
         kind='drop', moving=['linguetta_sicura_v63'], static=['chiocciola_v63', 'pulsante_v611', 'guscio_v64'], max_drop=1.0),
    # --- dosing: unit upright, from above ---
    dict(id='gate_plate_in', title='gate plate drops into the bowl (and lifts out for cleaning)', moving=['piastra_gate_v62'],
         static=['chiocciola_v63', 'albero_v6', 'colonna_v63', 'linguetta_sicura_v63', 'guscio_v64'], path=lift(45),
         fits=[('gate plate rim in the bowl', 'piastra_gate_v62', 'chiocciola_v63', 'running', ann(50, 56, 27.7, 31))]),
    dict(id='disc_in', title='dosing disc drops onto the shaft tang (and lifts out for cleaning)', moving=['disco_v61'],
         static=['chiocciola_v63', 'piastra_gate_v62', 'albero_v6', 'colonna_v63', 'linguetta_sicura_v63', 'guscio_v64'], path=lift(70),
         fits=[('shaft in the disc sleeve', 'disco_v61', 'albero_v6', 'running', ann(0, 7.5, 6, 23.9)),
               ('shaft tang in the disc pocket', 'disco_v61', 'albero_v6', 'running', ann(0, 6.0, 24.1, 29.4))]),
    dict(id='window_plate_in', title='window plate drops in above the disc (and lifts out)', moving=['piastra_finestra_v62'],
         static=['chiocciola_v63', 'disco_v61', 'albero_v6', 'linguetta_sicura_v63', 'guscio_v64'], path=lift(25),
         fits=[('window plate rim in the bowl', 'piastra_finestra_v62', 'chiocciola_v63', 'running', ann(53, 58, 36, 66))]),
    dict(id='disc_turns', title='disc and shaft turn a full turn between the plates', kind='motion', moving=['disco_v61', 'albero_v6'],
         static=['chiocciola_v63', 'piastra_gate_v62', 'piastra_finestra_v62', 'colonna_v63'], keys=[dict(rz=0), dict(rz=360)]),
    # --- flange set (on the bench, frame = hung pose) ---
    dict(id='dowel_in', title='steel dowel into the lower plate (held by the upper plate later)', moving=['dowel'], static=['flangia_piano_v63'],
         path=lift(15), fits=[('dowel in the lower plate', 'dowel', 'flangia_piano_v63', 'located', near(0, 0, 3.0, 67.4, 69.6))]),
    dict(id='ring_on', title='interlock ring snaps on under the lower plate: peg up through the entry notch, then to OPEN',
         moving=['anello_saracinesca_v63'], static=['flangia_piano_v63'],
         path=[dict(off=[0, 0, -40], rz=RING_NOTCH_OFF), dict(off=[0, 0, 0], rz=RING_NOTCH_OFF), dict(off=[0, 0, 0], rz=0)],
         allow=[('anello_saracinesca_v63', 'flangia_piano_v63', BARB, SNAP_MAX, SNAP_MIN)],
         fits=[('ring tongue in its groove, inner wall', 'anello_saracinesca_v63', 'flangia_piano_v63', 'running', ann(84.0, 85.75, 66.2, 68.7)),
               ('ring tongue in its groove, outer wall', 'anello_saracinesca_v63', 'flangia_piano_v63', 'running', ann(85.75, 88.0, 68.0, 68.7)),
               ('ring tongue | groove lip over the peg slot', 'anello_saracinesca_v63', 'flangia_piano_v63', 'running', ann(85.75, 87.5, 66.2, 67.7, -50, 70)),
               ('ring peg in the arc slot', 'anello_saracinesca_v63', 'flangia_piano_v63', 'running', near(*PEG_XY, 2.6, 68.9, 70.1))]),
    dict(id='blade_on', title='gate blade onto the dowel and the ring peg', moving=['saracinesca_v63'],
         static=['flangia_piano_v63', 'anello_saracinesca_v63', 'dowel'], path=lift(20),
         fits=[('blade pivot notch on the dowel', 'saracinesca_v63', 'dowel', 'running', near(0, 0, 3.0)),
               ('ring peg in the slot of the blade arm', 'saracinesca_v63', 'anello_saracinesca_v63', 'running', near(*ARM_XY, 3.0, 70.2, 73.4))]),
    dict(id='upper_plate_on', title='upper flange plate on (3 locating pins), gate at mid-stroke', moving=['flangia_alta_v63'],
         static=['flangia_piano_v63', 'anello_saracinesca_v63', 'saracinesca_v63', 'dowel'], path=lift(25),
         pose={'anello_saracinesca_v63': CLOSED / 2, 'saracinesca_v63': CLOSED / 2},
         fits=[(f'upper-plate pin {i + 1} in the lower plate', 'flangia_alta_v63', 'flangia_piano_v63', 'located', near(x, y, 2.6, 67.6, 69.6))
               for i, (x, y) in enumerate(FPIN_XY)]
         + [('blade in the pocket of the upper plate (mid-stroke)', 'flangia_alta_v63', 'saracinesca_v63', 'running', None)]),
    dict(id='collar_on', title='funnel collar into the upper plate (2 pins)', moving=['colletto_v6'],
         static=['flangia_alta_v63', 'flangia_piano_v63', 'saracinesca_v63'], path=lift(30),
         fits=[('collar pins in the upper plate', 'colletto_v6', 'flangia_alta_v63', 'located', ann(0, 200, 75.4, 77.6))]),
    dict(id='gate_stroke', title='gate ring and blade: OPEN -> CLOSED -> OPEN between the plates', kind='motion',
         moving=['anello_saracinesca_v63', 'saracinesca_v63'], static=['flangia_piano_v63', 'flangia_alta_v63', 'dowel'],
         keys=[dict(rz=0), dict(rz=CLOSED), dict(rz=0)], stops=True,
         allow=[('saracinesca_v63', 'flangia_alta_v63', STOPS, 0.0)]),
    dict(id='ring_captive', title='ring cannot drop off in service (any gate angle, blade and upper plate on)', kind='captive',
         moving=['anello_saracinesca_v63'], static=['flangia_piano_v63'], peg=near(0, 0, 0)),
    # --- bayonet (whole unit into the flange set, gate CLOSED) ---
    dict(id='bayonet', title='unit rises into the flange set at -30 deg and twists +30 deg to lock (gate CLOSED)', moving=list(UNIT),
         static=list(FLANGE) + ['colletto_v6'], pose={'anello_saracinesca_v63': CLOSED, 'saracinesca_v63': CLOSED},
         path=[dict(off=[0, 0, -80], rz=-LOCK_TWIST), dict(off=[0, 0, 0], rz=-LOCK_TWIST), dict(off=[0, 0, 0], rz=0)],
         allow=[('linguetta_sicura_v63', 'flangia_piano_v63', NUB, 2.0)],
         fits=[('bowl rim tongue in the flange groove', 'chiocciola_v63', 'flangia_piano_v63', 'running', ann(58, 62.3, 66.2, 69)),
               ('bayonet lugs inside the flange skirt', 'chiocciola_v63', 'flangia_piano_v63', 'running', ann(64.5, 68, 55.8, 60.4)),
               ('bowl wall inside the flange hooks', 'chiocciola_v63', 'flangia_piano_v63', 'running', ann(61, 64, 52.2, 55.3))]),
    dict(id='gate_with_unit', title='gate OPEN <-> CLOSED with the unit hung', kind='motion', moving=['anello_saracinesca_v63', 'saracinesca_v63'],
         static=['flangia_piano_v63', 'flangia_alta_v63', 'dowel', 'chiocciola_v63', 'guscio_v64', 'pulsante_v611', 'linguetta_sicura_v63',
                 'albero_v6', 'disco_v61', 'piastra_finestra_v62', 'colletto_v6'],
         keys=[dict(rz=CLOSED), dict(rz=0)],
         allow=[('saracinesca_v63', 'flangia_alta_v63', STOPS, 0.0)]),
    dict(id='button_press', title='release button pressed in its bore (gate CLOSED)', moving=['pulsante_v611'],
         static=['guscio_v64'], path=[dict(off=[0, 0, 0]), dict(off=list(-BTN_STROKE * U_BTN))], axis='button'),
    # --- groups built alone on the bench (assembly guide) ---
    dict(id='hub_in_bay', title='hub into the empty servo bay from the open side: past the cradle 1 mm off centre, then into the hole in the deck',
         moving=['mozzo_v6'], static=['scatola_v64'], path=[dict(off=[0, 1, -60]), dict(off=[0, 1, -1]), dict(off=[0, 0, -1]), dict(off=[0, 0, 0])],
         # first-layer flare at the edge of the deck hole only: removed by hand, and the guide says so
         allow=[('mozzo_v6', 'scatola_v64', ann(7, 10.5, -30.3, -29.7), 0.35)],
         hand_work='break the first-layer edge of the round hole in the deck of the servo bay (0.4 mm)'),
    dict(id='servo_in_bay', title='servo into its cradle from the open side, its spline into the hub (the spline is a bought part and is not checked)',
         moving=['servo'], static=['scatola_v64'], path=lift(-60)),
    dict(id='hub_with_servo', title='(why the hub goes in first) hub already on the servo, from the open side: must be blocked by the cradle', kind='blocked',
         moving=['mozzo_v6'], static=['scatola_v64'], path=lift(-60)),
    dict(id='hub_turns', title='hub turns a full turn in the deck of the servo bay', kind='motion', moving=['mozzo_v6'], static=['scatola_v64'], keys=[dict(rz=0), dict(rz=360)]),
    dict(id='disc_turns_alone', title='disc turned by hand between the plates, without the shaft: it rests on the gate plate', moving=['disco_v61'],
         static=['chiocciola_v63', 'piastra_gate_v62', 'piastra_finestra_v62'], path=[dict(off=[0, 0, -0.5], rz=0), dict(off=[0, 0, -0.5], rz=360)]),
    dict(id='hub_after_servo', title='(why the hub goes in first) hub from the tower side onto a servo already in the bay: must be blocked by the deck', kind='blocked',
         moving=['mozzo_v6'], static=['scatola_v64'], path=lift(40)),
    dict(id='speaker_in', title='speaker ring and speaker into the collar on the floor of the module tub (past the rim 2.5 mm away from the back wall, then down into the collar)',
         moving=['modulo_anello_speaker_v64', 'altoparlante'], static=['modulo_vasca_v64'],
         path=[dict(off=[2.5, 0, 80]), dict(off=[2.5, 0, 45]), dict(off=[0.6, 0, 45]), dict(off=[0.6, 0, 4]), dict(off=[0, 0, 4]), dict(off=[0, 0, 0])],
         # not a designed snap: the edge is sanded by hand, and the guide says so
         allow=[('modulo_anello_speaker_v64', 'modulo_vasca_v64', near(33.0, -10.0, 13.6, -99.6, -95.0), 0.25)],
         hand_work='sand the outer edge of the speaker ring until it drops into its collar'),
    dict(id='board_in', title='50 x 70 board into its slots in the module tub (from the top)', moving=['scheda'],
         static=['modulo_vasca_v64', 'modulo_anello_speaker_v64', 'altoparlante'], path=lift(70)),
    dict(id='lid_on', title='module lid onto the tub (from the top)', moving=['modulo_coperchio_v64'],
         static=['modulo_vasca_v64', 'scheda', 'modulo_anello_speaker_v64', 'altoparlante'], path=lift(30),
         fits=[('lid on the rim of the tub', 'modulo_coperchio_v64', 'modulo_vasca_v64', 'located', None)]),
    dict(id='backlash', title='play of the coupling servo hub > shaft > disc', kind='backlash', moving=['albero_v6'], static=['mozzo_v6', 'disco_v61'],
         joints=[('hub', 'mozzo_v6', ann(0, 6.5, -33.4, -26.8)), ('disc', 'disco_v61', ann(0, 6.5, 24.2, 29.4))]),
    dict(id='seat_scan', title='every pair of printed parts at the seat: gap >= 0.30 as printed, or a listed fit', kind='scan', moving=UNIT + FLANGE + ['colletto_v6'], static=[]),
]

# gaps below RUN_MIN at the seat that are right: (part, part, region, lowest gap as printed, why)
ALL_OVER = Roi(Point(0, 0).buffer(400), desc='everywhere')
SEAT_FITS = [
    ('chiocciola_v63', 'guscio_v64', ALL_OVER, 0.15, 'shell wall against the bowl base: does not move, 3 screws'),
    ('chiocciola_v63', 'linguetta_sicura_v63', SPRING, -SNAP_MAX, 'latch side springs'),
    ('chiocciola_v63', 'linguetta_sicura_v63', FOOT, 0.15, 'latch foot, radially: depth of the slot'),
    ('guscio_v64', 'pulsante_v611', ann(0, 74.7), 0.0, 'collar of the release button on its stop (the latch spring pushes it there)'),
    ('modulo_vasca_v64', 'modulo_coperchio_v64', ALL_OVER, LOC_MIN, 'module lid: located, 5 screws'),
    ('flangia_piano_v63', 'flangia_alta_v63', ALL_OVER, LOC_MIN, 'locating pins, 4 wood screws'),
    ('flangia_piano_v63', 'dowel', ALL_OVER, LOC_MIN, 'dowel: located, captive between the plates'),
    ('flangia_alta_v63', 'dowel', ALL_OVER, LOC_MIN, 'dowel: located'),
    ('flangia_alta_v63', 'colletto_v6', ALL_OVER, LOC_MIN, 'collar pins: located, held by the shelf'),
    ('flangia_piano_v63', 'anello_saracinesca_v63', ann(86.0, 87.7, 65.9, 68.0), LOC_MIN, 'lips of the spring fingers under the ring barb (they give way)'),
    ('flangia_alta_v63', 'saracinesca_v63', STOPS, 0.0, 'blade edges at the end stops of the gate'),
]


# =====================================================================================
# sections and print growth
# =====================================================================================
def plane_basis(n):
    """(n, e1, e2), right-handed: Z sections use x, y; a horizontal normal uses e2 = Z up"""
    n = np.asarray(n, float) / np.linalg.norm(n)
    if abs(n[2]) > 0.99:
        return n, np.array([1.0, 0, 0]), np.cross(n, np.array([1.0, 0, 0]))
    e2 = np.array([0, 0, 1.0]) - n[2] * n
    e2 /= np.linalg.norm(e2)
    return n, np.cross(e2, n), e2


def to_polys(path2d):
    try:
        pg = [q for q in path2d.polygons_full if q is not None and q.area > 1e-6]
    except Exception:
        pg = []
    return unary_union(pg).buffer(0) if pg else None


def mesh_sections(m, n, heights):
    """{height: shapely geometry in the plane basis (e1, e2)} of mesh m cut by planes normal to n at the given heights"""
    n, e1, e2 = plane_basis(n)
    T = np.eye(4)
    T[:3, 0], T[:3, 1], T[:3, 2] = e1, e2, n
    Ti = np.linalg.inv(T)
    mm = m.copy()
    mm.apply_transform(Ti)                       # plane frame: x = e1, y = e2, z = n
    zs = np.asarray(heights, float)
    lo, hi = mm.bounds[0, 2], mm.bounds[1, 2]
    zs = zs[(zs > lo) & (zs < hi)]
    out = {}
    if not len(zs):
        return out
    paths = mm.section_multiplane(plane_origin=[0, 0, 0], plane_normal=[0, 0, 1], heights=zs)
    for z, p in zip(zs, paths):
        if p is None:
            continue
        g = to_polys(p)
        if g is None or g.is_empty:
            continue
        M = p.metadata.get('to_3D') if hasattr(p, 'metadata') else None
        if M is not None and not (np.allclose(M[:2, :2], np.eye(2)) and np.allclose(M[:2, 3], 0)):
            g = affinity.affine_transform(g, [M[0, 0], M[0, 1], M[1, 0], M[1, 1], M[0, 3], M[1, 3]])
        out[round(float(z), 4)] = g.simplify(0.002, preserve_topology=True)
    return out


def _ellipse_grow(g, d_out, d_in, ang, s):
    """grow exterior rings by d_out and holes by d_in (both >= 0) with an ellipse of semi-axes d along the in-plane direction
    perpendicular to ang and d*s along ang (s = 1: circle)"""
    if g is None or g.is_empty:
        return g
    if s < 0.999:
        s = max(s, 0.02)
        g = affinity.rotate(g, -ang, origin=(0, 0), use_radians=False)
        g = affinity.scale(g, 1.0 / s, 1.0, origin=(0, 0))
    polys = [g] if g.geom_type == 'Polygon' else [q for q in getattr(g, 'geoms', []) if q.geom_type == 'Polygon']
    res = []
    for q in polys:
        ext = Polygon(q.exterior).buffer(d_out, join_style=1, resolution=8)
        holes = [Polygon(r).buffer(-d_in, join_style=1, resolution=8) for r in q.interiors]
        holes = [h for h in holes if not h.is_empty]
        res.append(ext.difference(unary_union(holes)) if holes else ext)
    out = unary_union(res)
    if s < 0.999:
        out = affinity.scale(out, s, 1.0, origin=(0, 0))
        out = affinity.rotate(out, ang, origin=(0, 0), use_radians=False)
    return out


def grow_section(g, up, n, e1, e2, h, bed, f=1):
    """as-printed section: exterior +GROW_OUT, holes -GROW_HOLE, + EFOOT within EFOOT_BAND of the bed plane (up . X = bed); all x f"""
    if up is None:
        return g
    up = np.asarray(up, float)
    pin = up - (up @ n) * n                       # print Z projected into the section plane
    k = float(np.linalg.norm(pin))
    if k < 1e-3:
        ang, s = 0.0, 1.0
    else:
        ang = math.degrees(math.atan2(pin @ e2, pin @ e1))
        s = math.sqrt(max(0.0, 1.0 - k * k))
    base = _ellipse_grow(g, f * GROW_OUT, f * GROW_HOLE, ang, s)
    # first-layer band: points X of the plane with bed <= up . X <= bed + EFOOT_BAND
    c0 = (up @ n) * h                             # up . X = c0 + (pin . e1) x + (pin . e2) y
    a, b = float(pin @ e1), float(pin @ e2)
    if k < 1e-3:
        if bed <= c0 <= bed + EFOOT_BAND:
            return _ellipse_grow(g, f * (GROW_OUT + EFOOT), f * (GROW_HOLE + EFOOT), ang, s)
        return base
    # strip a x + b y in [bed - c0, bed - c0 + band]: build it as a long thin rectangle
    L = 1000.0
    d0 = (bed - c0) / k
    strip = sbox(d0, -L, d0 + EFOOT_BAND / k, L)
    strip = affinity.rotate(strip, math.degrees(math.atan2(b, a)), origin=(0, 0))
    band = g.intersection(strip)
    if band.is_empty or band.area < 1e-6:
        return base
    return unary_union([base, _ellipse_grow(band, f * (GROW_OUT + EFOOT), f * (GROW_HOLE + EFOOT), ang, s)])


class Part:
    def __init__(self, name, mesh, kind, up, bodies=None):
        self.name, self.mesh, self.kind = name, mesh, kind
        self.bodies = bodies or [mesh]                    # colour / band bodies: sectioned one by one, then united
        self.up = None if up is None else np.asarray(up, float) / np.linalg.norm(up)
        self.bed = None if self.up is None else float((mesh.vertices @ self.up).min())
        self._sec = {}

    def sections(self, n=(0, 0, 1), printed=False):
        """printed: False = as designed, True (1) = with the print allowances, 2 = with twice the allowances"""
        printed = int(printed)
        key = (tuple(np.round(n, 6)), printed)
        if key not in self._sec:
            nn, e1, e2 = plane_basis(n)
            lo, hi = (self.mesh.vertices @ nn).min(), (self.mesh.vertices @ nn).max()
            k0, k1 = math.floor((lo - Z0) / DZ) - 1, math.ceil((hi - Z0) / DZ) + 1
            hs = Z0 + DZ * np.arange(k0, k1 + 1)
            if printed:
                base = self.sections(n, False)
                if self.kind != 'printed':
                    self._sec[key] = base
                else:
                    self._sec[key] = {h: grow_section(g, self.up, nn, e1, e2, h, self.bed, int(printed)) for h, g in base.items()}
            else:
                per = [mesh_sections(b, nn, hs) for b in self.bodies]
                out = {}
                for d in per:
                    for h, g in d.items():
                        out.setdefault(h, []).append(g)
                self._sec[key] = {h: (v[0] if len(v) == 1 else unary_union(v).buffer(0)) for h, v in out.items()}
                expected = int(np.sum((hs > lo) & (hs < hi)))
                if len(self._sec[key]) < 0.8 * expected:     # a silent sectioning failure would make every check meaningless
                    raise RuntimeError(f'{self.name}: only {len(self._sec[key])} of {expected} sections (is rtree installed?)')
        return self._sec[key]


def load_parts(asm, names):
    out = {}
    for nm in names:
        files, kind, up, _ = PARTS[nm]
        ms = [trimesh.load(os.path.join(asm, f), process=True) for f in files]
        m = trimesh.util.concatenate(ms) if len(ms) > 1 else ms[0]
        out[nm] = Part(nm, m, kind, up, ms)
    return out


def check_print_orientation(parts, stl_dir):
    """PRINT_UP against the print STL: same height along the print Z, same bed-face area"""
    res = {}
    for nm, P in parts.items():
        f = PARTS[nm][3]
        if P.kind != 'printed' or not f or not stl_dir or not os.path.exists(os.path.join(stl_dir, f)):
            continue
        pm = trimesh.load(os.path.join(stl_dir, f), process=True)
        h_print = float(pm.bounds[1, 2] - pm.bounds[0, 2])
        proj = P.mesh.vertices @ P.up
        h_asm = float(proj.max() - proj.min())
        fa = pm.area_faces[(pm.face_normals[:, 2] < -0.999) & (pm.triangles_center[:, 2] < pm.bounds[0, 2] + 0.01)].sum()
        c = P.mesh.triangles_center @ P.up
        fb = P.mesh.area_faces[(P.mesh.face_normals @ P.up < -0.999) & (c < proj.min() + 0.01)].sum()
        ok = abs(h_print - h_asm) < 0.05 and abs(fa - fb) <= 0.03 * max(fa, fb) + 1.0
        res[nm] = dict(ok=bool(ok), height_print=round(h_print, 2), height_asm=round(h_asm, 2), bed_area_print=round(float(fa), 1),
                       bed_area_asm=round(float(fb), 1))
    return res


# =====================================================================================
# sweeps
# =====================================================================================
def thickness(g):
    """thickness of an overlap region: diameter of its largest inscribed circle"""
    if g is None or g.is_empty or g.area < 1e-5:
        return 0.0
    try:
        c = shapely.maximum_inscribed_circle(g, tolerance=0.002)
        return 2.0 * c.length
    except Exception:
        return 2.0 * g.area / max(g.length, 1e-9)


def path_samples(keys, n_axis, e1, e2):
    """transforms along the path as (shift along the section normal in grid steps, in-plane dx, dy, rotation deg about the
    shaft axis). Every key offset along the normal is on the 0.25 mm grid; translations go in 0.25 mm steps over the last 8 mm
    of a segment and 0.5 mm before, rotations in 1 deg steps (2 deg on a full turn)."""
    out = []
    for a, b in zip(keys[:-1], keys[1:]):
        oa, ob = np.array(a.get('off', (0, 0, 0)), float), np.array(b.get('off', (0, 0, 0)), float)
        ra, rb = a.get('rz', 0.0), b.get('rz', 0.0)
        L, A = float(np.linalg.norm(ob - oa)), abs(rb - ra)
        if L > 0:
            d = np.r_[np.arange(0.0, max(L - 8.0, 0.0), 0.5), np.arange(max(L - 8.0, 0.0), L, DZ)]
            ts = d / L
        else:
            ts = np.linspace(0.0, 1.0, int(math.ceil(A / (2.0 if A >= 300 else 1.0))), endpoint=False)
        for t in ts:
            o = oa + t * (ob - oa)
            out.append((int(round((o @ n_axis) / DZ)), float(o @ e1), float(o @ e2), ra + t * (rb - ra)))
    o = np.array(keys[-1].get('off', (0, 0, 0)), float)
    out.append((int(round((o @ n_axis) / DZ)), float(o @ e1), float(o @ e2), keys[-1].get('rz', 0.0)))
    return out


def moved(g, dx, dy, rz):
    if rz:
        g = affinity.rotate(g, rz, origin=(0, 0))
    if dx or dy:
        g = affinity.translate(g, dx, dy)
    return g


def to3d(pt, h, n, e1, e2):
    return np.asarray(pt[0]) * e1 + np.asarray(pt[1]) * e2 + h * n


def _pieces(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == 'Polygon':
        return [g]
    return [q for q in getattr(g, 'geoms', []) if q.geom_type == 'Polygon']


_PREP = {}


def _boxes_meet(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _prep(g, owner, h, rz):
    """prepared copy of a static section (cached by its section dict, height and rotation)"""
    key = (id(owner), h, rz)
    p = _PREP.get(key)
    if p is None:
        p = _PREP[key] = shapely.prepared.prep(g)
    return p


def overlap_split(Gmov, Gsta, sample, n, e1, e2, rz_sta, roi):
    """thickest overlap of a moving part against a static part at one sample: (outside the roi, at), (inside the roi, at)"""
    k, dx, dy, rz = sample
    out_t, out_w, in_t, in_w = 0.0, None, 0.0, None
    for h, gp in Gmov.items():
        hh = round(h + k * DZ, 4)
        gs = Gsta.get(hh)
        if gs is None:
            continue
        if rz_sta:
            gs = affinity.rotate(gs, rz_sta, origin=(0, 0))
        gm = moved(gp, dx, dy, rz)
        if not _boxes_meet(gm.bounds, gs.bounds) or not _prep(gs, Gsta, hh, rz_sta).intersects(gm):
            continue
        for q in _pieces(gm.intersection(gs)):
            if q.area < 1e-5:
                continue
            t = thickness(q)
            if t <= min(out_t, in_t) and roi is not None:
                continue
            c = q.representative_point()
            X = to3d((c.x, c.y), hh, n, e1, e2)
            if roi is not None and roi(*X):
                if t > in_t:
                    in_t, in_w = t, [round(float(v), 2) for v in X]
            elif t > out_t:
                out_t, out_w = t, [round(float(v), 2) for v in X]
    return out_t, out_w, in_t, in_w


def signed_gap(Smov, Ssta, sample, n, e1, e2, roi, rz_sta=0.0):
    """smallest signed gap between two parts inside a roi: distance between their material, or minus the overlap thickness"""
    k, dx, dy, rz = sample
    best, where = None, None
    for h, gp in Smov.items():
        hh = round(h + k * DZ, 4)
        if roi is not None and not (roi.z0 <= hh <= roi.z1):
            continue
        gs = Ssta.get(hh)
        if gs is None:
            continue
        if rz_sta:
            gs = affinity.rotate(gs, rz_sta, origin=(0, 0))
        gm = moved(gp, dx, dy, rz)
        if roi is not None:
            gm, gs = gm.intersection(roi.region), gs.intersection(roi.region)
        if gm.is_empty or gs.is_empty or gm.area < 1e-6 or gs.area < 1e-6:
            continue
        if gm.distance(gs) > 3.0:
            continue
        ov = gm.intersection(gs) if gm.intersects(gs) else None
        tmax = max([thickness(q) for q in _pieces(ov) if q.area > 1e-6] or [0.0])
        if tmax > 0:
            v = -tmax
            q = max(_pieces(ov), key=lambda q: q.area)
            c = q.representative_point()
            pt = (c.x, c.y)
        else:
            v = gm.distance(gs)
            pa = shapely.ops.nearest_points(gm, gs)[0]
            pt = (pa.x, pa.y)
            if ov is not None and v == 0.0:         # touching without overlap (a shared face): measure the separated rest
                v = 0.0
        if best is None or v < best:
            best, where = float(v), [round(float(x), 2) for x in to3d(pt, hh, n, e1, e2)]
    return best, where


# =====================================================================================
# step runners
# =====================================================================================
def axis_of(step):
    if step.get('axis') == 'button':
        return U_BTN
    return np.array([0, 0, 1.0])


def _zrange(P, n):
    v = P.mesh.vertices @ n
    return float(v.min()), float(v.max())


def run_sweep(step, parts, pose):
    n = axis_of(step)
    nn, e1, e2 = plane_basis(n)
    keys = [dict(off=[0, 0, 0], rz=k['rz']) for k in step['keys']] if step.get('kind') == 'motion' else step['path']
    samples = path_samples(keys, nn, e1, e2)
    ks = [s_[0] for s_ in samples]
    allow = step.get('allow') or []
    rows, ok = [], True
    for mv in step['moving']:
        Pm = parts[mv]
        if Pm.kind == 'soft':
            continue
        rz0 = pose.get(mv, 0.0)
        zm = _zrange(Pm, nn)
        for st in step['static']:
            Ps = parts[st]
            if Ps.kind == 'soft':
                continue
            zs = _zrange(Ps, nn)
            if zm[1] + max(ks) * DZ < zs[0] - 1 or zm[0] + min(ks) * DZ > zs[1] + 1:
                continue                                   # never at the same height along the path
            Sm, Gm = Pm.sections(n, False), Pm.sections(n, True)
            Ss, Gs = Ps.sections(n, False), Ps.sections(n, True)
            rzs = pose.get(st, 0.0)
            al = [a_ for a_ in allow if a_[0] == mv and a_[1] == st]
            roi, lim = (al[0][2], al[0][3]) if al else (None, None)
            need = al[0][4] if al and len(al[0]) > 4 else None
            if len(al) > 1:
                roi = Roi(unary_union([a_[2].region for a_ in al]), min(a_[2].z0 for a_ in al), max(a_[2].z1 for a_ in al),
                          '; '.join(a_[2].desc for a_ in al))
            path_w, seat = (0.0, 0.0, None), (0.0, 0.0, None)
            dc_max, dc_at, dc_nom = 0.0, None, 0.0
            for i_, s_ in enumerate(samples):
                s2 = (s_[0], s_[1], s_[2], s_[3] + rz0)
                tp, wp, tin, win = overlap_split(Gm, Gs, s2, nn, e1, e2, rzs, roi)
                if tin > dc_max:
                    dc_max, dc_at = tin, win
                if need is not None and tin > 0:
                    dc_nom = max(dc_nom, overlap_split(Sm, Ss, s2, nn, e1, e2, rzs, roi)[2])
                tn = overlap_split(Sm, Ss, s2, nn, e1, e2, rzs, roi)[0] if tp > TOL else 0.0
                if i_ == len(samples) - 1:
                    seat = (tn, tp, wp)
                elif tp > path_w[1]:
                    path_w = (tn, tp, wp)
            bad = path_w[1] > TOL or seat[1] > TOL
            r = dict(moving=mv, static=st, path_nominal=round(path_w[0], 3), path_printed=round(path_w[1], 3), path_at=path_w[2],
                     seat_nominal=round(seat[0], 3), seat_printed=round(seat[1], 3), seat_at=seat[2])
            if al:
                r['designed_contact'] = dict(where=roi.desc, limit=lim, max_printed=round(dc_max, 3), at=dc_at, max_nominal=None if need is None else round(dc_nom, 3))
                bad |= dc_max > lim + MEAS_TOL or (need is not None and dc_nom < need - MEAS_TOL)
            r['ok'] = not bad
            ok &= not bad
            rows.append(r)
    return ok, rows, len(samples)


def run_fits(step, parts, pose):
    n = axis_of(step)
    nn, e1, e2 = plane_basis(n)
    out, ok = [], True
    for label, a, b, kind, roi in step.get('fits', []):
        Pa, Pb = parts[a], parts[b]
        samp = (0, 0.0, 0.0, pose.get(a, 0.0))
        rzb = pose.get(b, 0.0)
        gn, wn = signed_gap(Pa.sections(n, False), Pb.sections(n, False), samp, nn, e1, e2, roi, rzb)
        gp, wp = signed_gap(Pa.sections(n, True), Pb.sections(n, True), samp, nn, e1, e2, roi, rzb)
        g2 = None
        if kind == 'running':                       # and a printer twice as bad must still run
            g2 = signed_gap(Pa.sections(n, 2), Pb.sections(n, 2), samp, nn, e1, e2, roi, rzb)[0]
            good = gp is not None and gp >= RUN_MIN - MEAS_TOL and g2 >= -MEAS_TOL
        elif kind == 'located':
            good = gp is not None and LOC_MIN - MEAS_TOL <= gp <= LOC_MAX + MEAS_TOL
        elif kind == 'shallow':
            good = gp is not None and gp >= RUN_MIN / 2 - MEAS_TOL
        else:
            raise ValueError(kind)
        ok &= good
        out.append(dict(fit=label, moving=a, static=b, kind=kind, nominal=None if gn is None else round(gn, 3), nominal_at=wn,
                        printed=None if gp is None else round(gp, 3), printed_at=wp, printed_twice_as_bad=None if g2 is None else round(g2, 3), ok=bool(good),
                        band={'running': f'>= +{RUN_MIN:.2f}', 'located': f'+{LOC_MIN:.2f} .. +{LOC_MAX:.2f}', 'shallow': f'>= +{RUN_MIN / 2:.2f}'}[kind]))
    return ok, out


def run_drop(step, parts):
    """free downward travel of a part (nominal geometry) before it rests on one of the static parts: a positive stop exists
    when the part cannot drop further than the limit"""
    mv = parts[step['moving'][0]]
    n = np.array([0, 0, 1.0])
    nn, e1, e2 = plane_basis(n)
    Gm = mv.sections(n, False)
    for k in range(1, int(10.0 / DZ) + 1):
        for st in step['static']:
            Gs = parts[st].sections(n, False)
            t = overlap_split(Gm, Gs, (-k, 0.0, 0.0, 0.0), nn, e1, e2, 0.0, SPRING)[0]      # the side springs do not count
            if t > TOL:
                drop = max(0.0, (k - 1) * DZ)
                ok = drop <= step['max_drop']
                return ok, [dict(free_drop_mm=drop, limit=step['max_drop'], stopped_by=st, at=overlap_split(
                    Gm, Gs, (-k, 0.0, 0.0, 0.0), nn, e1, e2, 0.0, SPRING)[1], ok=bool(ok))]
    return False, [dict(free_drop_mm='> 10', limit=step['max_drop'], ok=False)]


def run_captive(step, parts):
    """in service the ring cannot drop: at every gate angle of the stroke its peg, lowered 1 mm, runs into the lower plate
    (the peg sits over the groove, away from the entry notch). The snap barb is left out (it holds the ring as well)."""
    ring, plate = parts['anello_saracinesca_v63'], parts['flangia_piano_v63']
    n = np.array([0, 0, 1.0])
    nn, e1, e2 = plane_basis(n)
    peg = {h: g.intersection(Point(*PEG_XY).buffer(2.0)) for h, g in ring.sections(n, False).items() if h > 68.0}
    peg = {h: g for h, g in peg.items() if not g.is_empty}
    Sp = plate.sections(n, False)
    rows, ok = [], True
    for a in np.arange(0.0, CLOSED - 0.01, -1.0):
        t = overlap_split(peg, Sp, (-4, 0.0, 0.0, float(a)), nn, e1, e2, 0.0, None)[0]
        held = t > 0.15                            # the gap under the peg is 2.8, the peg d 3.0 (0.8 more hold as printed)
        ok &= held
        rows.append((float(a), round(t, 3)))
    worst = min(rows, key=lambda r: r[1])
    return ok, [dict(min_hold_mm=worst[1], at_gate_deg=worst[0], angles=len(rows), ok=bool(ok))]


def run_stops(parts):
    """blade stops in the upper-plate pocket: free turn past OPEN and past CLOSED (deg, nominal); the peg must stay >= 2 deg
    from the entry notch at the OPEN stop"""
    n = np.array([0, 0, 1.0])
    nn, e1, e2 = plane_basis(n)
    S, Up = parts['saracinesca_v63'].sections(n, False), parts['flangia_alta_v63'].sections(n, False)
    res = {}
    for name, start, sgn in (('past_open_deg', 0.0, 1.0), ('past_closed_deg', CLOSED, -1.0)):
        res[name] = None
        for d in np.arange(0.0, 15.01, 0.25):
            if overlap_split(S, Up, (0, 0.0, 0.0, start + sgn * d), nn, e1, e2, 0.0, None)[0] > 0.05:
                res[name] = float(d)
                break
    res['peg_to_notch_deg_at_stop'] = None if res['past_open_deg'] is None else RING_NOTCH_OFF - res['past_open_deg']
    ok = res['past_closed_deg'] is not None and res['peg_to_notch_deg_at_stop'] is not None and res['peg_to_notch_deg_at_stop'] >= 2.0
    res['ok'] = bool(ok)
    return ok, [res]


def run_backlash(step, parts):
    """turn the shaft in its pockets until the tang touches: play either way from the centred position, per joint and summed"""
    n = np.array([0, 0, 1.0])
    nn, e1, e2 = plane_basis(n)
    res = {}
    for mode, lab in ((0, 'nominal'), (1, 'printed')):
        tot = 0.0
        for name, part, roi in step['joints']:
            S = {h: g.intersection(roi.region) for h, g in parts[step['moving'][0]].sections(n, mode).items() if roi.z0 <= h <= roi.z1}
            P = parts[part].sections(n, mode)
            play = next((float(a) for a in np.arange(0.1, 45.0, 0.1) if overlap_split(S, P, (0, 0.0, 0.0, float(a)), nn, e1, e2, 0.0, None)[0] > TOL), 45.0)
            res[f'{name}_{lab}'] = round(play, 1)
            tot += play
        res[f'total_{lab}'] = round(tot, 1)
    ok = res['total_printed'] <= BACKLASH_MAX + 0.1 and res['total_nominal'] < 20.0
    return ok, [dict(backlash_deg_either_way=res, limit_printed=BACKLASH_MAX, ok=bool(ok))]


def run_scan(step, parts):
    """every pair of printed parts (and the dowel) at the seat, as printed: gaps below RUN_MIN outside the regions of SEAT_FITS fail"""
    n = np.array([0, 0, 1.0])
    nn, e1, e2 = plane_basis(n)
    names = [p for p in step['moving'] if parts[p].kind == 'printed' or p == 'dowel']
    rows, ok = [], True
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            fits = [f for f in SEAT_FITS if {f[0], f[1]} == {a, b}]
            A, B = parts[a].sections(n, 1), parts[b].sections(n, 1)
            worst, at, listed = None, None, {}
            for h in set(A) & set(B):
                ga, gb = A[h], B[h]
                if ga.distance(gb) >= RUN_MIN - MEAS_TOL:
                    continue
                act = [f for f in fits if f[2].z0 <= h <= f[2].z1]
                for f in act:
                    g, w = signed_gap({h: ga}, {h: gb}, (0, 0, 0, 0), nn, e1, e2, f[2])
                    if g is not None and g < listed.get(f[4], (9e9,))[0]:
                        listed[f[4]] = (round(g, 3), f[3], w)
                if act:
                    R = unary_union([f[2].region for f in act])
                    ga, gb = ga.difference(R), gb.difference(R)
                if ga.is_empty or gb.is_empty:
                    continue
                g, w = signed_gap({h: ga}, {h: gb}, (0, 0, 0, 0), nn, e1, e2, None)
                if g is not None and g < RUN_MIN - MEAS_TOL and (worst is None or g < worst):
                    worst, at = round(g, 3), w
            good = worst is None and all(v[0] >= v[1] - MEAS_TOL for v in listed.values())
            ok &= good
            if worst is not None or listed:
                rows.append(dict(pair=f'{a} | {b}', unlisted_gap=worst, at=at, listed={k: v[0] for k, v in listed.items()}, ok=bool(good)))
    return ok, rows


# =====================================================================================
def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--asm', default=os.path.join(HW, 'assembly'))
    ap.add_argument('--stl', default=os.path.join(HW, 'plates', 'stl'))
    ap.add_argument('--only', nargs='*')
    ap.add_argument('--json')
    ap.add_argument('--no-print-check', action='store_true', help='skip the print-orientation check against the print STLs')
    a = ap.parse_args()
    t0 = time.time()
    steps = [s for s in BUILD_STEPS if not a.only or any(s['id'].startswith(o) for o in a.only)]
    need = sorted({p for s in steps for p in s.get('moving', []) + s.get('static', [])} |
                  ({'saracinesca_v63', 'flangia_alta_v63', 'anello_saracinesca_v63', 'flangia_piano_v63'}
                   if any(s.get('stops') or s.get('kind') == 'captive' for s in steps) else set()))
    parts = load_parts(a.asm, need)
    report = dict(asm=os.path.abspath(a.asm), allowances=dict(outer_per_side=GROW_OUT, hole_per_side=GROW_HOLE, first_layer=EFOOT,
                  first_layer_band=EFOOT_BAND, running_min=RUN_MIN, located=[LOC_MIN, LOC_MAX], snap_max=SNAP_MAX, section_pitch=DZ), steps=[])
    po = {} if a.no_print_check else check_print_orientation(parts, a.stl)
    report['print_orientation'] = po
    all_ok = all(v['ok'] for v in po.values())
    for nm, v in po.items():
        if not v['ok']:
            print(f'PRINT ORIENTATION MISMATCH {nm}: {v}')
    for s in steps:
        t1 = time.time()
        pose = s.get('pose', {})
        kind = s.get('kind', 'path')
        if kind == 'drop':
            ok, rows = run_drop(s, parts)
            fits_ok, fits, nsamp = True, [], 0
        elif kind == 'captive':
            ok, rows = run_captive(s, parts)
            fits_ok, fits, nsamp = True, [], 0
        elif kind in ('backlash', 'scan'):
            ok, rows = (run_backlash if kind == 'backlash' else run_scan)(s, parts)
            fits_ok, fits, nsamp = True, [], 0
        elif kind == 'blocked':                     # the order constraint holds: this path must collide (as printed)
            _, rows, nsamp = run_sweep(s, parts, pose)
            worst = max([r['path_printed'] for r in rows] or [0.0])
            ok = worst > TOL
            rows = [dict(blocked=ok, worst_overlap_printed=round(worst, 3), at=[r['path_at'] for r in rows if r['path_printed'] == worst][:1])]
            fits_ok, fits = True, []
        else:
            ok, rows, nsamp = run_sweep(s, parts, pose)
            if s.get('stops'):
                ok2, r2 = run_stops(parts)
                ok &= ok2
                rows += [dict(stops=r2[0])]
            fits_ok, fits = run_fits(s, parts, pose)
        st_ok = ok and fits_ok
        all_ok &= st_ok
        report['steps'].append(dict(id=s['id'], title=s['title'], kind=kind, ok=bool(st_ok), moving=s.get('moving', []), static=s.get('static', []),
                                    hand_work=s.get('hand_work'), samples=nsamp, contacts=rows, fits=fits,
                                    seconds=round(time.time() - t1, 1)))
        print(f"{'PASS' if st_ok else 'FAIL'}  {s['id']:16s} {s['title']}  ({time.time() - t1:.0f} s)", flush=True)
        for r in rows:
            if 'stops' in r:
                print(f"      stops: {r['stops']}")
            elif 'free_drop_mm' in r or 'min_hold_mm' in r or 'blocked' in r or 'pair' in r or 'backlash_deg_either_way' in r:
                print(f'      {r}')
            elif not r['ok'] or r.get('designed_contact'):
                dc = r.get('designed_contact')
                print(f"      {'ok ' if r['ok'] else 'BAD'} {r['moving']} vs {r['static']}: path {r['path_nominal']:.2f} / {r['path_printed']:.2f} "
                      f"at {r['path_at']}; seat {r['seat_nominal']:.2f} / {r['seat_printed']:.2f} at {r['seat_at']}"
                      + (f"; designed contact {dc['max_printed']:.2f} (limit {dc['limit']}, nominal {dc['max_nominal']}) at {dc['at']}" if dc else ''))
        for f in fits:
            print(f"      {'ok ' if f['ok'] else 'BAD'} fit {f['fit']}: nominal {f['nominal']} / as printed {f['printed']} ({f['band']})" + (f", twice as bad {f['printed_twice_as_bad']}" if f['printed_twice_as_bad'] is not None else '') + f" at {f['printed_at']}")
    # the assembly guide (site/assembly/) accepts this report only for the same meshes
    report['meshes'] = {f: hashlib.sha256(open(os.path.join(a.asm, f), 'rb').read()).hexdigest() for p in need for f in PARTS[p][0]}
    report['ok'] = bool(all_ok)
    report['seconds'] = round(time.time() - t0, 1)
    if a.json:
        with open(a.json, 'w') as fh:
            json.dump(report, fh, indent=1, default=lambda o: o.tolist() if isinstance(o, np.ndarray) else str(o))
    print(('ALL STEPS PASS' if all_ok else 'SOME STEPS FAIL') + f' ({report["seconds"]:.0f} s)')
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
