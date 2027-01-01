#!/usr/bin/env python3
"""
Build the assembly guide (site page assembly/) from the repository: no mesh is copied by hand.

  python site/assembly/build_guide.py OUT_DIR --check assembly-check.json     # page + lazily loaded pictures (the site)
  python site/assembly/build_guide.py OUT.html --check ... --profile P.json   # one self-contained file for another set of parts

Input: the assembled meshes of hardware/assembly/, the plates of hardware/plates/summary.json with the print STLs (size of each
part), the names of bought parts in hardware/assembly/v64_viewer.json, and the JSON report of
hardware/cad/check_assembly_paths.py (made here when --check is missing, about 2 minutes). Steps: spec.py, groups.py, joining.py;
other texts: texts.py; page: page.html.

The build stops when:
  - the report was made from other meshes, or a step names a check that is missing or failed;
  - a step has neither a check nor a stated reason ('skip') for having none;
  - a printed part that moves passes near a printed part that its checks do not include (and 'unchecked' does not say why);
  - the animation ends anywhere but at the seat of the verified path, or a check needs work by hand that the step does not mention.
Needs: numpy, scipy, trimesh, networkx, lxml, rtree, shapely >= 2.1, manifold3d, fast_simplification.
"""
import argparse
import base64
import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

import fast_simplification as fs
import manifold3d as mf
import numpy as np
import trimesh

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / 'hardware' / 'cad')]
import check_assembly_paths as C  # noqa: E402
import spec as G  # noqa: E402
import groups  # noqa: E402,F401
import joining  # noqa: E402,F401
import texts as X  # noqa: E402

LANGS = ('it', 'en', 'de')
SHOW_MAX = 45                                     # the camera frames at most this much of an approach
# display colours: black parts get different greys so that they can be told apart
COL = {G.LOW: '#59616f', G.UP: '#8d97a8', G.BOWL: '#6b7485', G.SHELL: '#4b525f', G.TOWER: '#7d8798', G.SHAFT: '#3f4652', G.HUB: '#565e6c', G.BAY: '#5f6877', G.CAP: '#7a8394', G.TUB: '#535b69',
       G.LID: '#868fa0', G.SPK: '#9aa2b1', G.RING: '#f07a1a', G.BLADE: '#2e9d4f', G.CHUTE: '#2e9d4f', G.COLLAR: '#2e9d4f', G.LATCH: '#f07a1a', G.BTN: '#f0902f', 'mensola': '#c79a63'}
TWO = {G.OUTP: ('#525a68', '#2fae58'), G.INP: ('#525a68', '#2fae58'), G.DISC: ('#f07a1a', '#1b1d22')}
SOFT_COL, BUY_COL = '#e9b90e', '#7fb3d5'
BUY_COLS = {'inserti': '#b98a3c', 'or_': '#33373f', 'ramo_12v': '#c0392b', 'ramo_servo': '#b0603a', 'coda': '#33373f', 'cavo': '#33373f', 'servo': '#33508f', 'scheda': '#3d8a4a', 'membrana': '#dfe5ee'}
LIMIT = {G.UP: 10**9, G.LOW: 10**9, G.COLLAR: 10**9, G.SHELL: 30000, G.BOWL: 30000, G.DISC: 10**9, G.OUTP: 10**9, G.INP: 10**9, G.TUB: 26000, G.LID: 20000, G.CAP: 26000, G.BAY: 18000}
HA, HB = '#ff2f92', '#00b8f0'
NAME = dict(G.NAME, labbri_out=G.T('2 labbri', '2 lips', '2 Lippen'), labbri_in=G.T('2 labbri', '2 lips', '2 Lippen'))


def die(msg):
    raise SystemExit(f'assembly guide: {msg}')


# ======================================================================= meshes
class Meshes:
    def __init__(self, asm):
        self.asm, self._l = Path(asm), {}
        self.files = {k: v[0] for k, v in C.PARTS.items()}
        self.files.update({k: [v] for k, v in {**G.SOFT, **G.BOUGHT}.items()})

    def kind(self, pid):
        if pid == 'mensola':
            return 'shelf'
        if pid in ('labbri_out', 'labbri_in') or pid in G.SOFT:
            return 'soft'
        return 'part' if pid in C.PARTS and C.PARTS[pid][1] == 'printed' else 'buy'

    def read(self, f):
        return trimesh.load(self.asm / f, process=True)

    def colour(self, pid):
        if pid in COL:
            return COL[pid]
        if self.kind(pid) == 'soft':
            return SOFT_COL
        return next((c for k, c in BUY_COLS.items() if pid.startswith(k)), BUY_COL)

    def bodies(self, pid):
        """[(mesh, colour)] of an item at its assembled position"""
        if pid not in self._l:
            if pid == 'mensola':
                bs = [(shelf(self.read(G.BOUGHT['viti_legno'])), COL[pid])]
            elif pid in ('labbri_out', 'labbri_in'):
                lips = [c for c in self.read(G.SOFT['labbri_pettine']).split(only_watertight=False) if (c.bounds[:, 2].mean() > 40) == (pid == 'labbri_in')]
                bs = [(trimesh.util.concatenate(lips), SOFT_COL)]
            elif pid in TWO:
                bs = [(self.read(f), c) for f, c in zip(self.files[pid], TWO[pid])]
            else:
                ms = [self.read(f) for f in self.files[pid]]
                bs = [(trimesh.util.concatenate(ms) if len(ms) > 1 else ms[0], self.colour(pid))]
            self._l[pid] = bs
        return self._l[pid]

    def bounds(self, pid):
        b = np.array([m.bounds for m, _ in self.bodies(pid)])
        return b[:, 0].min(0), b[:, 1].max(0)

    def radii(self, pid):
        """smallest and largest distance from the axis, on surface samples; 0 for a part that covers the axis"""
        ms = [m for m, _ in self.bodies(pid)]
        r = np.hypot(*np.concatenate([m.vertices for m in ms] + [trimesh.sample.sample_surface(m, 20000, seed=1)[0] for m in ms])[:, :2].T)
        over = any(len(m.ray.intersects_location([[0.011, 0.017, -500]], [[0, 0, 1]])[0]) for m in ms)
        return 0.0 if over else float(r.min()), float(r.max())


def shelf(screws):
    """a piece of shelf, 22 mm thick, with the 76 mm hole and the 4 pilot holes at the wood screws"""
    z0 = 78.1
    m = mf.Manifold.cube([250, 230, 22]).translate([-125, -115, z0]) - mf.Manifold.cylinder(40, 38, 38, 96).translate([27, 0, z0 - 5])
    for c in screws.split(only_watertight=False):
        x, y = c.bounds[:, :2].mean(0)
        m -= mf.Manifold.cylinder(20, 1.5, 1.5, 24).translate([float(x), float(y), z0 - 1])
    return tri(m)


def man(m):
    return mf.Manifold(mf.Mesh(vert_properties=np.asarray(m.vertices, np.float32), tri_verts=np.asarray(m.faces, np.uint32)))


def tri(M):
    o = M.to_mesh()
    return trimesh.Trimesh(np.asarray(o.vert_properties)[:, :3], np.asarray(o.tri_verts), process=True)


def pack(m):
    """16-bit positions in the box of the mesh + indices, base64"""
    v = np.asarray(m.vertices, float)
    lo, hi = v.min(0), v.max(0)
    sc = np.maximum(hi - lo, 1e-6) / 65535
    i32 = len(v) >= 65536
    return dict(lo=[round(float(x), 4) for x in lo], sc=[float(f'{x:.6g}') for x in sc], v=base64.b64encode(np.round((v - lo) / sc).astype('<u2').tobytes()).decode(),
                i=base64.b64encode(np.asarray(m.faces).astype('<u4' if i32 else '<u2').tobytes()).decode(), i32=i32)


def item(ms, pid):
    bs, tot = [], sum(len(m.faces) for m, _ in ms.bodies(pid))
    lim = LIMIT.get(pid, 20000 if ms.kind(pid) == 'part' else 9000)
    for m, c in ms.bodies(pid):
        if tot > lim:
            v, f = fs.simplify(np.asarray(m.vertices, np.float32), np.asarray(m.faces, np.int32), target_reduction=1 - lim / tot)
            m = trimesh.Trimesh(v, f, process=True)
        bs.append(dict(c=c, **pack(m)))
    return bs


def face_attr(m):
    c, n = m.triangles_center, m.face_normals
    r = np.hypot(c[:, 0], c[:, 1])
    return c[:, 0], c[:, 1], c[:, 2], r, np.degrees(np.arctan2(c[:, 1], c[:, 0])), (n[:, 0] * c[:, 0] + n[:, 1] * c[:, 1]) / np.maximum(r, 1e-9), n[:, 2]


def sub(m, k):
    return trimesh.Trimesh(m.vertices, m.faces[k], process=True) if k.any() else None


def patch(m, pred, size, skip):
    """faces selected by the predicate, on a mesh refined so that the borders are clean; moved 0.03 mm outward"""
    base = sub(m, ~skip)
    if base is None:
        return None
    v, f = trimesh.remesh.subdivide_to_size(base.vertices, base.faces, size, max_iter=14) if len(base.faces) < 30000 else (base.vertices, base.faces)
    r = trimesh.Trimesh(v, f, process=False)
    p = sub(r, np.broadcast_to(pred(*face_attr(r)), len(r.faces)) & (r.area_faces > 1e-9))
    if p is None:
        return None
    p.vertices = p.vertices + 0.03 * p.vertex_normals
    return p


def highlight(m, pred):
    """a highlight on a whole part: crop it to the box of the feature, found on surface samples, then refine"""
    p, fi = trimesh.sample.sample_surface(m, 400000, seed=1)
    n, r = m.face_normals[fi], np.hypot(p[:, 0], p[:, 1])
    k = pred(p[:, 0], p[:, 1], p[:, 2], r, np.degrees(np.arctan2(p[:, 1], p[:, 0])), (n[:, 0] * p[:, 0] + n[:, 1] * p[:, 1]) / np.maximum(r, 1e-9), n[:, 2])
    if not np.any(k):
        return None
    lo, hi = p[k].min(0) - 1.0, p[k].max(0) + 1.0
    c = tri(man(m) ^ mf.Manifold.cube((hi - lo).tolist()).translate(lo.tolist()))
    t, fn, wall = c.triangles_center, c.face_normals, np.zeros(len(c.faces), bool)
    for ax in range(3):
        for val in (lo[ax], hi[ax]):
            wall |= (np.abs(t[:, ax] - val) < 1e-3) & (np.abs(fn[:, ax]) > 0.999)
    return patch(c, pred, 1.0, wall)


def crop(ms, pid, cu, dang):
    """boolean crop of a part for a close-up: [(mesh, colour, faces on the cut, faces on any side of the box, inverse frame, eps)]"""
    o = trimesh.transform_points([np.array(cu['o'], float)], trimesh.transformations.rotation_matrix(math.radians(dang), [0, 0, 1]))[0]
    u, t, z = cu['u'], cu['t'], cu['z']
    F = trimesh.transformations.translation_matrix(o) @ trimesh.transformations.rotation_matrix(math.radians(cu['a'] + dang), [0, 0, 1])
    eps = 0.0007 * (zlib.crc32(pid.encode()) % 7 + 1)                       # no two parts share the same cut plane
    cube = mf.Manifold.cube([u[1] - u[0], t[1] - t[0] + eps, z[1] - z[0]]).translate([u[0], t[0], z[0] - o[2]]).transform(F[:3, :4])
    inv, out = np.linalg.inv(F), []
    for m, col in ms.bodies(pid):
        c = tri(man(m) ^ cube)
        if not len(c.faces):
            continue
        loc, nl, wall = trimesh.transform_points(c.triangles_center, inv), c.face_normals @ F[:3, :3], np.zeros(len(c.faces), bool)
        loc[:, 2] += o[2]
        for ax, vals in ((0, u), (1, (t[0], t[1] + eps)), (2, z)):
            for val in vals:
                wall |= (np.abs(loc[:, ax] - val) < 2e-3) & (np.abs(nl[:, ax]) > 0.999)
        cut = np.zeros(len(c.faces), bool)
        if cu['cut'] == 't':
            cut = (np.abs(loc[:, 1] - t[1] - eps) < 2e-3) & (nl[:, 1] > 0.999)
        elif cu['cut']:
            zz, sg = (z[0], -1) if cu['cut'] == 'z0' else (z[1], 1)
            cut = (np.abs(loc[:, 2] - zz) < 2e-3) & (nl[:, 2] * sg > 0.999)
        out.append((c, col, cut, wall, inv, eps, o[2]))
    return out


def edge_bars(p, inv, cu, eps, oz):
    """thin bars along the edges of a patch that lie on the cut face: the contour of the mating surface"""
    loc = trimesh.transform_points(p.vertices, inv)
    if cu['cut'] == 't':
        on = np.abs(loc[:, 1] - cu['t'][1] - eps) < 0.05
    elif cu['cut']:
        on = np.abs(loc[:, 2] + oz - (cu['z'][0] if cu['cut'] == 'z0' else cu['z'][1])) < 0.05
    else:
        return None
    e = p.edges_unique
    rad = (cu['u'][1] - cu['u'][0]) * 0.008
    bars = [trimesh.creation.cylinder(radius=rad, segment=p.vertices[q], sections=4) for q in e[on[e[:, 0]] & on[e[:, 1]]] if np.linalg.norm(p.vertices[q[0]] - p.vertices[q[1]]) > 1e-3]
    return trimesh.util.concatenate(bars) if bars else None


def light(col, f=0.55):
    c = np.array([int(col[i:i + 2], 16) for i in (1, 3, 5)])
    return '#' + ''.join(f'{int(x):02x}' for x in c + (255 - c) * f)


def pictures(ms, s):
    """highlights of the main picture and the cropped bodies of every close-up of a step"""
    H, cus = [], []
    for pid, pred, w in s['hi']:
        res = [h for m, _ in ms.bodies(pid) if (h := highlight(m, pred)) is not None]
        if not res:
            die(f'{s["id"]}: empty highlight on {pid}')
        H += [dict(ref=pid, c=HA if w == 'A' else HB, **pack(h)) for h in res]
    for cu in s['cus']:
        P = []
        for pid, dang in cu['parts']:
            for c, col, cut, wall, inv, eps, oz in crop(ms, pid, cu, dang):
                for k, kind, cc in ((~cut, 'solid', col), (cut, 'cut', light(col))):
                    b = sub(c, k)
                    if b is not None:
                        P.append(dict(ref=pid, c=cc, k=kind, **pack(b)))
                for hp, pred, w in cu.get('hi', []):
                    p = patch(c, pred, max(0.5, (cu['u'][1] - cu['u'][0]) / 22), wall | cut) if hp == pid else None
                    if p is None:
                        continue
                    P.append(dict(ref=pid, c=HA if w == 'A' else HB, k='hi', w=w, **pack(p)))
                    b = edge_bars(p, inv, cu, eps, oz)
                    if b is not None:
                        P.append(dict(ref=pid, c=HA if w == 'A' else HB, k='edge', w=w, **pack(b)))
        have = {p.get('w') for p in P}
        for w, _ in cu['key']:
            if w not in have:
                die(f'{s["id"]}: close-up "{cu["title"]["en"]}": highlight {w} is empty')
        missing = {p for p, _ in cu['parts']} - {p['ref'] for p in P}
        if missing:
            die(f'{s["id"]}: close-up "{cu["title"]["en"]}": nothing of {missing} in the box')
        cus.append(P)
    return dict(hi=H, cus=cus)


# ======================================================================= paths and verdicts
CASES = {s['id']: s for s in C.BUILD_STEPS}


def full(k):
    return dict(off=[float(x) for x in k.get('off', [0, 0, 0])], rz=float(k.get('rz', 0)))


def mover_keys(s, m):
    if isinstance(m['path'], str):
        case = CASES[m['path']]
        if m['path'] not in s['checks']:
            die(f'{s["id"]}: moves along {m["path"]}, which is not among its checks')
        ks = [full(k) for k in (case.get('path') or case['keys'])][m['a']:m['b']]
        if not set(m['ids']) & set(case['moving']):
            die(f'{s["id"]}: {m["path"]} does not move {m["ids"]}')
        if 'path' in case and m['b'] is None and (ks[-1]['rz'] % 360 or (np.abs(ks[-1]['off']).max() > 1e-9 and abs(ks[-1]['off'][2]) > 0.6 and case['id'] != 'button_press')):
            die(f'{s["id"]}: {m["path"]} does not end at the seat')
    else:
        ks = [full(k) for k in m['path']]
    if m['show'] is not None:
        ks[0]['off'] = [ks[0]['off'][0], ks[0]['off'][1], float(m['show'])]
    return ks


def boxes_meet(ms, p, q, keys, pose_p, pose_q):
    """can the box of p, swept along its keys, reach the box of q? (round boxes as soon as something is turned)"""
    if not any(k['off'][0] or k['off'][1] for k in keys + [pose_p, pose_q]):          # only up, down and round the axis: one may ring the other
        (p0, p1), (q0, q1) = ms.radii(p), ms.radii(q)
        if p0 > q1 + 1 or q0 > p1 + 1:
            return False

    def box(pid, pz):
        lo, hi = ms.bounds(pid)
        lo, hi = lo.copy(), hi.copy()
        if pz['rz']:
            r = max(float(np.hypot(m.vertices[:, 0], m.vertices[:, 1]).max()) for m, _ in ms.bodies(pid))
            lo[:2], hi[:2] = -r, r
        return lo + pz['off'], hi + pz['off']
    qlo, qhi = box(q, pose_q)
    bs = [box(p, dict(off=list(np.add(k['off'], pose_p['off'])), rz=k['rz'] + pose_p['rz'])) for k in keys]
    return any(np.all(np.minimum(a[0], b[0]) < qhi - 0.01) and np.all(np.maximum(a[1], b[1]) > qlo + 0.01) for a, b in zip(bs, bs[1:] + bs[-1:]))


def coverage(ms, s, keys):
    """every printed part that moves near a printed part must be covered by a check of the step"""
    printed = {p for p in C.PARTS if C.PARTS[p][1] == 'printed'}
    placed = [p for p in s['static'] if p in printed]
    for m, ks in zip(s['mv'], keys):
        mine = [p for p in m['ids'] if p in printed]
        for p in mine:
            for q in placed:
                if q in m['ids'] or q in s['unchecked'] or p in s['unchecked']:
                    continue
                if not boxes_meet(ms, p, q, ks, full(s['pose'].get(p, {})), full(s['pose'].get(q, {}))):
                    continue
                if not any(p in CASES[c].get('moving', []) and q in CASES[c].get('static', []) for c in s['checks']):
                    die(f'{s["id"]}: {p} moves past {q}, but no check of this step covers the pair')
        placed += mine


def number(v, d=2):
    t = f'{0.0 if abs(v) < 0.5 * 10 ** -d else v:.{d}f}'
    return dict(en=t, it=t.replace('.', ','), de=t.replace('.', ','))


def say(key, v=None, n=None, d=2):
    num = number(v, d) if v is not None else None
    return {lg: X.SAY[key][lg].format(v=num and num[lg], n=n and n[lg]) for lg in LANGS}


def fit_name(label):
    hit = [k for k in X.FIT if label.startswith(k)]
    if not hit:
        die(f'texts.py has no name for the fit "{label}"')
    return X.FIT[max(hit, key=len)]


def verdict(s, rep, before, notes):
    """verdict of a step from the report(s) of the check"""
    if not s['checks']:
        if s['skip'] not in X.SKIP:
            die(f'{s["id"]}: no check and no reason for having none')
        return dict(v='none', head=X.SKIP[s['skip']], lines=[])
    if s['skip']:
        die(f'{s["id"]}: has checks and a reason for having none')
    lines, runs, hand, n, todo = [], [], False, 0, []
    for cid in s['checks']:
        r = rep.get(cid)
        if r is None:
            die(f'{s["id"]}: the report has no check {cid}')
        if not r['ok']:
            die(f'{s["id"]}: check {cid} fails')
        declared = CASES[cid].get('hand_work')
        if declared:
            hand = True
            todo.append(declared)
        if before is not None and not before[cid]['ok'] and r['kind'] != 'scan':
            hand = True
            todo.append(f'{cid} (only passes with the work of the profile)')
            over = [max(q['path_printed'], q['seat_printed']) for q in before[cid]['contacts'] if 'path_printed' in q and not q['ok']]
            if over and max(over) >= 0.05:
                lines.append(say('hand', max(over)))
        n += r['samples']
        for f in r['fits']:
            runs.append((f['printed'], fit_name(f['fit'])))
            lines.append(say('gap', f['printed'], fit_name(f['fit'])))
        for q in r['contacts']:
            dc = q.get('designed_contact')
            if dc and dc['max_printed'] > 0.02:
                lines.append(say('hand' if declared else 'snap', dc['max_printed']))
            for k, name in (('free_drop_mm', 'drop'), ('min_hold_mm', 'hold'), ('worst_overlap_printed', 'blocked')):
                if k in q:
                    lines.append(say(name, q[k]))
            if 'backlash_deg_either_way' in q:
                lines.append(say('play', q['backlash_deg_either_way']['total_printed'], d=1))
    if hand and not (s['needs'] or notes):
        die(f'{s["id"]}: {todo}: the step does not mention this work')
    if s['needs'] and not hand:
        die(f'{s["id"]}: asks for work by hand that no check needs')
    if n:
        lines.insert(0, {lg: X.SAY['samples'][lg].format(v=n) for lg in LANGS})
    head = say('head_gap', *min(runs, key=lambda q: q[0])) if runs else (say('head_scan') if s['checks'] == ['seat_scan'] else say('head_free'))
    uniq = []
    for x in lines:
        if x not in uniq:
            uniq.append(x)
    return dict(v='hand' if hand else 'ok', head=head, lines=uniq)


def load_report(path, asm):
    rep = json.loads(Path(path).read_text(encoding='utf-8'))
    for f, h in rep.get('meshes', {}).items():
        if hashlib.sha256((Path(asm) / f).read_bytes()).hexdigest() != h:
            die(f'{path} was made from another {f}: run hardware/cad/check_assembly_paths.py again')
    used = {f for s in G.S for c in s['checks'] for p in CASES[c].get('moving', []) + CASES[c].get('static', []) for f in C.PARTS[p][0]}
    if used - set(rep.get('meshes', {})):
        die(f'{path} does not cover {sorted(used - set(rep.get("meshes", {})))}')
    return {s['id']: s for s in rep['steps']}


# ======================================================================= page data
def gallery(ms, prof):
    summary = json.loads((ROOT / 'hardware/plates/summary.json').read_text(encoding='utf-8'))
    viewer = json.loads((ROOT / 'hardware/assembly/v64_viewer.json').read_text(encoding='utf-8'))
    by_file = {p['file']: p for p in viewer['parts']}
    soft = {Path(f).stem.replace('_v63pos', '').replace('_x4', ''): k for k, f in G.SOFT.items()}
    first = {}
    for s in G.S:
        for p in (s['show'] or []) + s['static'] + [q for m in s['mv'] for q in m['ids']]:
            first.setdefault({'labbri_out': 'labbri_pettine', 'labbri_in': 'labbri_pettine'}.get(p, p), s['id'])
    out, plates = [], []
    for pl in summary['plates']:
        if pl['duplicate_of']:
            continue
        ids = []
        for p in pl['parts']:
            pid = soft.get(p['id'], p['id'])
            if pid not in X.KNOW or pid not in first:
                die(f'part {p["id"]} of plate {pl["key"]} is missing from the guide')
            size = trimesh.load(ROOT / 'hardware/plates/stl' / f'{p["id"]}_print.stl').extents
            dims = ' × '.join(f'{x:.0f}' for x in sorted(size, reverse=True))
            label = prof.get('plates', {}).get(pid)
            out.append(dict(id=pid, plate=label or pl['key'], own=bool(label), n=p['qty'], colours=p['colours'], dims=dims, know=X.KNOW[pid], first=first[pid]))
            ids.append(pid)
        plates.append(dict(key=pl['key'], parts=ids, work=X.AFTER[pl['key']]))
    bought = []
    for pid, f in {**{k: v[0][0] for k, v in C.PARTS.items() if v[1] == 'bought'}, **G.BOUGHT}.items():
        if pid in ('esp32', 'giunzione', 'cavo_servo'):
            continue
        if pid not in first:
            die(f'bought part {pid} never appears in a step')
        bought.append(dict(id=pid, know=by_file[f]['name'], first=first[pid]))
    return out, bought, plates


def lab(ls):
    return [dict(ref=q[0], p=[round(float(x), 2) for x in q[1]], t=q[2], d=[q[3], q[4]]) for q in ls]


def step_data(ms, s, rep, before, prof):
    keys = [mover_keys(s, m) for m in s['mv']]
    coverage(ms, s, keys)
    notes = prof.get('needs', {}).get(s['id'], [])
    extra = [{lg: t for lg in LANGS} if isinstance(t, str) else t for t in notes]
    moving = [p for m in s['mv'] for p in m['ids']]
    show = s['show'] or s['static'] + moving
    cus = []
    for cu in s['cus']:
        mover = cu.get('mover', next((i for i, m in enumerate(s['mv']) if set(m['ids']) & {p for p, _ in cu['parts']}), 0))
        ck = [dict(k, off=list(k['off'])) for k in keys[mover]] if keys and not cu.get('static_only') else []
        if ck and 'show' in cu:
            for k in ck[:-1]:
                if abs(k['off'][2]) > abs(cu['show']):
                    k['off'][2] = cu['show']
        if cu.get('only_turn'):
            ck = [k for k in ck if not any(k['off'])]
        cus.append(dict(title=cu['title'], note=cu.get('note'), key=cu['key'], labels=lab(cu.get('labels', [])), az=cu['cam'][0], el=cu['cam'][1], w=cu['cam'][2], target=cu['target'],
                        flip=cu.get('flip', s['flip']), pose={k: full(v) for k, v in {**s['pose'], **cu.get('pose', {})}.items()}, mover=mover, ids=s['mv'][mover]['ids'] if s['mv'] else [], keys=ck))
    return dict(id=s['id'], ch=s['id'][0], kind=s['kind'], title=s['title'], hold=s['hold'], flip=s['flip'], show=show, see=s['see'], pose={k: full(v) for k, v in s['pose'].items()},
                mv=[dict(ids=m['ids'], keys=ks) for m, ks in zip(s['mv'], keys)], view=s['view'], fit=s['fit'], zoom=s['zoom'], focus=s['focus'], explode=s['explode'], do=s['do'], expect=s['expect'],
                ifnot=s['ifnot'], needs=s['needs'] + extra, labels=lab(s['labels']), cus=cus, link=s['link'], verdict=verdict(s, rep, before, notes))


def check_texts(o, where=''):
    """every text exists in the three languages"""
    if isinstance(o, dict):
        if 'it' in o or 'en' in o:
            if set(o) != set(LANGS) or not all(isinstance(v, str) and v.strip() for v in o.values()):
                die(f'text missing in a language: {where} {o}')
            return
        for k, v in o.items():
            check_texts(v, f'{where}/{k}')
    elif isinstance(o, (list, tuple)):
        for i, v in enumerate(o):
            check_texts(v, f'{where}/{i}')


def main():
    ap = argparse.ArgumentParser(description='Build the assembly guide')
    ap.add_argument('out', type=Path, help='output folder, or an .html file for one self-contained page')
    ap.add_argument('--check', type=Path, help='report of check_assembly_paths.py --json')
    ap.add_argument('--profile', type=Path, help='JSON: another set of parts (asm, check_before, lang, start, plates, needs, after, status, head)')
    a = ap.parse_args()
    prof = json.loads(a.profile.read_text(encoding='utf-8')) if a.profile else {}
    asm = Path(prof.get('asm', ROOT / 'hardware/assembly'))
    if a.check is None:
        a.check = Path(tempfile.mkdtemp()) / 'assembly-check.json'
        print('assembly guide: running hardware/cad/check_assembly_paths.py (about 2 minutes)', flush=True)
        if subprocess.run([sys.executable, ROOT / 'hardware/cad/check_assembly_paths.py', '--asm', asm, '--json', a.check], stdout=subprocess.DEVNULL).returncode:
            die('check_assembly_paths.py reports a failed step')
    rep = load_report(a.check, asm)
    before = {s['id']: s for s in json.loads(Path(prof['check_before']).read_text(encoding='utf-8'))['steps']} if 'check_before' in prof else None
    ms = Meshes(asm)
    steps = [step_data(ms, s, rep, before, prof) for s in G.S]
    unused = {c for c in CASES if not any(c in s['checks'] for s in G.S)}
    if unused:
        die(f'checks that no step uses: {sorted(unused)}')
    gal, bought, plates = gallery(ms, prof)
    ids = sorted({p for s in steps for p in s['show']} | {g['id'] for g in gal + bought})
    missing = [p for p in ids if p not in NAME]
    if missing:
        die(f'no name for {missing}')
    meta = {}
    for p in ids:
        lo, hi = ms.bounds(p)
        meta[p] = dict(kind=ms.kind(p), c=ms.bodies(p)[0][1], lo=lo.round(2).tolist(), hi=hi.round(2).tolist(), name=NAME[p])
    chapters = [dict(c, n=i + 1) for i, c in enumerate(G.CH)]
    ui = dict(X.UI)
    if 'status' in prof:
        ui['status'] = {lg: prof['status'] for lg in LANGS}
    data = dict(ui=ui, vt=X.VERDICT, certain=X.CERTAIN, final=X.FINAL, chapters=chapters, steps=steps, items=meta, gallery=gal, bought=bought, plates=plates, lang=prof.get('lang'), start=prof.get('start', G.S[0]['id']),
                after_own=prof.get('after'))
    check_texts(data)
    single = a.out.suffix == '.html'
    pics = {f'i_{p}': item(ms, p) for p in ids}
    for s in G.S:
        if s['hi'] or s['cus']:
            pics[f's_{s["id"]}'] = pictures(ms, s)
    for s in data['steps']:
        s['pic'] = f's_{s["id"]}' in pics
    dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':'))  # noqa: E731
    page = (HERE / 'page.html').read_text(encoding='utf-8')
    lang = prof.get('lang', 'en')
    page = page.replace('<html lang="en">', f'<html lang="{lang}">').replace('<!--HEAD-->', prof.get('head', ''))
    page = re.sub(r'<title>.*?</title>', f'<title>{prof.get("title", X.UI["title"][lang] + " · Kibble Dispenser")}</title>', page)
    if single:
        page = re.sub(r'<!--SITE-->.*?<!--/SITE-->', '', page, flags=re.S)
        page = page.replace('../vendor/three-r128/three.min.js', 'https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js')
        data['pics'] = pics
    page = page.replace('__DATA__', dump(data).replace('</', '<\\/'))
    if single:
        a.out.write_text(page, encoding='utf-8')
        size = a.out.stat().st_size
    else:
        (a.out / 'mesh').mkdir(parents=True, exist_ok=True)
        (a.out / 'index.html').write_text(page, encoding='utf-8')
        for k, o in pics.items():
            (a.out / 'mesh' / f'{k}.json').write_text(dump(o), encoding='utf-8')
        size = sum(f.stat().st_size for f in a.out.rglob('*') if f.is_file())
    n = {k: sum(s['verdict']['v'] == k for s in steps) for k in ('ok', 'hand', 'none')}
    print(f'assembly guide: {a.out} ({len(steps)} steps in {len(chapters)} chapters: {n["ok"]} checked, {n["hand"]} checked after work by hand, {n["none"]} without a calculation; {size / 1e6:.1f} MB)')


if __name__ == '__main__':
    main()
