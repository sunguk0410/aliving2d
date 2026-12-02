"""
Finer textures for the body-canvas parts: the rig stays on the 1280 canvas (see-through's size: the warp grids,
keyforms and masks are all measured there), only the pictures the parts are drawn with are made `t` times finer.

Where a part shows the picture it was coloured from (paint_from_source: its colour is the picture's own there),
the fine texture takes that picture enlarged 2x (base_2x.png, an outfit's outfit_2x.png), so lines and small
details come through at full size; elsewhere (under other parts, where see-through drew it) the part is enlarged
smoothly. The alpha (the part's outline) is the enlarged split. The bundle's `rect` stays in canvas units, so the
engine maps the finer texture onto the same mesh (UV 0..1 over the rect).
"""
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

from source_paint import picture_on_canvas

SCALE = 2          # texture pixels per canvas pixel
TOL = 0.06         # a part pixel this close to the picture's colour shows the picture (it was painted from it)

_cache = {}


def sources(path, size, t=SCALE):
    """(picture on the canvas, picture on the t-times canvas) - cached per picture."""
    key = (path, tuple(size), t)
    if key not in _cache:
        H, W = size
        _cache[key] = (picture_on_canvas(path, (H, W)), picture_on_canvas(path, (H * t, W * t)))
    return _cache[key]


def clear():
    _cache.clear()


def owners(specs, size):
    """{spec index: bool map} - where that part is the top one among the parts coloured from the same picture."""
    H, W = size
    top = {}
    for i, s in enumerate(specs):
        if s.get('src') and not s.get('xf'):
            top.setdefault(s['src'], np.full((H, W), -1, np.int32))[s['rgba'][..., 3] > 0.9] = i
    return {i: top[s['src']] == i for i, s in enumerate(specs) if s.get('src') and not s.get('xf')}


def _up(ch, size):
    return np.asarray(Image.fromarray(np.ascontiguousarray(ch, np.float32), 'F').resize(size, Image.BICUBIC))


def texture(rgba, owner, src, box, t=SCALE):
    """The part's texture over box (x0, y0, x1, y1, canvas pixels), t times finer: float RGBA."""
    x0, y0, x1, y1 = box
    lo = rgba[y0:y1, x0:x1]
    a = lo[..., 3]
    size = ((x1 - x0) * t, (y1 - y0) * t)
    A = np.clip(_up(a, size), 0, 1)
    pm = [_up(lo[..., c] * a, size) for c in range(3)]
    rgb = np.clip(np.stack(pm, -1) / np.maximum(A, 1e-3)[..., None], 0, 1)
    rgb[A < 1e-3] = 0
    src_lo, src_hi = sources(src, rgba.shape[:2], t)
    d = np.abs(lo[..., :3] - src_lo[y0:y1, x0:x1]).max(-1)
    w = np.clip((TOL - d) / (TOL / 2), 0, 1) * (a > 0.9) * owner[y0:y1, x0:x1]
    w = ndi.binary_erosion(w > 0.5, iterations=1) * w      # not on the very edge of what was painted
    Wt = np.clip(_up(w, size), 0, 1)[..., None]
    rgb = rgb * (1 - Wt) + src_hi[y0 * t:y1 * t, x0 * t:x1 * t] * Wt
    return np.concatenate([rgb, A[..., None]], -1)
