"""Vocabulary of the assembly guide: part ids and names (Italian, English, German), chapters, and the helpers of the step files.

The steps are in groups.py (each group built alone on an empty bench) and joining.py (joining them, and the shelf).
Paths are not written there: a mover takes its path from a step of hardware/cad/check_assembly_paths.py, so the animation
is the verified path ('show' only shortens where it starts). build_guide.py refuses to build when a step has no passing
check and no stated reason for having none.

Frame: millimetres, Z up, shaft axis at x = y = 0, hung pose, gate OPEN. 'flip' draws a step upside down.
Close-up = boolean crop of the real meshes. Crop frame: origin o, u = direction at angle a, t = a + 90 deg, z up; the kept
box is u x t x z and the cut face is the upper t face ('t') or a z face ('z0', 'z1').
Highlights (A = the part that moves, B = the part it meets): predicates on the face centroid in the assembled frame."""
import math

import numpy as np
import check_assembly_paths as C

LOW, UP, RING, BLADE = 'flangia_piano_v63', 'flangia_alta_v63', 'anello_saracinesca_v63', 'saracinesca_v63'
BOWL, LATCH, BTN, SHELL = 'chiocciola_v63', 'linguetta_sicura_v63', 'pulsante_v611', 'guscio_v64'
SHAFT, HUB, TOWER, CHUTE, COLLAR = 'albero_v6', 'mozzo_v6', 'colonna_v63', 'scivolo_v611', 'colletto_v6'
OUTP, DISC, INP, PIN, BAY, CAP = 'piastra_gate_v62', 'disco_v61', 'piastra_finestra_v62', 'dowel', 'scatola_v64', 'fondello_v64'
TUB, LID, SPK = 'modulo_vasca_v64', 'modulo_coperchio_v64', 'modulo_anello_speaker_v64'
CLOSED, NOTCH, LA, PEG = C.CLOSED, C.RING_NOTCH_OFF, C.LATCH_A, C.PEG_XY


def T(it, en, de):
    return dict(it=it, en=en, de=de)


def ray(r, a, z=0.0):
    return [r * math.cos(math.radians(a)), r * math.sin(math.radians(a)), z]


def rxy(r, a):
    return ray(r, a)[:2]


NP = rxy(C.PEG_R, C.PEG_ANG + NOTCH)
FP = list(C.FPIN_XY[2])
FPA = math.degrees(math.atan2(FP[1], FP[0]))


def up(dz):
    return [dict(off=[0, 0, dz]), dict(off=[0, 0, 0])]


def out(r, a):
    return [dict(off=ray(r, a)), dict(off=[0, 0, 0])]


def M(ids, path, a=None, b=None, show=None):
    """a mover: part ids, then the id of a check (its path, or the keys a:b of it) or explicit keys"""
    return dict(ids=ids, path=path, a=a, b=b, show=show)


# ---- highlight predicates: f(x, y, z, r, ang, nr, nz) on arrays ----
def at(px, py, r0, r1, z0, z1):
    return lambda x, y, z, r, a, nr, nz: (np.hypot(x - px, y - py) > r0) & (np.hypot(x - px, y - py) < r1) & (z > z0) & (z < z1)


def rz(r0, r1, z0, z1, a0=-181, a1=181, side=True):
    return lambda x, y, z, r, a, nr, nz: (r > r0) & (r < r1) & (z > z0) & (z < z1) & (a > a0) & (a < a1) & ((np.abs(nz) < 0.8) | (not side))


def flat(d, z0, z1):
    """the two flats of the shaft tang, or of the slot it goes into"""
    return lambda x, y, z, r, a, nr, nz: (np.abs(np.abs(y) - d) < 0.12) & (z > z0) & (z < z1) & (np.abs(nz) < 0.5) & (r < 7.5)


def bore(r0, r1, d0):
    """round surface about the axis of the release button, farther out than d0"""
    u = C.U_BTN
    return lambda x, y, z, r, a, nr, nz: (np.hypot(x * u[1] - y * u[0], z - 46.5) > r0) & (np.hypot(x * u[1] - y * u[0], z - 46.5) < r1) & (x * u[0] + y * u[1] > d0)


def whole(x, y, z, r, a, nr, nz):
    return z > -1e9


def notch_hi(x, y, z, r, a, nr, nz):
    return at(*NP, 1.5, 2.6, 66.0, 70.2)(x, y, z, r, a, nr, nz) & (np.abs(nz) < 0.9)


def ledge_hi(x, y, z, r, a, nr, nz):
    return (r > 83.5) & (r < 88.0) & (z > 68.6) & (z < 69.1) & (nz > 0.8)


def stem(x, y, z, r, a, nr, nz):
    """top of the button stem, under the latch"""
    return (z > 49.5) & (z < 50.3) & (r < 71.5) & (nz > 0.5)


def holds(x, y, z, r, a, nr, nz):
    """tooth of the latch that rests on the stem"""
    return (z > 49.8) & (z < 51.6) & (nz < -0.5) & (r > 60.4)


PEG_HI = at(*PEG, 0, 1.62, 68.75, 73.2)
ARM_HI = at(*PEG, 1.6, 2.8, 70, 74)
BARB_HI = rz(86.4, 87.8, 67.6, 68.95, side=False)
LIP_HI = rz(86.5, 87.4, 66.0, 67.85)

# ---- items that are not in the PARTS table of the check: TPU parts, and bought parts of the viewer set ----
SOFT = {'labbro_ombra': 'labbro_ombra_v611.stl', 'guarn_bordo': 'guarnizione_baionetta_v61.stl', 'guarn_piano': 'guarnizione_piano_v5_v63pos.stl',
        'labbro_scivolo': 'labbro_scivolo_v611.stl', 'labbri_pettine': 'labbro_pettine_v62_x4.stl', 'passacavo': 'passacavo_v63.stl',
        'guarn_fondello': 'guarnizione_fondello_v64.stl', 'guarn_modulo': 'modulo_guarnizione_v64.stl'}
BOUGHT = {'or_albero': 'oring_shaft_9x2', 'or_faccia': 'oring_face_24x2', 'or_pulsante': 'oring_btn_14x1_5', 'or_viti': 'oring_3x1', 'or_fondello': 'oring_3x1_cap',
          'or_coperchio': 'oring_3x1_lid', 'or_luce': 'oring_5x1_lightpipe', 'viti_servo': 'm3x8_servo', 'viti_fondello': 'pt_k30x12_cap', 'viti_coperchio': 'pt_k30x10_lid',
          'viti_modulo': 'm3x16_module_lock', 'viti_legno': 'wood_5x35', 'inserti_servo': 'inserts_servo', 'inserti_colonnine': 'inserts_holder', 'sfiato': 'vent_patch_eptfe',
          'ramo_12v': 'harness_12v', 'ramo_servo': 'harness_servo', 'coda': 'harness_tail', 'giunzione': 'harness_splice_y', 'fascetta_coda': 'cable_tie_harness', 'jr': 'jr_3p_junction',
          'cavo_servo': 'servo_lead_in_bay', 'spina_m8': 'plug_m8_5p_angled', 'presa_m8': 'socket_m8_5p', 'm8_alto': 'connector_m8_ip67', 'cavo_12v': 'cable_12v_supply',
          'fascetta': 'cable_tie', 'pulsante_pannello': 'switch_12mm_ip67', 'guide_luce': 'lightpipes_5mm', 'led': 'leds_3mm', 'membrana': 'membrane_acoustic_ip67', 'esp32': 'esp32_wrover_stack'}
BOUGHT = {k: f'bought_{v}.stl' for k, v in BOUGHT.items()}

NAME = {
    LOW: T('flangia inferiore', 'lower flange', 'unterer Flansch'), UP: T('flangia superiore', 'upper flange', 'oberer Flansch'),
    RING: T('anello della saracinesca', 'gate ring', 'Schieberring'), BLADE: T('lama della saracinesca', 'gate blade', 'Schieberblatt'),
    COLLAR: T('colletto', 'funnel collar', 'Trichterkragen'), PIN: T('spina 4 × 6', 'dowel 4 × 6', 'Stift 4 × 6'),
    BOWL: T('vasca dosatore', 'bowl', 'Schale'), LATCH: T('linguetta', 'latch', 'Lasche'), BTN: T('pulsante di sgancio', 'release button', 'Entriegelungsknopf'),
    SHELL: T('guscio', 'shell', 'Hülle'), SHAFT: T('albero', 'shaft', 'Welle'), HUB: T('mozzo', 'hub', 'Nabe'), TOWER: T('torre', 'tower', 'Turm'),
    CHUTE: T('scivolo', 'chute', 'Rutsche'), OUTP: T('piastra OUT', 'OUT plate', 'OUT-Platte'), INP: T('piastra FOOD IN', 'FOOD IN plate', 'FOOD-IN-Platte'),
    DISC: T('disco', 'disc', 'Scheibe'), BAY: T('vano servo', 'servo bay', 'Servofach'), CAP: T('fondello', 'cap', 'Boden'),
    TUB: T('vasca del modulo', 'module tub', 'Modulwanne'), LID: T('coperchio del modulo', 'module lid', 'Moduldeckel'),
    SPK: T('anello dell’altoparlante', 'speaker ring', 'Lautsprecherring'),
    'labbro_ombra': T('bordino', 'skirt lip', 'Schürzenlippe'), 'guarn_bordo': T('labbro del bordo', 'rim seal', 'Randlippe'),
    'guarn_piano': T('guarnizione del ripiano', 'shelf gasket', 'Regalbrett-Dichtung'), 'labbro_scivolo': T('labbro dello scivolo', 'chute lip', 'Rutschenlippe'),
    'labbri_pettine': T('labbri a pettine', 'comb lips', 'Kammlippen'), 'passacavo': T('passacavo', 'grommet', 'Kabeltülle'),
    'guarn_fondello': T('labbro del vano servo', 'bay lip seal', 'Servofachlippe'), 'guarn_modulo': T('guarnizione del modulo', 'module gasket', 'Moduldichtung'),
    'servo': T('servo', 'servo', 'Servo'), 'vite_mozzo': T('vite M3 × 8', 'screw M3 × 8', 'Schraube M3 × 8'),
    'viti_m3x40': T('3 viti M3 × 40', '3 screws M3 × 40', '3 Schrauben M3 × 40'), 'inserti_ciotola': T('3 inserti M3', '3 M3 inserts', '3 M3-Einsätze'),
    'pressacavo': T('pressacavo M12', 'M12 gland', 'Verschraubung M12'), 'viti_scivolo': T('2 viti PT K30 × 10', '2 screws PT K30 × 10', '2 Schrauben PT K30 × 10'),
    'viti_guscio': T('3 viti PT K30 × 12', '3 screws PT K30 × 12', '3 Schrauben PT K30 × 12'), 'scheda': T('scheda 50 × 70', 'board 50 × 70', 'Platine 50 × 70'),
    'altoparlante': T('altoparlante', 'speaker', 'Lautsprecher'), 'or_albero': T('2 O-ring 9 × 2', '2 O-rings 9 × 2', '2 O-Ringe 9 × 2'),
    'or_faccia': T('O-ring 24 × 2', 'O-ring 24 × 2', 'O-Ring 24 × 2'), 'or_pulsante': T('O-ring 14 × 1,5', 'O-ring 14 × 1.5', 'O-Ring 14 × 1,5'),
    'or_viti': T('2 O-ring 3 × 1', '2 O-rings 3 × 1', '2 O-Ringe 3 × 1'), 'or_fondello': T('4 O-ring 3 × 1', '4 O-rings 3 × 1', '4 O-Ringe 3 × 1'),
    'or_coperchio': T('5 O-ring 3 × 1', '5 O-rings 3 × 1', '5 O-Ringe 3 × 1'), 'or_luce': T('2 O-ring 5 × 1', '2 O-rings 5 × 1', '2 O-Ringe 5 × 1'),
    'viti_servo': T('4 viti M3 × 8 con rondella', '4 screws M3 × 8 with washers', '4 Schrauben M3 × 8 mit Scheiben'),
    'viti_fondello': T('4 viti PT K30 × 12', '4 screws PT K30 × 12', '4 Schrauben PT K30 × 12'), 'viti_coperchio': T('5 viti PT K30 × 10', '5 screws PT K30 × 10', '5 Schrauben PT K30 × 10'),
    'viti_modulo': T('2 viti M3 × 16', '2 screws M3 × 16', '2 Schrauben M3 × 16'), 'viti_legno': T('4 viti da legno 5 mm', '4 wood screws 5 mm', '4 Holzschrauben 5 mm'),
    'inserti_servo': T('4 inserti M3', '4 M3 inserts', '4 M3-Einsätze'), 'inserti_colonnine': T('2 inserti M3', '2 M3 inserts', '2 M3-Einsätze'),
    'sfiato': T('sfiato adesivo', 'vent patch', 'Belüftungs-Patch'), 'ramo_12v': T('ramo 12 V', '12 V branch', '12-V-Zweig'), 'ramo_servo': T('ramo del servo', 'servo branch', 'Servozweig'),
    'coda': T('coda del cablaggio', 'harness tail', 'Kabelbaum-Ende'), 'giunzione': T('giunzione a Y', 'Y splice', 'Y-Spleiß'),
    'fascetta_coda': T('fascetta 2,5 × 100', 'cable tie 2.5 × 100', 'Kabelbinder 2,5 × 100'), 'jr': T('connettore JR', 'JR connector', 'JR-Stecker'),
    'cavo_servo': T('cavetto del servo', 'servo lead', 'Servokabel'), 'spina_m8': T('spina M8 a 90°', 'angled M8 plug', 'M8-Winkelstecker'),
    'presa_m8': T('presa M8 (J1)', 'M8 socket (J1)', 'M8-Buchse (J1)'), 'm8_alto': T('connettore M8 12 V', 'M8 12 V connector', 'M8-Stecker 12 V'),
    'cavo_12v': T('cavo 12 V', '12 V cable', '12-V-Kabel'), 'fascetta': T('fascetta 3,6 × 140', 'cable tie 3.6 × 140', 'Kabelbinder 3,6 × 140'),
    'pulsante_pannello': T('pulsante del pannello', 'panel button', 'Bedientaster'), 'guide_luce': T('2 guide luce', '2 light pipes', '2 Lichtleiter'), 'led': T('2 LED', '2 LEDs', '2 LEDs'),
    'membrana': T('membrana acustica', 'acoustic membrane', 'Akustikmembran'), 'esp32': T('ESP32 (ingombro)', 'ESP32 (envelope)', 'ESP32 (Hüllmaß)'), 'mensola': T('mensola', 'shelf', 'Regalbrett'),
}
PEG_N, RING_N = T('perno', 'peg', 'Zapfen'), T('anello', 'ring', 'Ring')

CH = [
    dict(id='g', name=T('Gruppo saracinesca', 'Gate group', 'Schiebergruppe'), sub=T('due flange, anello, lama, colletto', 'two flanges, ring, blade, collar', 'zwei Flansche, Ring, Blatt, Kragen')),
    dict(id='d', name=T('Gruppo albero', 'Drive group', 'Antriebsgruppe'), sub=T('albero nella torre, 3 O-ring', 'shaft in the tower, 3 O-rings', 'Welle im Turm, 3 O-Ringe')),
    dict(id='s', name=T('Vano servo', 'Servo bay', 'Servofach'), sub=T('inserti, mozzo, servo', 'inserts, hub, servo', 'Einsätze, Nabe, Servo')),
    dict(id='b', name=T('Vasca dosatore', 'Bowl', 'Schale'), sub=T('linguetta, scivolo, piastre, disco', 'latch, chute, plates, disc', 'Lasche, Rutsche, Platten, Scheibe')),
    dict(id='l', name=T('Guscio e sgancio', 'Shell and release', 'Hülle und Entriegelung'), sub=T('pulsante nel guscio', 'button in the shell', 'Knopf in der Hülle')),
    dict(id='k', name=T('Fondello', 'Cap', 'Boden'), sub=T('due labbri in TPU', 'two TPU lips', 'zwei TPU-Lippen')),
    dict(id='m', name=T('Modulo elettronico', 'Electronics module', 'Elektronikmodul'), sub=T('pannello, prova d’acqua, scheda', 'panel, water test, board', 'Bedienfeld, Wassertest, Platine')),
    dict(id='u', name=T('Unire i gruppi', 'Join the groups', 'Gruppen verbinden'), sub=T('solo dopo i capitoli 1–7', 'only after chapters 1–7', 'erst nach Kapitel 1–7')),
    dict(id='f', name=T('Sotto la mensola', 'Under the shelf', 'Unter das Brett'), sub=T('forare, fissare, agganciare', 'drill, fix, hang', 'bohren, befestigen, einhängen')),
]

S = []


def step(**k):
    d = dict(static=[], mv=[], show=None, ghost=[], pose={}, see=[], cus=[], needs=[], labels=[], hi=[], checks=[], skip=None, unchecked={}, view=(35, 30),
             flip=False, kind='step', ifnot=None, fit=None, zoom=1, focus=None, explode=None, link=None)
    unknown = set(k) - set(d) - {'id', 'title', 'hold', 'do', 'expect'}
    if unknown:
        raise SystemExit(f'{k["id"]}: unknown keys {unknown}')
    d.update(k)
    S.append(d)
