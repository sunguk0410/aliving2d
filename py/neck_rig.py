"""
The neck the way a Live2D artisan builds it, so a head turn does not look pasted on:

  1. the neck is in front of the clothes (the back of the collar lies behind it); where the picture shows the
     clothes over the neck (the front of the collar, a tie) the neck is cut away and they show
  2. the neck hidden behind the jaw carries on the shadow the picture shows under the jaw (per column, its colour
     there), so a turn uncovers the same shadow, one tone with it (it stays painted on the neck: a separate shadow
     part moving with the head looked wrong)
  3. the neck is a column: above the chin it goes on up as wide as it is under the jaw (see-through often paints
     a head shape there, which shows beside the jaw as a second face when the head turns)

  build_neck(rig, picture, order_rank)   1, 3 (before the picture's colours are painted on)
  shade_neck(rig, picture, order_rank)   2 (after)
  rig: the split with 'neck' and 'face'; picture framed like the PSD
"""
import numpy as np
from scipy import ndimage as ndi

from source_paint import picture_on_canvas

CLOTHES = ('topwear',)              # a tie, the arms: above the neck anyway
lum = lambda c: c @ np.array([0.299, 0.587, 0.114], np.float32)


def face_area(rig):
    f = next((p for p in rig.parts if p.name == 'face'), None)
    if f is None:
        return None
    m = ndi.binary_closing(f.rgba[..., 3] > 0.5, iterations=3)
    return ndi.binary_fill_holes(m)                    # a face layer that is only an outline still has its inside


def shown_of(rig, part, order_rank):
    """Where `part` is the top-most opaque layer in the front pose."""
    parts = sorted(rig.parts, key=order_rank)
    i = parts.index(part)
    above = np.zeros(part.rgba.shape[:2], bool)
    for q in parts[i + 1:]:
        if not q.mask_only:
            above |= q.rgba[..., 3] > 0.5
    return (part.rgba[..., 3] > 0.9) & ~above


def over_clothes(rig, src, neck, margin=0.04):
    """1: cut the neck where the picture shows the clothes (their colour, not the neck's)."""
    cut = np.zeros(neck.rgba.shape[:2], bool)
    d_n = np.linalg.norm(src - neck.rgba[..., :3], axis=-1)
    for q in rig.parts:
        if q.name not in CLOTHES:
            continue
        over = (neck.rgba[..., 3] > 0.3) & (q.rgba[..., 3] > 0.5)
        d_c = np.linalg.norm(src - q.rgba[..., :3], axis=-1)
        cut |= over & (d_c + margin < d_n)
    cut = ndi.binary_closing(ndi.binary_opening(cut, iterations=1), iterations=2)
    if cut.sum() >= 20:
        soft = np.clip(ndi.gaussian_filter(cut.astype(np.float32), 1.0) * 1.5, 0, 1)
        neck.rgba = neck.rgba.copy()
        neck.rgba[..., 3] *= 1 - soft
    return int(cut.sum())


def column(neck, F, shown, pad=0.06):
    """3: above the chin the neck keeps the width it has just under the jaw."""
    a = neck.rgba[..., 3]
    chin = int(np.nonzero(F.any(1))[0].max())
    rows = [y for y in range(chin + 1, a.shape[0]) if shown[y].any()]
    if len(rows) < 4:
        return 0
    top = rows[:max(3, len(rows) // 4)]                   # the upper quarter of the visible neck
    xl = np.median([np.nonzero(a[y] > 0.5)[0].min() for y in top])
    xr = np.median([np.nonzero(a[y] > 0.5)[0].max() for y in top])
    m = pad * (xr - xl)
    xx = np.arange(a.shape[1])[None, :].astype(np.float32)
    yy = np.arange(a.shape[0])[:, None]
    f = max(2.0, 0.03 * (xr - xl))
    inside = np.clip(np.minimum(xx - (xl - m), (xr + m) - xx) / f, 0, 1)
    keep = np.where(yy <= chin, inside, 1.0)
    gone = int(((a > 0.5) & (keep < 0.5)).sum())
    neck.rgba = neck.rgba.copy()
    neck.rgba[..., 3] = a * keep
    return gone


def shade_top(src, neck, F, shown, step=0.07):
    """2: the neck behind the jaw (never seen in front) in the shadow the head casts there - the tone of the dark
    under the jaw in the picture - so a turn uncovers the same shadow, not see-through's flat head shape."""
    cols = src[shown]
    if len(cols) < 50:
        return 0
    lv = lum(cols)
    lit = np.median(cols[lv >= np.quantile(lv, 0.5)], 0)
    dark = shown & (lum(src) < lum(lit) - step)
    lab, n = ndi.label(ndi.binary_closing(dark, iterations=2))
    cast = np.zeros_like(dark)
    if n:
        hit = np.unique(lab[ndi.binary_dilation(F, iterations=4) & (lab > 0)])
        cast = np.isin(lab, hit[hit > 0]) & dark          # the dark that hangs from the jaw
    tone = np.median(src[cast], 0) if cast.sum() > 20 else lit * 0.85
    hidden = (neck.rgba[..., 3] > 0.02) & ~shown & F
    if hidden.sum() < 20:
        return 0
    # one shadow, not two: each column carries on upward the colour of the picture's shadow right under the jaw
    # there (a flat average tone met the picture's shading in a jaw-shaped seam). Only the shadow's own pixels
    # give colour - past the jaw's drawn line; columns where the jaw has lit neck under it take their neighbours'
    H, W = shown.shape
    col = np.full((W, 3), np.nan, np.float32)
    dk = lum(tone) - 0.15                                  # darker than this: a drawn line, not the shadow
    for x in np.nonzero(cast.any(0))[0]:
        ys = np.nonzero(cast[:, x])[0]
        c = src[ys[:12], x]
        c = c[lum(c) > dk]
        if len(c):
            col[x] = np.median(c, 0)
    ok = ~np.isnan(col[:, 0])
    if ok.sum() < 3:
        fill = np.broadcast_to(tone, (H, W, 3))
    else:
        xs = np.arange(W)
        col = np.stack([np.interp(xs, xs[ok], col[ok, i]) for i in range(3)], -1)
        col = ndi.gaussian_filter1d(col, max(2.0, 0.01 * W), axis=0)
        fill = np.broadcast_to(col[None], (H, W, 3))
    w = np.clip(ndi.distance_transform_edt(~shown) / 3.0, 0, 1) * hidden      # meets the shown neck softly
    neck.rgba = neck.rgba.copy()
    neck.rgba[..., :3] = neck.rgba[..., :3] * (1 - w[..., None]) + fill * w[..., None]
    return int(hidden.sum())


def build_neck(rig, picture, order_rank):
    """1 and 3 - before the picture's colours are painted onto the layers (the neck is then on top where it shows)."""
    neck = next((p for p in rig.parts if p.name == 'neck'), None)
    F = face_area(rig)
    if neck is None or F is None:
        return {}
    src = picture_on_canvas(picture, rig.size)
    info = {'cut': over_clothes(rig, src, neck)}
    info['column'] = column(neck, F, shown_of(rig, neck, order_rank))
    return info


def shade_neck(rig, picture, order_rank):
    """2 - after the picture's colours are painted on (they would paint the shadow's two tones back)."""
    neck = next((p for p in rig.parts if p.name == 'neck'), None)
    F = face_area(rig)
    if neck is None or F is None:
        return 0
    return shade_top(picture_on_canvas(picture, rig.size), neck, F, shown_of(rig, neck, order_rank))
