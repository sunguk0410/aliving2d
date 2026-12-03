"""
'캡슐에 올리기': a model bundle to the capsule backend's Supabase Storage, registered through the backend's content
admin API (Backend_lab ADR 0033: POST /internal/content/models, mates). The SQL is still written as a record.

  bucket   live2d-model (public, ADR 0024 of Backend_lab), path <name>/v<n>/ - a new version folder every time
           (never overwritten: browsers and the CDN cache by URL)
  files    the bundle as it is: model.json, parts/*.png, expressions/*.exp3.json, motions/*.motion3.json
  SQL      live2d_models (format ALIVING2D_V2, model_json_path model.json), live2d_expressions (name = English
           file name, label = Korean - the backend's rule for Aliving2D), live2d_motions, live2d_reaction_maps (the
           rows of engine/reactions.default.json = the backend seed's table). For a content migration in
           Backend_lab - not run here: the database is the backend's.

The Supabase project URL and its service-role key, and the backend's address and content admin token, live in
<repo>/.local/supabase.json on this PC only (git-ignored, never served); the dashboard only sees the keys' last four
characters. Standard library only.

  python py/capsule_upload.py <bundle dir> <name>     upload, print the URL and the SQL
"""
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = os.path.join(ROOT, '.local', 'supabase.json')
BUCKET = 'live2d-model'
NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,39}')     # Supabase keys: no Korean, no spaces (ADR 0024)
# the Cache-Control every uploaded file is served with: a path never changes (new version folder / new media name).
# Storage keeps the header as it is given - the bare '31536000' sent before was served as 'private, no-cache'
CACHE = 'public, max-age=31536000, immutable'


# ---------------------------------------------------------------- settings
def _conf():
    try:
        with open(CONF, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def info():
    c = _conf()
    url, key = c.get('url', ''), c.get('key', '')
    api, tok = c.get('api', ''), c.get('token', '')
    return {'ready': bool(url and key), 'url': url, 'hint': ('…' + key[-4:]) if key else '', 'bucket': c.get('bucket', BUCKET),
            'cdn': cdn_base(url, c.get('bucket', BUCKET)) if url else '',
            'backend': {'ready': bool(api and tok), 'api': api, 'hint': ('…' + tok[-4:]) if tok else ''}}


API = re.compile(r'https://[A-Za-z0-9.-]+(:\d+)?|http://(localhost|127\.0\.0\.1)(:\d+)?')


def save(url=None, key=None, api=None, token=None):
    c = _conf()
    if api is not None:
        api = api.strip().rstrip('/')
        if api and not API.fullmatch(api):
            raise ValueError('백엔드 주소는 https://… (이 PC의 로컬 서버만 http://localhost:포트)')
        c['api'] = api
    if token is not None:
        token = token.strip()
        if token and (len(token) > 500 or any(ch.isspace() for ch in token)):
            raise ValueError('토큰 형식이 아닙니다')
        c['token'] = token
    if url is not None:
        url = url.strip().rstrip('/')
        if url and not re.fullmatch(r'https://[a-z0-9-]+\.supabase\.co', url):
            raise ValueError('Supabase 프로젝트 주소 형식이 아닙니다 (https://<프로젝트>.supabase.co)')
        c['url'] = url
    if key is not None:
        key = key.strip()
        if key and (len(key) > 2000 or any(ch.isspace() for ch in key)):
            raise ValueError('키 형식이 아닙니다')
        c['key'] = key
    c = {k: v for k, v in c.items() if v}
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    with open(CONF, 'w', encoding='utf-8') as f:
        json.dump(c, f)
    return info()


def cdn_base(url, bucket=BUCKET):
    """What the backend's CAPSULE_CDN_BASE_URL is: the public bucket."""
    return f'{url}/storage/v1/object/public/{bucket}'


# ---------------------------------------------------------------- storage API
def _req(method, path, body=None, ctype='application/json', extra=None):
    c = _conf()
    if not (c.get('url') and c.get('key')):
        raise RuntimeError('Supabase 주소와 키를 먼저 넣어 주세요')
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    # new secret keys (sb_secret_…) are not JWTs: only in the apikey header (the gateway turns them into the
    # service role); the legacy service_role key (a JWT) goes in both
    h = {'apikey': c['key'], 'Content-Type': ctype}
    if not c['key'].startswith('sb_'):
        h['Authorization'] = 'Bearer ' + c['key']
    h.update(extra or {})
    r = urllib.request.Request(c['url'] + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            out = resp.read()
    except urllib.error.HTTPError as e:
        msg = e.read().decode('utf-8', 'replace')[:300]
        raise RuntimeError(f'Supabase {e.code}: {msg}') from None
    except urllib.error.URLError as e:
        raise RuntimeError(f'Supabase에 연결하지 못했습니다: {e.reason}') from None
    return json.loads(out) if out[:1] in (b'{', b'[') else out


def versions(name, bucket=None):
    """The v<n> folders already under <name>/ in the bucket."""
    bucket = bucket or _conf().get('bucket', BUCKET)
    rows = _req('POST', f'/storage/v1/object/list/{bucket}', {'prefix': f'{name}/', 'limit': 1000, 'offset': 0})
    return sorted(int(m.group(1)) for r in rows for m in [re.fullmatch(r'v(\d+)', r.get('name', ''))] if m)


def bundle_files(bundle):
    out = []
    for dp, _, fs in os.walk(bundle):
        for f in sorted(fs):
            full = os.path.join(dp, f)
            out.append((os.path.relpath(full, bundle).replace('\\', '/'), full))
    return sorted(out)


def upload(bundle, name, progress=None):
    """Uploads the bundle to <name>/v<next>/. Returns {name, version, prefix, url, files}.
    All or nothing: model.json goes last (a folder without it is never a model), and if any file fails the files
    already sent are deleted again before the error is raised."""
    if not NAME.fullmatch(name or ''):
        raise ValueError('이름은 영문 소문자·숫자·_·- (예: malfoy)')
    if not os.path.exists(os.path.join(bundle, 'model.json')):
        raise FileNotFoundError('model.json 이 없습니다')
    bucket = _conf().get('bucket', BUCKET)
    v = (max(versions(name, bucket), default=0)) + 1
    prefix = f'{name}/v{v}/'
    files = sorted(bundle_files(bundle), key=lambda f: f[0] == 'model.json')
    sent = []
    try:
        for i, (rel, full) in enumerate(files):
            with open(full, 'rb') as f:
                data = f.read()
            ctype = mimetypes.guess_type(rel)[0] or 'application/octet-stream'
            if rel.endswith('.json'):
                ctype = 'application/json'
            _req('POST', f'/storage/v1/object/{bucket}/{prefix}{rel}', data, ctype,
                 {'x-upsert': 'false', 'cache-control': CACHE})    # a version folder never changes
            sent.append(prefix + rel)
            if progress:
                progress(i + 1, len(files))
    except BaseException:
        remove(sent, bucket)
        raise
    return {'name': name, 'version': v, 'prefix': prefix, 'files': len(files), 'paths': sent,
            'url': cdn_base(_conf()['url'], bucket) + '/' + prefix + 'model.json'}


def remove(paths, bucket=None):
    """Deletes files from the bucket (undoing an upload). Best effort: returns what could not be deleted."""
    bucket = bucket or _conf().get('bucket', BUCKET)
    left = list(paths)
    for i in range(0, len(left), 100):
        chunk = left[i:i + 100]
        try:
            _req('DELETE', f'/storage/v1/object/{bucket}', {'prefixes': chunk})
        except Exception:  # noqa: BLE001 - reported to the caller
            return left[i:]
    return []


# ---------------------------------------------------------------- the Aliving2D runtime (engine · player · reactions)
# Backend_lab #221: live2d_models.engine_path · player_path · reactions_path (bucket-relative) -> the API's engineUrl ·
# playerUrl · reactionsUrl; the web front draws an ALIVING2D_V2 model only when they are set. One shared folder
# aliving2d/v<n>/ for every model, a new version only when a file changed (manifest.json = their hash, sent last)
RUNTIME_DIR = 'aliving2d'
RUNTIME = (('engine.js', 'engine.js', 'enginePath'), ('player.js', 'player.js', 'playerPath'),
           ('reactions.json', 'reactions.default.json', 'reactionsPath'))   # (in the bucket, in engine/, API field)


def runtime_hash():
    import hashlib
    h = hashlib.sha256()
    for dst, src, _ in RUNTIME:
        with open(os.path.join(ROOT, 'engine', src), 'rb') as f:
            h.update(dst.encode() + b'\0' + f.read() + b'\0')
    return h.hexdigest()


def runtime_paths(prefix):
    return {field: prefix + dst for dst, _, field in RUNTIME}


def runtime():
    """The runtime in the bucket as the API's fields {enginePath, playerPath, reactionsPath}: the latest
    aliving2d/v<n>/ if its manifest matches engine/ here, otherwise uploaded to v<n+1>/ (all or nothing)."""
    bucket = _conf().get('bucket', BUCKET)
    sha = runtime_hash()
    vs = versions(RUNTIME_DIR, bucket)
    if vs:
        try:
            got = _req('GET', f'/storage/v1/object/{bucket}/{RUNTIME_DIR}/v{vs[-1]}/manifest.json')
        except RuntimeError:
            got = {}
        if isinstance(got, dict) and got.get('sha256') == sha:
            return runtime_paths(f'{RUNTIME_DIR}/v{vs[-1]}/')
    prefix = f'{RUNTIME_DIR}/v{max(vs, default=0) + 1}/'
    sent = []
    try:
        for dst, src, _ in RUNTIME:
            with open(os.path.join(ROOT, 'engine', src), 'rb') as f:
                data = f.read()
            ctype = 'application/json' if dst.endswith('.json') else 'text/javascript'
            _req('POST', f'/storage/v1/object/{bucket}/{prefix}{dst}', data, ctype,
                 {'x-upsert': 'false', 'cache-control': CACHE})
            sent.append(prefix + dst)
        _req('POST', f'/storage/v1/object/{bucket}/{prefix}manifest.json',
             json.dumps({'sha256': sha, 'files': [d for d, _, _ in RUNTIME], 'at': time.time()}).encode(),
             'application/json', {'x-upsert': 'false', 'cache-control': CACHE})
    except BaseException:
        remove(sent, bucket)
        raise
    return runtime_paths(prefix)


def set_runtime(model_id, rt=None):
    """PUT /internal/content/models/{id}/runtime: an already registered model's runtime paths."""
    return _api('PUT', f'/internal/content/models/{int(model_id)}/runtime', rt or runtime())


# ---------------------------------------------------------------- the backend's content admin API (ADR 0033)
def payload(bundle, prefix, scale=1.0, offset=(0, 0), rt=None):
    """POST /internal/content/models body: the model, its expressions / motions, and the reaction table
    (engine/reactions.default.json = the backend seed's rows) pointing at expression names."""
    m = json.load(open(os.path.join(bundle, 'model.json'), encoding='utf-8'))
    ex = m.get('expressions') or []
    mo = m.get('motions') or []
    try:
        table = json.load(open(os.path.join(ROOT, 'engine', 'reactions.default.json'), encoding='utf-8'))['reactions']
    except (OSError, ValueError, KeyError):
        table = {}
    by = {e.get('label') or e['name']: e['name'] for e in ex}
    by.update({e['name']: e['name'] for e in ex})
    reacts = []
    for trig, rows in table.items():
        for r in rows:
            e = by.get(r.get('expression'))
            if e:
                reacts.append({'trigger': trig, 'intensity': r.get('intensity'), 'expression': e})
    return {'format': 'ALIVING2D_V2', 'storagePrefix': prefix, 'modelJsonPath': 'model.json', 'scale': scale,
            'offsetX': int(offset[0]), 'offsetY': int(offset[1]),
            'expressions': [{'name': e['name'], 'label': e.get('label') or e['name'], 'file': e['file']} for e in ex],
            'motions': [{'group': x['group'], 'name': x['name'], 'label': x.get('label') or x['name'], 'file': x['file']}
                        for x in mo],
            'reactions': reacts, **(rt or {})}


def _api(method, path, body):
    c = _conf()
    if not (c.get('api') and c.get('token')):
        raise RuntimeError('백엔드 주소와 관리용 토큰을 먼저 넣어 주세요')
    r = urllib.request.Request(c['api'] + path, data=None if body is None else json.dumps(body).encode(), method=method,
                               headers={'Authorization': 'Bearer ' + c['token'], 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read() or b'{}'
        try:
            return json.loads(raw).get('data')
        except ValueError:
            raise RuntimeError(f'백엔드 응답을 읽지 못했습니다: {raw[:200]!r}') from None
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read())
            msg = (d.get('detail') or {}).get('reason') or d.get('code') or ''
        except ValueError:
            msg = ''
        if e.code == 401:
            msg = '토큰이 맞지 않습니다'
        elif e.code == 404 and not msg:
            msg = '관리용 API가 없습니다 (백엔드에 CAPSULE_CONTENT_ADMIN_TOKEN이 설정됐는지)'
        raise RuntimeError(f'백엔드 {e.code}: {msg}') from None
    except urllib.error.URLError as e:
        raise RuntimeError(f'백엔드에 연결하지 못했습니다: {e.reason}') from None


def register(bundle, prefix, scale=1.0, offset=(0, 0)):
    """{modelId, ...} - the model's rows in the backend's database, with the runtime it is drawn with."""
    return _api('POST', '/internal/content/models', payload(bundle, prefix, scale, offset, runtime()))


def create_mate(name, one_liner=None, model_id=None, intro=None, hashtags=()):
    return _api('POST', '/internal/content/mates', {'name': name, 'oneLiner': one_liner, 'intro': intro,
                                                     'hashtags': list(hashtags), 'modelId': model_id})


def set_model(mate_id, model_id):
    return _api('PUT', f'/internal/content/mates/{int(mate_id)}/model', {'modelId': model_id})


# ---------------------------------------------------------------- the mate's outfits (Backend_lab ADR 0041 · #265)
# An episode names its outfit by code; the outfit's picture shows in the episode list (api.md 50). The outfits of an
# Aliving2D model are in the model itself (setOutfit), so they are registered without a model of their own
OUTFIT_SIZE = (800, 1200)


def outfit_image(png_path):
    """The outfit's picture as WebP (the dressed base picture) and its source hash (same hash, same picture)."""
    import hashlib
    import io
    from PIL import Image
    with open(png_path, 'rb') as f:
        raw = f.read()
    im = Image.open(io.BytesIO(raw))
    if 'A' in im.getbands():                 # a cut-out picture (outfit.cutout): shrunk premultiplied, no dark rim
        im = im.convert('RGBA').convert('RGBa')
        im.thumbnail(OUTFIT_SIZE, Image.LANCZOS)
        im = im.convert('RGBA')
    else:
        im = im.convert('RGB')
        im.thumbnail(OUTFIT_SIZE, Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, 'WEBP', quality=88, method=6)
    return out.getvalue(), hashlib.sha1(raw).hexdigest()[:16]


def upload_outfit_image(data, name, code):
    """<name>/media/outfit-<code>-<time>.webp (a new name every time: cached for a year by URL). {path, url}."""
    if not NAME.fullmatch(name or ''):
        raise ValueError('폴더 이름은 영문 소문자·숫자·_·- (예: malfoy)')
    bucket = _conf().get('bucket', BUCKET)
    path = f'{name}/media/outfit-{code}-{time.strftime("%Y%m%d-%H%M%S")}.webp'
    _req('POST', f'/storage/v1/object/{bucket}/{path}', data, 'image/webp',
         {'x-upsert': 'false', 'cache-control': CACHE})
    return {'path': path, 'url': cdn_base(_conf()['url'], bucket) + '/' + path}


def set_outfits(mate_id, outfits):
    """PUT /internal/content/mates/{id}/outfits: the mate's outfits [{code, name, imagePath, modelId}] as a whole -
    the backend deletes the ones not sent (ADR 0041)."""
    return _api('PUT', f'/internal/content/mates/{int(mate_id)}/outfits', {'outfits': list(outfits)})


# ---------------------------------------------------------------- the mate's pictures and voice sample
# Backend_lab #222: PATCH /internal/content/mates/{id}/images. A file goes to <name>/media/<kind>-<time>.<ext>: a new
# name every time (cached for a year by URL, never overwritten). The backend accepts png / jpg / webp and mp3.
MEDIA = {
    'illustration': ('illustrationPath', ('png', 'jpg', 'webp')),   # api.md 31 illustrationUrl (the tall picture)
    'card': ('cardImagePath', ('png', 'jpg', 'webp')),              # api.md 11 · 48 cardImageUrl
    'voice': ('voiceSamplePath', ('mp3',)),     # the sample file only: it is registered with its voice (set_voice)
}
MEDIA_MAX = 10 * 1024 * 1024
_SIG = ((bytes([0x89]) + b'PNG', 'png'), (bytes([0xFF, 0xD8, 0xFF]), 'jpg'), (b'RIFF', 'webp'),
        (b'ID3', 'mp3'), (bytes([0xFF, 0xFB]), 'mp3'), (bytes([0xFF, 0xF3]), 'mp3'), (bytes([0xFF, 0xF2]), 'mp3'))
_CTYPE = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp', 'mp3': 'audio/mpeg'}


def media_type(data):
    """png / jpg / webp / mp3 from the file's first bytes (not its name), else None."""
    if data[:4] == b'RIFF' and data[8:12] != b'WEBP':
        return None
    return next((e for sig, e in _SIG if data.startswith(sig)), None)


def upload_media(data, name, kind):
    """One picture or voice sample to <name>/media/<kind>-<time>.<ext>. Returns {kind, path, url}."""
    if kind not in MEDIA:
        raise ValueError('종류는 illustration · card · voice')
    if not NAME.fullmatch(name or ''):
        raise ValueError('폴더 이름은 영문 소문자·숫자·_·- (예: malfoy)')
    if not data or len(data) > MEDIA_MAX:
        raise ValueError('파일은 10MB 이하로')
    ext = media_type(data)
    if ext not in MEDIA[kind][1]:
        raise ValueError('그림은 PNG · JPG · WEBP, 목소리는 MP3만' if kind != 'voice' else '목소리는 MP3만 올릴 수 있습니다')
    bucket = _conf().get('bucket', BUCKET)
    path = f'{name}/media/{kind}-{time.strftime("%Y%m%d-%H%M%S")}.{ext}'
    _req('POST', f'/storage/v1/object/{bucket}/{path}', data, _CTYPE[ext],
         {'x-upsert': 'false', 'cache-control': CACHE})
    return {'kind': kind, 'path': path, 'url': cdn_base(_conf()['url'], bucket) + '/' + path}


ILLUSTRATION_SIZE = (1200, 1800)     # 2:3, the whole base illustration (api.md 31 illustrationUrl)
CARD_SIZE = (600, 800)               # 3:4 around the face (api.md 11 · 48 cardImageUrl)


def auto_images(job_dir):
    """The mate's pictures made from the job's own base illustration (base_2x.png, the waist-up GPT picture the model
    is made from): the illustration is all of it, the card a 3:4 crop from the top of the head (head_box.json, in
    base_2x coordinates) down to the chest. Returns ({kind: webp bytes}, source hash) - same hash, same pictures."""
    import hashlib
    import io
    from PIL import Image
    base = os.path.join(job_dir, 'base_2x.png')
    if not os.path.exists(base):
        raise FileNotFoundError('원화(base_2x.png)가 아직 없습니다')
    with open(base, 'rb') as f:
        raw = f.read()
    try:
        box = json.load(open(os.path.join(job_dir, 'head_box.json'), encoding='utf-8'))
    except (OSError, ValueError):
        box = None
    src = hashlib.sha1(raw + json.dumps(box, sort_keys=True).encode()).hexdigest()[:16]
    im = Image.open(io.BytesIO(raw)).convert('RGB')
    w, h = im.size

    def webp(img, size):
        img = img.copy()
        img.thumbnail(size, Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, 'WEBP', quality=88, method=6)
        return out.getvalue()

    if box:      # the head box: hair top to a little neck; the card is 1.25 head boxes wide, from just above it
        cw = min(w, int(round(box['size'] * 1.25)))
        cx, top = box['x0'] + box['size'] / 2, box['y0'] - 0.04 * box['size']
    else:        # no box (an old job): the top middle of the picture
        cw, cx, top = int(w * 0.65), w / 2, 0
    ch = min(h, int(round(cw * CARD_SIZE[1] / CARD_SIZE[0])))
    cw = int(round(ch * CARD_SIZE[0] / CARD_SIZE[1]))
    x0 = int(round(min(max(cx - cw / 2, 0), w - cw)))
    y0 = int(round(min(max(top, 0), h - ch)))
    card = im.crop((x0, y0, x0 + cw, y0 + ch)).resize(CARD_SIZE, Image.LANCZOS)   # exactly 3:4 (rounding)
    return {'illustration': webp(im, ILLUSTRATION_SIZE), 'card': webp(card, CARD_SIZE)}, src


def set_images(mate_id, **paths):
    """PATCH the mate's paths: kind=path sets it, kind='' clears it, a kind left out stays as it is."""
    body = {MEDIA[k][0]: v for k, v in paths.items() if k in MEDIA}
    return _api('PATCH', f'/internal/content/mates/{int(mate_id)}/images', body)


# ---------------------------------------------------------------- the mate's voice (Backend_lab ADR 0036)
# The backend speaks the mate's replies (api.md 28) with the voice / model / instructions stored on the mate, so the
# sample ('목소리 듣기', api.md 31) is made here with the very same values and registered with them in one call.
# The same rule as the backend's OpenAiTtsClient: tts-1 models take no instructions; the sample is at normal speed.
TTS_ENDPOINT = 'https://api.openai.com/v1/audio/speech'
TTS_MODELS = ('gpt-4o-mini-tts', 'tts-1', 'tts-1-hd')
VOICES = ('alloy', 'ash', 'ballad', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer', 'verse', 'marin', 'cedar')


# ElevenLabs (Backend_lab ADR 0045 · 0046, 2026-11-30): the mate's model picks the provider - eleven_* is ElevenLabs,
# anything else OpenAI. voice = an ElevenLabs voice ID, no instructions. The request is the backend's
# ElevenLabsTtsClient with its default settings, so the sample sounds like the app. Only v3 · v4 models read
# [tags] (others say them aloud). The key: .local/elevenlabs.json on this PC only (or ELEVENLABS_API_KEY).
ELEVEN_ENDPOINT = 'https://api.elevenlabs.io'
ELEVEN_MODELS = ('eleven_v4_turbo', 'eleven_v3', 'eleven_multilingual_v2', 'eleven_flash_v2_5')
ELEVEN_SETTINGS = {'stability': 0.5, 'similarity_boost': 0.75, 'style': 0.0, 'use_speaker_boost': True, 'speed': 1.0}
ELEVEN_KEY = os.path.join(ROOT, '.local', 'elevenlabs.json')
VOICE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,39}')    # the backend's check (ContentAdminService.VOICE)


def provider_of(model):
    return 'elevenlabs' if str(model or '').startswith('eleven_') else 'openai'


def eleven_key():
    key = os.environ.get('ELEVENLABS_API_KEY', '').strip()
    if not key:
        try:
            with open(ELEVEN_KEY, encoding='utf-8') as f:
                key = str(json.load(f).get('key', '')).strip()
        except (OSError, ValueError, AttributeError):
            key = ''
    return key


def eleven_key_info():
    key = eleven_key()
    return {'ready': bool(key), 'hint': ('…' + key[-4:]) if key else ''}


def save_eleven_key(key):
    key = str(key or '').strip()
    if not key:
        try:
            os.remove(ELEVEN_KEY)
        except OSError:
            pass
        return eleven_key_info()
    if len(key) > 200 or not re.fullmatch(r'[A-Za-z0-9_-]+', key):
        raise ValueError('ElevenLabs API 키 형식이 아닙니다')
    os.makedirs(os.path.dirname(ELEVEN_KEY), exist_ok=True)
    with open(ELEVEN_KEY, 'w', encoding='utf-8') as f:
        json.dump({'key': key}, f)
    return eleven_key_info()


def _eleven(method, path, body=None, timeout=60):
    key = eleven_key()
    if not key:
        raise RuntimeError('ElevenLabs 키를 먼저 넣어 주세요')
    r = urllib.request.Request(ELEVEN_ENDPOINT + path, method=method,
                               data=json.dumps(body).encode() if body is not None else None,
                               headers={'xi-api-key': key, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f'ElevenLabs {e.code}: {e.read().decode("utf-8", "replace")[:300]}') from None
    except urllib.error.URLError as e:
        raise RuntimeError(f'ElevenLabs에 연결하지 못했습니다: {e.reason}') from None


def eleven_voices():
    """[{id, name, labels}] of the voices in the ElevenLabs account (my voices + the ones added from the library)."""
    try:
        got = json.loads(_eleven('GET', '/v1/voices'))
    except RuntimeError as e:
        if 'voices_read' in str(e):     # a key made with only text-to-speech: the list is not needed to speak
            raise RuntimeError('이 키에는 목소리 목록 권한(voices_read)이 없습니다 - 목소리 ID를 직접 넣으면 들어 볼 수 있습니다 '
                               '(목록도 보려면 ElevenLabs API 키 설정에서 Voices 읽기 권한을 켜 주세요)') from None
        raise
    return [{'id': v.get('voice_id'), 'name': v.get('name') or v.get('voice_id'),
             'labels': ' · '.join(str(x) for x in (v.get('labels') or {}).values() if x)}
            for v in got.get('voices') or [] if v.get('voice_id')]


def voice_params(voice, model, instructions, text):
    """Checked {voice, model, instructions, text}; instructions dropped for tts-1 and ElevenLabs (not sent)."""
    voice, model = str(voice or '').strip(), str(model or TTS_MODELS[0]).strip()
    instructions, text = ' '.join(str(instructions or '').split()), ' '.join(str(text or '').split())
    if provider_of(model) == 'elevenlabs':
        if model not in ELEVEN_MODELS:
            raise ValueError('모델은 ' + ' · '.join(ELEVEN_MODELS))
        if not VOICE_ID.fullmatch(voice):
            raise ValueError('ElevenLabs 목소리를 골라 주세요 (목소리 ID)')
        instructions = ''
    else:
        if voice not in VOICES:
            raise ValueError('목소리를 골라 주세요')
        if model not in TTS_MODELS:
            raise ValueError('모델은 ' + ' · '.join(TTS_MODELS + ELEVEN_MODELS))
    if len(instructions) > 1000:
        raise ValueError('말투 지시는 1000자까지')
    if not text or len(text) > 300:
        raise ValueError('샘플 대사는 1~300자')
    if model.startswith('tts-1'):
        instructions = ''
    return {'voice': voice, 'model': model, 'instructions': instructions, 'text': text}


def speak(p):
    """mp3 bytes of p['text'] in that voice: ElevenLabs for eleven_* models, else OpenAI (seethrough/redraw.py key)."""
    if provider_of(p['model']) == 'elevenlabs':
        body = {'text': p['text'], 'model_id': p['model'], 'voice_settings': dict(ELEVEN_SETTINGS)}
        return _eleven('POST', f"/v1/text-to-speech/{p['voice']}?output_format=mp3_44100_128", body)
    sys.path.insert(0, os.path.join(ROOT, 'seethrough'))
    import redraw
    try:
        key = redraw._key()
    except (OSError, ValueError, KeyError):
        raise RuntimeError('OpenAI 키를 먼저 넣어 주세요') from None
    body = {'model': p['model'], 'input': p['text'], 'voice': p['voice'], 'response_format': 'mp3'}
    if p['instructions']:
        body['instructions'] = p['instructions']
    r = urllib.request.Request(TTS_ENDPOINT, data=json.dumps(body).encode(), method='POST',
                               headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f'OpenAI {e.code}: {e.read().decode("utf-8", "replace")[:300]}') from None
    except urllib.error.URLError as e:
        raise RuntimeError(f'OpenAI에 연결하지 못했습니다: {e.reason}') from None


def set_voice(mate_id, p=None, sample_path=None):
    """PUT the mate's voice and its sample together (all four fields; p=None clears them: the backend's defaults)."""
    p = p or {}
    return _api('PUT', f'/internal/content/mates/{int(mate_id)}/voice',
                {'voice': p.get('voice'), 'model': p.get('model'), 'instructions': p.get('instructions') or None,
                 'samplePath': sample_path})


# ---------------------------------------------------------------- SQL (a record of what was registered)
def q(s):
    return "'" + str(s).replace("'", "''") + "'"


def sql(bundle, prefix, scale=1.0, offset=(0, 0), title=''):
    """The rows that register the uploaded model (one statement; ids come from the database)."""
    m = json.load(open(os.path.join(bundle, 'model.json'), encoding='utf-8'))
    ex = m.get('expressions') or []
    mo = m.get('motions') or []
    try:
        table = json.load(open(os.path.join(ROOT, 'engine', 'reactions.default.json'), encoding='utf-8'))['reactions']
    except (OSError, ValueError, KeyError):
        table = {}
    by_label = {e.get('label') or e['name']: e['name'] for e in ex}
    by_label.update({e['name']: e['name'] for e in ex})
    reacts = []
    for trig, rows in table.items():
        for r in rows:
            e = by_label.get(r.get('expression'))
            if e:
                reacts.append((trig, r.get('intensity'), e))
    lines = [f'-- Aliving2D 모델 {title} - Supabase 버킷 {BUCKET}/{prefix} ({time.strftime("%Y-%m-%d")}, py/capsule_upload.py)',
             '-- 표정 name = 파일 영문 이름, label = 한국어 (schema.sql: Aliving2D는 name이 영문). 반응은 engine/reactions.default.json(= 시드 반응표)',
             '-- 메이트에 붙이기: UPDATE characters SET model_id = <아래에서 생긴 live2d_models.id> WHERE id = <메이트 id>;',
             'WITH m AS (',
             '    INSERT INTO live2d_models (storage_prefix, model_json_path, scale, offset_x, offset_y, format)',
             f"    VALUES ({q(prefix)}, 'model.json', {scale:.2f}, {int(offset[0])}, {int(offset[1])}, 'ALIVING2D_V2')",
             '    RETURNING id',
             ')']
    if ex:
        vals = ',\n'.join(f'        ({q(e["name"])}, {q(e.get("label") or e["name"])}, {q(e["file"])})' for e in ex)
        lines += [', e AS (',
                  '    INSERT INTO live2d_expressions (model_id, name, label, file_path)',
                  '    SELECT m.id, x.name, x.label, x.file FROM m, (VALUES',
                  vals,
                  '    ) AS x (name, label, file)',
                  '    RETURNING id, name',
                  ')']
    if mo:
        vals = ',\n'.join(f'        ({q(x["group"])}, {q(x["name"])}, {q(x.get("label") or x["name"])}, {q(x["file"])})' for x in mo)
        lines += [', mo AS (',
                  '    INSERT INTO live2d_motions (model_id, group_name, name, label, file_path)',
                  '    SELECT m.id, x.g, x.name, x.label, x.file FROM m, (VALUES',
                  vals,
                  '    ) AS x (g, name, label, file)',
                  '    RETURNING id',
                  ')']
    if ex and reacts:
        vals = ',\n'.join(f'    ({q(t)}, {"NULL::smallint" if i is None else i}, {q(n)})' for t, i, n in reacts)
        lines += ['INSERT INTO live2d_reaction_maps (model_id, trigger_type, intensity, expression_id)',
                  'SELECT m.id, r.trig, r.intensity, e.id FROM m, (VALUES',
                  vals,
                  ') AS r (trig, intensity, expr)',
                  'JOIN e ON e.name = r.expr;']
    else:
        lines += ['SELECT id FROM m;']
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    if sys.argv[1:2] == ['--runtime']:              # python py/capsule_upload.py --runtime <modelId> ...
        rt = runtime()
        print(rt)
        for mid in sys.argv[2:]:
            set_runtime(mid, rt)
            print(f'model {mid}: ok')
        sys.exit(0)
    b, n = sys.argv[1], sys.argv[2]
    res = upload(b, n, lambda i, k: print(f'\r{i}/{k}', end='', flush=True))
    print('\n' + res['url'])
    print(sql(b, res['prefix'], title=n))
