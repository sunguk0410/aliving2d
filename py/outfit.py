"""
Outfits: the top changes, the rest of the model stays (CAPSULE shows the upper body only).

Like the artisan's swapped clothing parts (着せ替え): one set of deformers, the clothing drawings switched. The user
gives a picture of a top (a photo or a drawing of the garment, `cloth.*`); GPT draws the model's base picture with the
character wearing it (`dressed.png`, same pose, face, hair and framing), lined up on the base picture
(`outfit.png`, affine measured on the head, which the drawing keeps) and split by see-through (`outfit.psd`). From
that split the model takes the clothing layers of the upper body (`SWAP`); face, hair and everything else stay
the base picture's. The parts move with the same rules as the base body (body_rig keys by position), so every
outfit moves the same.

Switching: one hidden parameter per outfit, `outfit_<id>` (and `outfit_default` for the base clothes), 0..1; a
swapped layer of an outfit is drawn with that outfit's weight, and the layers of one name are mixed as a group (the
weights sum to 1 while the player cross-fades two outfits). model.json `outfits` = [{name, label, param}].

Job files: outfits.json {list: [{id, name, file}]} (written by serve.py), outfits/<id>/ cloth.*, dressed.png,
outfit.png, outfit.psd, state.json {status, error, base} (written by the pipeline; `base` = the base picture's
mtime it was made for: a new base picture makes the outfit again).
"""
import copy
import json
import os
import re

import numpy as np

SWAP = ('topwear', 'handwear', 'neckwear', 'neck')   # the upper body's clothing (sleeves in handwear, collar skin in neck)
KEEP = ('handwear', 'neck')                          # missing in an outfit's split -> the base one stays for it
ID = re.compile(r'o[0-9a-f]{4,12}')

PROMPT = (
    'The first picture is an anime character (a Live2D model base illustration). The second picture shows a top '
    '(a shirt, blouse, jacket, sweater or the like).\n'
    'Redraw the FIRST picture with ONE change only: the character now wears the top from the second picture '
    'instead of the top it wears now - the same garment design, colors, pattern and details, fitted to the '
    "character's body and drawn in exactly the same anime art style, line art, coloring and shading as the "
    'character.\n'
    'Everything else must stay pixel-identical: the same pose and the same position of the head, shoulders and '
    'arms, the same face, eyes, eyebrows, mouth and expression, the same hairstyle, hair length and outline (the '
    'hair falls over or behind the shoulders exactly as now), the same lower clothes, the same framing and the '
    'plain pure white background. The arms stay where they are; only the sleeves change to the new top\'s. '
    'No text, no other people, no props.')


def listing(job_dir):
    try:
        got = json.load(open(os.path.join(job_dir, 'outfits.json'), encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [o for o in got.get('list', []) if isinstance(o, dict) and ID.fullmatch(str(o.get('id', '')))]


from outfit_code import CODE, base_code, labels, relabel  # noqa: E402,F401  (the capsule outfit code)


def folder(job_dir, oid):
    return os.path.join(job_dir, 'outfits', oid)


def state(job_dir, oid):
    try:
        return json.load(open(os.path.join(folder(job_dir, oid), 'state.json'), encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def set_state(job_dir, oid, **kw):
    st = state(job_dir, oid)
    st.update(kw)
    json.dump(st, open(os.path.join(folder(job_dir, oid), 'state.json'), 'w', encoding='utf-8'), ensure_ascii=False)


def cutout(psd_path, png, out):
    """The picture without its background (the capsule's outfit picture): the alpha = every layer of its
    see-through split together (all of them are the character; there is no background layer), placed back on the
    picture; the plain white the edges were blended with is taken out of their colour (no white rim on a dark
    page). Made again when the split or the picture is newer. Returns out."""
    if os.path.exists(out) and os.path.getmtime(out) >= max(os.path.getmtime(psd_path), os.path.getmtime(png)):
        return out
    from PIL import Image
    from psd_tools import PSDImage
    psd = PSDImage.open(psd_path)
    P = psd.width
    clear = np.ones((P, P), np.float32)                  # 1 - alpha of all layers together
    for layer in psd.descendants():
        if layer.is_group() or not layer.visible:
            continue
        im = layer.topil()
        if im is None:
            continue
        a = np.asarray(im.convert('RGBA'))[..., 3].astype(np.float32) / 255.0
        x0, y0 = layer.offset
        cx0, cy0 = max(0, x0), max(0, y0)
        sub = clear[cy0:y0 + a.shape[0], cx0:x0 + a.shape[1]]
        sub *= 1 - a[cy0 - y0:cy0 - y0 + sub.shape[0], cx0 - x0:cx0 - x0 + sub.shape[1]]
    pic = Image.open(png).convert('RGB')
    W, H = pic.size
    s = P / max(W, H)                                    # see-through's square: padded, scaled (compose.psd_map)
    ox, oy = (P - W * s) / 2, (P - H * s) / 2
    A = Image.fromarray(((1 - clear) * 255 + 0.5).astype(np.uint8))
    A = np.asarray(A.crop((round(ox), round(oy), round(ox + W * s), round(oy + H * s))).resize((W, H), Image.BICUBIC))
    A = A.astype(np.float32) / 255.0
    rgb = np.asarray(pic).astype(np.float32) / 255.0
    rgb = np.clip((rgb - (1 - A[..., None])) / np.maximum(A, 1e-3)[..., None], 0, 1)   # white out of the edge
    rgb[A < 0.02] = 0
    Image.fromarray((np.dstack([rgb, A]) * 255 + 0.5).astype(np.uint8), 'RGBA').save(out)
    return out


def cloth_file(job_dir, oid):
    d = folder(job_dir, oid)
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else ():
        if n.startswith('cloth.'):
            return os.path.join(d, n)
    return None


def dress(base_png, cloth, out_png, size='1024x1536'):
    """GPT: the base picture with the character wearing the top of the cloth picture."""
    import gpt_image
    import io
    from PIL import Image
    imgs = []
    for p in (base_png, cloth):
        buf = io.BytesIO()
        Image.open(p).convert('RGB').save(buf, 'PNG')
        imgs.append(buf.getvalue())
    open(out_png, 'wb').write(gpt_image.edit(imgs, PROMPT, size, 1)[0])


def face_region(job_dir, base_png):
    """Where the mismatch is measured, in the base picture's pixels (y0, y1, x0, x1): the head box (head_box.json,
    made on base_2x.png) down to `FACE_DOWN` of it, above the chin. The collar and chest below change with every
    top (a white shirt -> a black hoodie) and are not GPT redrawing the character. None without the box."""
    from PIL import Image
    try:
        box = json.load(open(os.path.join(job_dir, 'head_box.json'), encoding='utf-8'))
        s = Image.open(base_png).size[0] / Image.open(os.path.join(job_dir, 'base_2x.png')).size[0]
    except (OSError, ValueError):
        return None
    x0, y0, n = box['x0'] * s, box['y0'] * s, box['size'] * s
    return int(y0), int(y0 + n * FACE_DOWN), int(x0), int(x0 + n)


def align(base_png, drawn_png, out_png, region=None):
    """The drawing lined up on the base picture (affine, measured on the head and the hair above the shoulders,
    which the drawing keeps), at the base's size. Returns (warp 2x3 list, mismatch of the face after it: mean
    absolute grey difference 0..1, over `region` (face_region) or the alignment box without one)."""
    import cv2
    from PIL import Image
    b = np.asarray(Image.open(base_png).convert('RGB')).astype(np.float32) / 255.0
    d = np.asarray(Image.open(drawn_png).convert('RGB').resize(b.shape[1::-1], Image.LANCZOS)).astype(np.float32) / 255.0
    H, W = b.shape[:2]
    g = lambda a: cv2.cvtColor((a * 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    keep = np.zeros((H, W), np.uint8)
    keep[int(H * .03):int(H * .40), int(W * .28):int(W * .72)] = 1
    warp = np.eye(2, 3, dtype=np.float32)
    try:
        _, warp = cv2.findTransformECC(g(b), g(d), warp, cv2.MOTION_AFFINE,
                                       (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-6), keep, 5)
    except cv2.error:
        pass
    a = cv2.warpAffine(d, warp, (W, H), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
    Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8)).save(out_png)
    m = keep > 0
    if region:
        m = np.zeros((H, W), bool)
        y0, y1, x0, x1 = region
        m[max(0, y0):min(H, y1), max(0, x0):min(W, x1)] = True
    miss = float(np.abs(g(a) - g(b))[m].mean() / 255.0)
    return np.round(warp, 4).tolist(), round(miss, 4)


FACE_DOWN = 0.8        # the face region: the top 80% of the head box (above the chin, no collar)
MAX_MISS = 0.10        # the face after lining up differs more than this: GPT moved or redrew the character
TRIES = 3              # GPT draws the outfit again up to this many times; the closest drawing is kept


def drop_kept(q, base, tol=0.14, pad=3):
    """The lower clothes stay the base picture's: an outfit layer's pixels over the base's lower clothes that look
    like them (the split often puts the top of the skirt into the top) go; what is not like them (the hem of a
    longer top over the skirt) stays where it hangs from the rest of the layer."""
    from scipy import ndimage as ndi
    a = q.rgba[..., 3]
    under = ndi.binary_dilation(base.rgba[..., 3] > 0.5, iterations=pad)
    like = np.linalg.norm(q.rgba[..., :3] - base.rgba[..., :3], axis=-1) < tol
    keep = (a > 0.02) & ~(under & like)
    keep = ndi.binary_opening(keep, iterations=1) | ((a > 0.02) & ~under)
    lab, n = ndi.label(keep)
    if n:
        hang = np.unique(lab[keep & ~under])                 # pieces that reach above / beside the lower clothes
        keep = np.isin(lab, hang[hang > 0])
    keep = ndi.binary_fill_holes(ndi.binary_closing(keep, iterations=2)) & (a > 0.02)   # no pinholes in the hem
    gone = (a > 0.02) & ~keep
    if gone.sum() < 50:
        return 0
    soft = np.clip(ndi.gaussian_filter(keep.astype(np.float32), 0.8) * 1.4, 0, 1)
    q.rgba = q.rgba.copy()
    q.rgba[..., 3] = np.where(under, a * soft, a)
    return int(gone.sum())


def parts(psd, png, size, skip, has_arms=False, grid=60, base=None):
    """The swapped layers of one outfit's split, coloured from its picture like the base body
    ({base name: Part}); {} if the split does not fit (other size, no top). base: the base body rig (its lower
    clothes are cut out of the outfit's layers, drop_kept)."""
    from rig import load_psd
    from source_paint import paint_from_source, uncover, clear_fringe
    from artisan import order_rank
    rig = load_psd(psd, grid=grid, skip=skip)
    if tuple(rig.size) != tuple(size):
        return {}
    uncover(rig, png)
    from source_paint import FUSED, FUSED_ARMS, clear_rim
    clear_rim(rig, png, behind_rig=base)                # the model's hair is the base picture's
    paint_from_source(rig, png, order_rank, fuse=FUSED_ARMS if has_arms else FUSED)
    clear_fringe(rig, png)
    names = [n for n in SWAP if not (has_arms and n == 'handwear')]
    got = {p.name: p for p in rig.parts if p.name in names}
    for q in got.values():
        q.src = png                                     # coloured from this picture: its finer texture (hires.py)
    lower = [p for p in (base.parts if base is not None else ()) if p.name in ('bottomwear', 'legwear')]
    for q in got.values():
        for b in lower:
            drop_kept(q, b)
    return got if 'topwear' in got and (got['topwear'].rgba[..., 3] > 0.5).sum() > 200 else {}


def weave(base_parts, sets, has_arms=False):
    """The body parts with the outfits' layers mixed in: [(part, name, opacity, group)].
    sets = [(param, {base name: Part})]; the base clothes get `outfit_default`. A layer an outfit lacks: KEEP
    layers stay the base's for it (a copy), the others are simply not there (no tie)."""
    if not sets:
        return [(p, None, None, None) for p in base_parts]
    swap = [n for n in SWAP if not (has_arms and n == 'handwear')]
    w = lambda param: {param: ([0.0, 1.0], [0.0, 1.0])}
    out = []
    base_names = {p.name for p in base_parts}
    for p in base_parts:
        if p.name not in swap:
            out.append((p, None, None, None))
            continue
        g = 'outfit:' + p.name
        out.append((p, None, w('outfit_default'), g))
        for param, got in sets:
            q = got.get(p.name)
            if q is None and p.name in KEEP:
                q = copy.copy(p)
            if q is not None:
                out.append((q, p.name + '@' + param[len('outfit_'):], w(param), g))
    for param, got in sets:                  # layers the base clothes do not have (a tie on a new top)
        for n, q in got.items():
            if n not in base_names:
                out.append((q, n + '@' + param[len('outfit_'):], w(param), 'outfit:' + n))
    return out
