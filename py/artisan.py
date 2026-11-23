"""
Artisan-rule head angle keyforms (the way Live2D modelers think about angle X, after 925's notes):

  * the head is a cylinder (elliptic cross-section): far side narrows, near side widens a little, depth shows
    through width only (angle X moves things horizontally, never compresses height)
  * the nose sticks out -> moves more than the face; the brows sit on the brow bone -> a little more than the eyes;
    the eyes sit in sockets -> a little less
  * bangs and side hair are outside the face -> a slightly bigger shell, move a little more
  * back hair is behind the axis -> moves the other way
  * the neck stays; only its top follows the jaw a little

Every control point of every part gets a depth from these rules, then is turned about the vertical head axis:
x' = x cos t + z sin t (orthographic). Angle X = +1 turns the face toward the viewer's right.

  python py/artisan.py <psd> <out dir> [--deg 20]
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

sys.path.insert(0, os.path.dirname(__file__))
from rig import Part, Rig, load_psd  # noqa: E402

PAIRED = ('eyewhite', 'irides', 'eyelash', 'eyebrow', 'ears', 'eyewear', 'earwear')


# ---------------------------------------------------------------- left / right parts

def split_pairs(rig, cx, grid=60):
    """Paired layers (both eyes in one layer etc.) become a left and a right part, in place in the draw order."""
    out = []
    for p in rig.parts:
        if p.name not in PAIRED:
            out.append(p)
            continue
        a = p.rgba[..., 3]
        H, W = a.shape
        xx = np.arange(W)[None, :]
        for side, sel in (('r', xx < cx), ('l', xx >= cx)):    # character's right eye is on the image left
            rgba = p.rgba * sel[..., None]
            if (rgba[..., 3] > 0.5).sum() < 20:
                continue
            q = Part(f'{p.name}_{side}', rgba, None if p.depth is None else p.depth, grid)
            out.append(q)
    rig.parts = out
    return rig


# ---------------------------------------------------------------- landmarks

def centroid(m):
    ys, xs = np.nonzero(m)
    return float(xs.mean()), float(ys.mean())


def landmarks(rig):
    P = {p.name: p for p in rig.parts}
    face = P['face'].rgba[..., 3] > 0.5
    ys, xs = np.nonzero(face)
    L = {}
    if 'irides' in P:
        ir = P['irides'].rgba[..., 3] > 0.5
        lab, k = ndi.label(ir)
        sizes = ndi.sum(ir, lab, range(1, k + 1))
        big = np.argsort(sizes)[::-1][:2] + 1
        cs = sorted(centroid(lab == i) for i in big)
        L['eye_r'], L['eye_l'] = cs[0], cs[-1]
    eye_y = (L['eye_r'][1] + L['eye_l'][1]) / 2 if 'eye_r' in L else ys.min() + 0.55 * (ys.max() - ys.min())
    row = face[int(eye_y)]
    rx = np.nonzero(row)[0]
    # centre line: the nose if it is there, else midway between the eyes
    if 'nose' in P and (P['nose'].rgba[..., 3] > 0.5).sum() > 3:
        L['nose'] = centroid(P['nose'].rgba[..., 3] > 0.5)
    cx = (L['eye_r'][0] + L['eye_l'][0]) / 2 if 'eye_r' in L else (rx.min() + rx.max()) / 2
    if 'mouth' in P and (P['mouth'].rgba[..., 3] > 0.5).sum() > 3:
        L['mouth'] = centroid(P['mouth'].rgba[..., 3] > 0.5)
    # face half width at the cheeks: the widest face row between the eyes and the mouth
    y0 = int(eye_y)
    y1 = int(L['mouth'][1]) if 'mouth' in L else int(eye_y + 0.3 * (ys.max() - ys.min()))
    widths = [(np.ptp(np.nonzero(face[y])[0]) if face[y].any() else 0) for y in range(y0, max(y0 + 1, y1))]
    half = max(widths) / 2
    L.update(cx=float(cx), eye_y=float(eye_y), chin_y=float(ys.max()), top_y=float(ys.min()), half=float(half))
    return L


# ---------------------------------------------------------------- the head model

def shell(x, R, D):
    """Front surface depth of an elliptic cylinder (semi-axes R across, D in depth) at x (relative to the axis)."""
    u = np.clip(x / R, -1, 1)
    return D * np.sqrt(1 - u * u)


def part_rule(name, L):
    """(shell radius factor, depth factor, extra depth in head radii, sign) for a part.
    sign -1 = on the back of the head."""
    base = name.rsplit('_', 1)[0] if name.endswith(('_l', '_r')) else name
    return {
        'face':       (1.00, 1.00, 0.00, 1),
        'nose':       (1.00, 1.00, 0.16, 1),
        'mouth':      (1.00, 1.00, 0.04, 1),
        'mouthmask':  (1.00, 1.00, 0.04, 1),
        'mouth_inner': (1.00, 1.00, 0.02, 1),
        'mouth_upper': (1.00, 1.00, 0.04, 1),
        'mouth_lower': (1.00, 1.00, 0.04, 1),
        'eyewhite':   (1.00, 1.00, -0.05, 1),
        'irides':     (1.00, 1.00, -0.05, 1),
        'pupil':      (1.00, 1.00, -0.05, 1),
        'highlight':  (1.00, 1.00, -0.04, 1),
        'highlight2': (1.00, 1.00, -0.04, 1),
        'eyelash':    (1.00, 1.00, -0.03, 1),
        'lash_upper': (1.00, 1.00, -0.03, 1),
        'lash_lower': (1.00, 1.00, -0.03, 1),
        'lash_crease': (1.00, 1.00, -0.02, 1),
        'eyelid':     (1.00, 1.00, -0.04, 1),
        'smileeye':   (1.00, 1.00, -0.03, 1),
        'eyemask':    (1.00, 1.00, -0.05, 1),
        'eyelid_low': (1.00, 1.00, -0.04, 1),
        'eyebrow':    (1.00, 1.00, 0.04, 1),
        'eyewear':    (1.00, 1.00, 0.10, 1),
        'ears':       (1.00, 0.00, -0.10, 1),     # at the side of the head
        'earwear':    (1.00, 0.00, -0.08, 1),
        'front hair': (1.12, 1.10, 0.02, 1),
        'headwear':   (1.15, 1.15, 0.04, 1),
        'back hair':  (1.25, 1.10, 0.00, -1),
        'fx blush':   (1.00, 1.00, 0.03, 1),
        'fx gloom':   (1.00, 1.00, 0.02, 1),
        'fx tears':   (1.00, 1.00, -0.02, 1),
        'fx heart':   (1.00, 1.00, -0.05, 1),
        'fx sparkle': (1.00, 1.00, -0.04, 1),
        'fx sweat':   (1.15, 1.10, 0.05, 1),
        'fx anger':   (1.15, 1.10, 0.05, 1),
    }.get(base)


def back_hair_depth(x, y, L, R, D, rf, df):
    """Back hair (925: "the crown follows the front hair's curve; the hair hanging behind moves the other way;
    hide the change-over behind the head"): over the crown it lies on the top of the head and turns with it,
    from the eyes down it hangs behind the axis. In between it blends, hidden behind the head."""
    top, eye = L['top_y'], L['eye_y']
    w = np.clip((y - (top + 0.35 * (eye - top))) / max(1.0, 0.75 * (eye - top)), 0, 1)   # 0 crown -> 1 behind
    crown = 0.85 * shell(x, R * rf, D * df)
    behind = -shell(x, R * rf, D * df)
    return crown * (1 - w) + behind * w


def turn_disp(part, L, deg, R, D):
    """Control-point displacement of one part for a turn of `deg` degrees (angle X)."""
    pts = part.warp.rest
    x = pts[..., 0] - L['cx']
    y = pts[..., 1]
    t = np.radians(deg)
    name = part.name
    rule = part_rule(name, L)
    if rule is None:                                            # neck, clothes: the neck top follows the jaw a bit
        if name in ('neck', 'neckwear'):
            w = np.clip((L['chin_y'] + 0.15 * R - y) / (0.5 * R), 0, 1) * 0.35
            z = shell(x, R * 0.55, D * 0.5)
            dx = (x * np.cos(t) + z * np.sin(t) - x) * w
            return np.stack([dx, np.zeros_like(dx)], -1).astype(np.float32)
        return np.zeros_like(pts)
    rf, df, extra, sign = rule
    z = sign * shell(x, R * rf, D * df) + extra * R
    if name == 'back hair':
        z = back_hair_depth(x, y, L, R, D, rf, df)
    # hair hanging below the jaw: still on the head (it hangs from it), but less and less turned with distance
    if name in ('front hair', 'back hair'):
        hang = np.clip((y - L['chin_y']) / (1.2 * R), 0, 1)
        z = z * (1 - 0.6 * hang)
    dx = x * np.cos(t) + z * np.sin(t) - x
    return np.stack([dx, np.zeros_like(dx)], -1).astype(np.float32)


def nod_disp(part, L, deg, R, D):
    """Angle Y (+ = looking up): mostly a vertical shift (925: move the deformer up/down rather than reshape it),
    front features (nose, brows) more, the back of the head the other way; the head is an ellipsoid so points
    near the top / jaw get less depth. Pivot at eye level; the neck stays."""
    pts = part.warp.rest
    x = pts[..., 0] - L['cx']
    yr = pts[..., 1] - L['eye_y']
    t = np.radians(deg)
    rule = part_rule(part.name, L)
    Ry = (L['chin_y'] - L['top_y']) * 0.75
    if rule is None:
        if part.name in ('neck', 'neckwear'):                     # the top of the neck stretches with the jaw
            w = np.clip((L['chin_y'] + 0.15 * R - pts[..., 1]) / (0.5 * R), 0, 1) * 0.5
            dy = -np.sin(t) * D * 0.4 * w
            return np.stack([np.zeros_like(dy), dy], -1).astype(np.float32)
        return np.zeros_like(pts)
    rf, df, extra, sign = rule
    vy = np.sqrt(np.clip(1 - (yr / (Ry * rf)) ** 2, 0, 1))
    z = sign * shell(x, R * rf, D * df) * vy + extra * R
    if part.name == 'back hair':
        z = back_hair_depth(x, pts[..., 1], L, R, D, rf, df) * vy
    if part.name in ('front hair', 'back hair'):
        hang = np.clip((pts[..., 1] - L['chin_y']) / (1.2 * R), 0, 1)
        z = z * (1 - 0.6 * hang)
    dy = yr * np.cos(t) - z * np.sin(t) - yr
    return np.stack([np.zeros_like(dy), dy], -1).astype(np.float32)


# the neck is in front of the clothes (the back of the collar lies behind it; where the picture shows the front of
# the collar over the neck, the neck is cut there - neck_rig.py)
ORDER = ['back hair', 'legwear', 'bottomwear', 'topwear', 'neck', 'handwear', 'neckwear', 'ears', 'earwear', 'face', 'nose', 'mouth', 'fx blush',
         'eyewhite', 'irides', 'eyelash', 'eyewear', 'eyebrow', 'fx tears', 'front hair', 'headwear',
         'fx gloom', 'fx sweat', 'fx anger', 'objects']


def order_rank(p):
    b = p.name.rsplit('_', 1)[0] if p.name.endswith(('_l', '_r')) else p.name
    return ORDER.index(b) if b in ORDER else len(ORDER)


def artisan_order(rig):
    """see-through orders its layers by estimated depth, which sometimes puts the bangs under the face;
    a Live2D modeler stacks a head the same way every time."""
    rank = lambda p: ORDER.index(p.name.rsplit('_', 1)[0] if p.name.endswith(('_l', '_r')) else p.name) \
        if (p.name.rsplit('_', 1)[0] if p.name.endswith(('_l', '_r')) else p.name) in ORDER else len(ORDER)
    rig.parts.sort(key=rank)          # stable: left / right pairs keep their order


def trim_hidden_skin(rig, R):
    """The face layer goes on under the hair up to the crown (see-through paints what is hidden). Where it runs
    close to the head's outline under the hair, a turn slides it out past the hair: the artisan draws the skin
    only as far as it can ever show. Hidden face pixels within 0.12 R of the outline of face + front hair go."""
    P = {p.name: p for p in rig.parts}
    face = P.get('face')
    hair = [p for p in rig.parts if p.name == 'front hair']
    if face is None or not hair:
        return 0
    ha = np.max([p.rgba[..., 3] for p in hair], 0)
    fa = face.rgba[..., 3]
    union = (fa > 0.5) | (ha > 0.5)
    dist = ndi.distance_transform_edt(union)
    m = 0.12 * R
    cut = (ha > 0.5) & (dist < m)
    w = np.clip(dist / m, 0, 1) ** 2                       # fade, not a hard cut, toward the outline
    keep = np.where(cut, w, 1.0)
    face.rgba = face.rgba.copy()
    face.rgba[..., 3] = fa * keep
    return int(cut.sum())


# what covers an ear (the hair falls over it)
EAR_COVERS = ('front hair', 'headwear')


# what a model gets beyond the plain one (head turn X / Y, gaze, blink, smile eyes, mouth, brows): the user found the
# plain first model the most natural (2026-11-16), so these are opt-in, per job (options.json 'extras')
EXTRAS = ('physics', 'arms', 'body', 'fx', 'presets')


# how far the head turns at angleX / angleY = +-1 (degrees): kept modest - the head is one drawing (a turn past
# this shows what the picture cannot: the side of the face, the jaw leaving the neck)
TURN_X, TURN_Y = 15.0, 10.0


def build(rig, deg=TURN_X, deg_y=TURN_Y, gaze=True, mouth_src=None, mouth_open=None, smile_eyes=None, hair=None,
          ears=True, extras=(), ears_covered=None, ears_split=None):
    """mouth_src: the picture the PSD was made from; mouth_open / smile_eyes: the same picture with the mouth
    open / the eyes smiling (^ ^), drawn by AI - used as drawn states (Live2D 描き目); ears_covered: the same
    picture with the hair falling over the ears (AI), lined up on it; ears_split: its see-through PSD (the hair).
    extras: see EXTRAS ('physics' = hair sway, 'fx' = effect parts)."""
    if hair is None:
        hair = 'physics' in extras
    hidden = None
    if not ears:                                    # ears hidden under the hair (a per-character choice)
        gone = [p for p in rig.parts if p.name in ('ears', 'earwear')]
        if gone:
            hidden = np.max([p.rgba[..., 3] for p in gone], 0) > 0.05
        rig.parts = [p for p in rig.parts if p.name not in ('ears', 'earwear')]
    if mouth_src:                                   # eye whites the split left out, drawn in (eyewhite_fill.py)
        from eyewhite_fill import add_eyewhite
        from source_paint import picture_on_canvas
        add_eyewhite(rig, picture_on_canvas(mouth_src, rig.size))
    if mouth_src:                                   # visible pixels from the original picture (source_paint.py)
        from source_paint import paint_from_source, uncover, fill_hollow_face
        fill_hollow_face(rig, mouth_src)            # a face layer that is only its outline: skin inside
        uncover(rig, mouth_src)                     # the neck shows where the picture shows it
        # the ear is a part of its own on the side of the head, under the hair (it turns with the head). The picture
        # shows it between the locks, so the hair over it is not in the picture: it comes from the split of the
        # same picture drawn with the ears covered (AI; Live2D draws the hair whole). Without that split: the hair
        # there from the drawing, else see-through's (hair_cover.py) - never repainted with the picture's ear,
        # which would put a second ear on the hair.
        from hair_cover import hair_from_split, cover_ears
        taken = hair_from_split(rig, ears_split, ears_covered, EAR_COVERS)
        if not taken:
            under = cover_ears(rig, mouth_src, ears_covered, EAR_COVERS)
            if under is not None:
                hidden = under if hidden is None else hidden | under
        paint_from_source(rig, mouth_src, order_rank, keep=hidden, skip=taken)
        from source_paint import shade_hidden
        shade_hidden(rig, mouth_src, order_rank)    # the back hair behind the face: the hair's shadow tone
        from source_paint import clear_fringe
        clear_fringe(rig, mouth_src)
    L = landmarks(rig)
    trim_hidden_skin(rig, L['half'] * 1.04)
    split_pairs(rig, L['cx'])
    artisan_order(rig)
    if gaze:
        from eyes_rig import add_gaze
        from blink_rig import add_blink
        add_gaze(rig)
        add_blink(rig)
    if mouth_src and mouth_open:
        from mouth_rig import add_mouth
        add_mouth(rig, mouth_src, mouth_open)
    if mouth_src and smile_eyes:
        from drawn_eyes import add_drawn_eyes
        add_drawn_eyes(rig, mouth_src, smile_eyes)
        from drawn_eyes import SMILE_MILD, SMILE_MILD_AT
        for side in (getattr(rig, 'smile_lines', None) or {}).values():   # the open eye only smiles gently
            for which in ('upper', 'lower'):
                for p in side[which]:
                    k = p.keys.get('eyeSmile')
                    if k and 1.0 in k:
                        mild = (k[1.0] * SMILE_MILD[which]).astype(np.float32)
                        p.keys['eyeSmile'] = {0.0: k[0.0], SMILE_MILD_AT: mild, 1.0: mild}
    R = L['half'] * 1.04
    D = R * 0.95
    if gaze:                                        # expression parameters and parts (face_expr.py)
        from face_expr import add_expression_rig
        add_expression_rig(rig, L, R, fx='fx' in extras)
    if hair:
        from hair_rig import add_hair_sway
        add_hair_sway(rig, L, R)
    for p in rig.parts:
        z0 = np.zeros_like(p.warp.rest)
        p.keys['angleX'] = {-1.0: turn_disp(p, L, -deg, R, D), 0.0: z0, 1.0: turn_disp(p, L, deg, R, D)}
        p.keys['angleY'] = {-1.0: nod_disp(p, L, -deg_y, R, D), 0.0: z0, 1.0: nod_disp(p, L, deg_y, R, D)}
    return L, R, D


def save_grid(rig, out, crop):
    """3 x 3: angle Y +1 / 0 / -1 (rows) x angle X -1 / 0 / +1 (columns). Diagonals are the X and Y offsets added."""
    rows = []
    for vy in (1.0, 0.0, -1.0):
        row = [rig.render({'angleX': vx, 'angleY': vy})[crop[1]:crop[3], crop[0]:crop[2]] for vx in (-1.0, 0.0, 1.0)]
        rows.append(np.concatenate(row, 1))
    g = np.concatenate(rows, 0)
    g = cv2.resize(g, (g.shape[1] // 2, g.shape[0] // 2), interpolation=cv2.INTER_AREA)
    Image.fromarray((np.clip(g, 0, 1) * 255).astype(np.uint8)).save(os.path.join(out, 'grid.png'))


def save_sweep(rig, out, crop=None, n=9):
    H, W = rig.size
    frames = []
    for v in np.concatenate([np.linspace(0, 1, 8), np.linspace(1, -1, 16), np.linspace(-1, 0, 8)]):
        im = rig.render({'angleX': float(v)})
        if crop:
            im = im[crop[1]:crop[3], crop[0]:crop[2]]
        frames.append(Image.fromarray((np.clip(cv2.resize(im, (im.shape[1] // 2, im.shape[0] // 2), interpolation=cv2.INTER_AREA), 0, 1) * 255).astype(np.uint8)))
    frames[0].save(os.path.join(out, 'sweep.gif'), save_all=True, append_images=frames[1:], duration=60, loop=0)
    keys = [rig.render({'angleX': v}) for v in (-1.0, 0.0, 1.0)]
    if crop:
        keys = [k[crop[1]:crop[3], crop[0]:crop[2]] for k in keys]
    Image.fromarray((np.clip(np.concatenate(keys, 1), 0, 1) * 255).astype(np.uint8)).save(os.path.join(out, 'keys.png'))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('psd')
    ap.add_argument('out')
    ap.add_argument('--deg', type=float, default=TURN_X)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rig = load_psd(a.psd, grid=60)
    L, R, D = build(rig, a.deg)
    json.dump(dict(landmarks=L, R=R, D=D, parts=[p.name for p in rig.parts]), open(os.path.join(a.out, 'artisan.json'), 'w'), indent=1)
    rig.save_keys(os.path.join(a.out, 'keys.json'))
    cx, ey = int(L['cx']), int(L['eye_y'])
    s = int(R * 2.6)
    crop = (max(0, cx - s // 2), max(0, ey - int(s * 0.55)), min(rig.size[1], cx + s // 2), min(rig.size[0], ey + int(s * 0.65)))
    save_sweep(rig, a.out, crop)
    save_grid(rig, a.out, crop)
    print(json.dumps(dict(R=R, cx=L['cx'], eye_y=L['eye_y'], parts=len(rig.parts))))
