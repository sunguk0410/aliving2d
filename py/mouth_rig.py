"""
Mouth from parts: the closed mouth of the model + one AI drawing of the same face with the mouth open ("ah").

  mouthmask      the open mouth's shape (never drawn), moved like mouth_inner
  mouth_inner    the whole open drawing (lips, teeth, tongue, dark inside; its pale skin left out), clipped to the
                 mask. Closing, the lips keep their shape and move together until the opening between them (its
                 dark rows, per column) is folded onto the closed line
  mouth          the model's own closed mouth: on top, fades out as the mouth opens (the open one below is solid
                 by then)
  mouthForm      corners up (+1, smile) / down (-1), the mouth a little wider when smiling

The open drawing is aligned to the model's source picture on the face around the mouth (translation), so its
pixels land where the closed mouth is.
"""
import os
import sys

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

sys.path.insert(0, os.path.dirname(__file__))
from rig import Part  # noqa: E402


def load(path, size):
    return np.asarray(Image.open(path).convert('RGB').resize(size[::-1], Image.LANCZOS)).astype(np.float32) / 255.0


def align(src, opn, keep):
    """Translation that puts `opn` on `src`, measured on `keep` (the face around the mouth)."""
    g = lambda a: cv2.cvtColor((a * 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    warp = np.eye(2, 3, dtype=np.float32)
    try:
        _, warp = cv2.findTransformECC(g(src), g(opn), warp, cv2.MOTION_TRANSLATION,
                                       (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5), keep.astype(np.uint8), 5)
    except cv2.error:
        pass
    H, W = src.shape[:2]
    return cv2.warpAffine(opn, warp, (W, H), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE), warp


def open_mouth_mask(src, opn, cx, cy, w, skin):
    """The open mouth (outline + inside): pixels that changed and are not skin, around the closed mouth."""
    H, W = src.shape[:2]
    x0, x1 = int(cx - 1.4 * w), int(cx + 1.4 * w)
    y0, y1 = int(cy - 0.8 * w), int(cy + 1.8 * w)
    box = np.zeros((H, W), bool)
    box[max(0, y0):y1, max(0, x0):x1] = True
    diff = np.abs(opn - src).max(-1)
    off_skin = np.linalg.norm(opn - skin, axis=-1) > 0.10
    m = box & (diff > 0.08) & off_skin
    m = ndi.binary_closing(m, iterations=3)
    m = ndi.binary_opening(m, iterations=1)
    lab, n = ndi.label(m)
    if n == 0:
        return None
    sizes = ndi.sum(m, lab, range(1, n + 1))
    # the biggest piece that overlaps the mouth's column
    best = max(range(n), key=lambda i: sizes[i] * (1 if (lab[:, int(cx)] == i + 1).any() else 0.1))
    return ndi.binary_fill_holes(lab == best + 1)


def columns(mask):
    H, W = mask.shape
    top = np.full(W, np.nan)
    bot = np.full(W, np.nan)
    for x in np.nonzero(mask.any(0))[0]:
        c = np.nonzero(mask[:, x])[0]
        top[x], bot[x] = c.min(), c.max()
    ok = ~np.isnan(top)
    xs = np.arange(W)
    return np.interp(xs, xs[ok], top[ok]), np.interp(xs, xs[ok], bot[ok]), xs[ok].min(), xs[ok].max()


def at(a, x):
    return a[np.clip(np.round(x).astype(int), 0, len(a) - 1)]


def add_mouth(rig, src_path, open_path, grid=8):
    byname = {p.name: p for p in rig.parts}
    mouth, face = byname.get('mouth'), byname.get('face')
    if mouth is None or face is None:
        return rig
    H, W = rig.size
    src, opn = load(src_path, (H, W)), load(open_path, (H, W))
    mm = mouth.rgba[..., 3] > 0.3
    if mm.sum() < 3:
        return rig
    ys, xs = np.nonzero(mm)
    cx, cy, w = xs.mean(), ys.mean(), max(8.0, xs.max() - xs.min())
    keep = (face.rgba[..., 3] > 0.9).astype(np.uint8)
    keep[int(cy - w):int(cy + 2 * w), int(cx - 1.6 * w):int(cx + 1.6 * w)] = 0
    opn, _ = align(src, opn, keep)
    ring = ndi.binary_dilation(mm, iterations=int(w * 0.6)) & ~ndi.binary_dilation(mm, iterations=3) & (face.rgba[..., 3] > 0.9)
    skin = np.median(src[ring], axis=0)
    M = open_mouth_mask(src, opn, cx, cy, w, skin)
    if M is None or M.sum() < 30:
        return rig
    top, bot, ox0, ox1 = columns(M)
    # the closed line: the model's mouth layer, per column (its middle), held at its ends past the corners
    cl = np.full(W, np.nan)
    for x in np.nonzero(mm.any(0))[0]:
        c = np.nonzero(mm[:, x])[0]
        cl[x] = (c.min() + c.max()) / 2
    ok = ~np.isnan(cl)
    closed = np.interp(np.arange(W), np.arange(W)[ok], cl[ok])
    cw = xs.max() - xs.min()
    ocx, ow = (ox0 + ox1) / 2, max(1.0, ox1 - ox0)
    sw = min(1.0, (cw + 2) / ow)                      # closed width / open width
    # AI open mouths tend to be drawn big (an "O" rather than a relaxed "ah"): fully open = about 1.15 x the
    # closed width, scaled about the middle of the upper lip so the drawing keeps its proportions
    k_open = float(np.clip(1.15 * cw / ow, 0.45, 1.0))
    anchor_y = float(np.interp(ocx, np.arange(W), top))

    def make(name, alpha, rgb):
        rgba = np.zeros((H, W, 4), np.float32)
        rgba[..., :3] = rgb
        rgba[..., 3] = alpha
        return Part(name, rgba, None, grid)

    soft = lambda m: np.clip(ndi.gaussian_filter(m.astype(np.float32), 0.6) * 1.3, 0, 1)

    # the drawing's skin is not the model's (a lighter or warmer tone): taken along at the lips' outer edge it
    # rings the open mouth in a pale halo. Only the drawing's lip and mouth shapes are used; where its pixels look
    # like its own skin, the model's face shows instead
    oring = ndi.binary_dilation(M, iterations=int(w * 0.6)) & ~ndi.binary_dilation(M, iterations=3) & (face.rgba[..., 3] > 0.9)
    skin_o = np.median(opn[oring], axis=0) if oring.sum() > 20 else skin
    notskin = np.clip((np.linalg.norm(opn - skin_o, axis=-1) - 0.05) / 0.08, 0, 1)
    # nor anything lighter than the model's own skin there (the drawing's pale rim around the lips, a highlight
    # under the lower lip): the open mouth is darker than the face everywhere but the teeth, which lie inside
    lum = lambda c: c @ np.array([0.299, 0.587, 0.114], np.float32)
    notskin *= np.clip((lum(skin) - lum(opn) + 0.01) / 0.04, 0, 1)
    core = ndi.binary_erosion(M, iterations=max(2, int(w * 0.05)))

    mask = make('mouthmask', M.astype(np.float32), 1.0)
    mask.mask_only = True
    from rig import Warp
    b = mask.warp                                    # rows enough for the lips to keep their shape while it closes
    mask.warp = Warp((b.x0, b.y0, b.x1, b.y1), b.nx, max(b.ny, 16))
    # the whole open mouth in one part (lips, teeth, inside), drawn through the mask: separate lip outlines on
    # top of it held the same lip pixels twice, and any difference between them showed as a double line
    # where the lips end and the inside begins, per column: the first and last dark row (the opening, the line
    # between the lips) - the lips keep their shape and move, only the opening between them closes
    dark = core & (lum(opn) < lum(skin) - 0.30)
    lab, n = ndi.label(ndi.binary_closing(dark, iterations=2))
    if n > 1:                                        # the inside only: not the shadow drawn under the lower lip
        sizes = ndi.sum(dark, lab, range(1, n + 1))
        dark &= lab == 1 + int(np.argmax(sizes))
    lt, lb = np.full(W, np.nan), np.full(W, np.nan)
    for x in np.nonzero(dark.any(0))[0]:
        c = np.nonzero(dark[:, x])[0]
        lt[x], lb[x] = c.min(), c.max()
    okd = ~np.isnan(lt)
    if okd.sum() >= 3:
        xs_ = np.arange(W)
        lt = ndi.median_filter(np.interp(xs_, xs_[okd], lt[okd]), 9)
        lb = ndi.median_filter(np.interp(xs_, xs_[okd], lb[okd]), 9)
    else:
        lt = lb = (top + bot) / 2
    # drawn: the opening whole (dark inside, teeth - lighter than skin), elsewhere only what is not skin-like (the
    # lips; not the drawing's pale skin or the light chin under its lower lip)
    yy = np.mgrid[0:H, 0:W][0]
    opening = (yy >= lt[None, :] - 1) & (yy <= lb[None, :] + 1) & core
    inner = make('mouth_inner', soft(ndi.binary_dilation(M, iterations=2)) * np.where(opening, 1.0, notskin), opn)
    inner.clip = 'mouthmask'
    inner.warp = mask.warp

    def disp(part, fn):
        P = part.warp.rest
        x, y = P[..., 0], P[..., 1]
        dx = (ocx + (x - ocx) * sw) - x                 # corners in to the closed width
        dy = fn(x, y)
        return np.stack([dx, dy], -1).astype(np.float32)

    # shut: the upper lip moves down until the opening's top meets the closed line, the lower lip up until the
    # opening's bottom does; the opening between folds onto the line (mask and drawing alike)
    def squeeze(x, y):
        c, t_, b_ = at(closed, x), at(lt, x), at(lb, x)
        return np.where(y <= t_, c - t_, np.where(y >= b_, c - b_ + 1, c - y))
    shut = {n: squeeze for n in ('mouthmask', 'mouth_inner')}
    def opened(part):
        P = part.warp.rest
        x, y = P[..., 0], P[..., 1]
        return np.stack([(ocx + (x - ocx) * k_open) - x, (anchor_y + (y - anchor_y) * k_open) - y], -1).astype(np.float32)

    def lens(part, Dc, Do, t=0.35, tx=0.45):
        """A little open = a lens: the corners stay pinched (opening shrinks toward them), only the middle opens."""
        P = part.warp.rest
        Pc, Po = P + Dc, P + Do
        xm = Pc[..., 0] + (Po[..., 0] - Pc[..., 0]) * tx
        ylin = Pc[..., 1] + (Po[..., 1] - Pc[..., 1]) * t
        line = np.interp(xm, np.arange(W), closed)
        half_m = (cw + (ow * k_open - cw) * tx) / 2
        u = np.clip(np.abs(xm - ocx) / max(1.0, half_m), 0, 1)
        ym = line + (ylin - line) * (1 - 0.85 * u * u)
        return (np.stack([xm, ym], -1) - P).astype(np.float32)

    for p in (mask, inner):
        Dc, Do = disp(p, shut[p.name]), opened(p)
        p.keys['mouthOpen'] = {0.0: Dc, 0.12: lens(p, Dc, Do, 0.12, 0.15), 0.35: lens(p, Dc, Do), 1.0: Do}
        if p.name != 'mouthmask':
            p.opacity = {'mouthOpen': ([0.0, 0.01, 0.04, 1.0], [0.0, 0.0, 1.0, 1.0])}
    # cross-fade the way a stack does it: the open mouth (below) is solid first, still shut to a line under the
    # closed one; then the closed mouth (on top) fades over it. Two half-transparent drawings at once show both
    # lip lines in grey
    mouth.opacity = {'mouthOpen': ([0.0, 0.04, 0.07, 1.0], [1.0, 1.0, 0.0, 0.0])}

    # the closed mouth line needs enough columns to bend into a curve (3 columns only make a V)
    b = mouth.warp
    mouth.warp = Warp((b.x0, b.y0, b.x1, b.y1), 8, 2)
    # mouth form: corners up (smile) / down, a little wider when smiling
    half = max(ow, cw) / 2
    for p in (mask, inner, mouth):
        P = p.warp.rest
        f = np.clip(np.abs(P[..., 0] - cx) / half, 0, 1.3) ** 2          # centred on the closed mouth
        k = np.stack([(P[..., 0] - cx) * 0.14, -0.34 * half * f], -1).astype(np.float32)
        p.keys['mouthForm'] = {-1.0: -k * np.array([0.3, 1.0], np.float32), 0.0: np.zeros_like(P), 1.0: k}
    i = rig.parts.index(mouth)
    rig.parts[i:i + 1] = [mask, inner, mouth]
    return rig
