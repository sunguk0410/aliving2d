"""Local static server for Aliving2D (npm start).

Serves the v2 dashboard (/ -> /studio/) and model viewer from this folder to this PC only:
requests must come from localhost with a matching Host/Origin, dot-files and
Python/batch sources are never served, and only GET/HEAD are allowed (plus one
same-origin POST that installs see-through, below).

see-through (picture -> parts PSD) comes along: on a PC with an NVIDIA GPU the
conversion server is started in the background once it is installed, and the
editor can install it with a button (seethrough/manager.py). --no-seethrough
turns that off.
"""
import argparse
import json
import mimetypes
import os
import re
import subprocess
import sys
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = str(Path(__file__).resolve().parent)
sys.path.insert(0, str(Path(ROOT) / 'seethrough'))
import manager as seethrough  # noqa: E402  (standard library only)
import redraw  # noqa: E402  (the OpenAI key, standard library only)

SEETHROUGH_PORT = seethrough.DEFAULT_PORT

# v2 dashboard jobs: one folder per picture (py/pipeline.py writes status.json and every step's files there)
WORK = Path(ROOT) / 'work'
EXTRAS = ('physics', 'arms', 'body', 'fx', 'presets')     # py/artisan.py EXTRAS
JOB_ID = __import__('re').compile(r'[0-9]{4}-[0-9]{6}-[0-9a-f]{4}|[a-z0-9_-]{1,40}')
STEP_KEYS = ('prepare', 'base', 'upscale', 'body', 'headcrop', 'head', 'mouth', 'smile', 'ears', 'earsplit', 'outfits',
             'rig', 'front', 'parts')   # the last two: jobs from before the waist-up base


def pid_alive(pid):
    if not pid:
        return False
    if os.name == 'nt':
        r = subprocess.run(['tasklist', '/FI', f'PID eq {int(pid)}', '/NH'], capture_output=True, text=True)
        return str(int(pid)) in r.stdout
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def capsule():
    sys.path.insert(0, os.path.join(ROOT, 'py'))
    import capsule_upload
    return capsule_upload


def capsule_target(d):
    """The mate this job's model goes on ({mateId, mateName}), chosen once: later uploads swap its model."""
    try:
        return json.loads((d / 'capsule_target.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def capsule_attach(C, d, u, spec=None):
    """Puts uploaded version u on the job's mate: the saved target, else spec = {mateId} (an existing mate) or
    {mateName, oneLiner} (a new one), which then becomes the target. Sets u['mateId']."""
    t = capsule_target(d)
    if t.get('mateId'):
        C.set_model(int(t['mateId']), u['modelId'])
        u['mateId'], u['mateName'] = t['mateId'], t.get('mateName')
        return u
    spec = spec or {}
    if spec.get('mateId'):
        C.set_model(int(spec['mateId']), u['modelId'])
        t = {'mateId': int(spec['mateId']), 'mateName': spec.get('mateName') or ''}
    else:
        nm = str(spec.get('mateName') or '').strip()
        if not nm:
            raise ValueError('메이트를 고르거나 새 메이트 이름을 넣어 주세요')
        r = C.create_mate(nm, str(spec.get('oneLiner') or '').strip() or None, u['modelId'])
        t = {'mateId': r.get('mateId'), 'mateName': nm}
    (d / 'capsule_target.json').write_text(json.dumps(t, ensure_ascii=False), encoding='utf-8')
    u['mateId'], u['mateName'] = t['mateId'], t['mateName']
    return u


def capsule_auto_images(C, d, force=False):
    """The mate's illustration and card made from the job's base illustration (capsule_upload.auto_images), sent
    up and registered in one PATCH; undone if the backend refuses. A picture put in by hand is kept unless force
    (the dashboard's 「원화로 다시 만들기」); the same base illustration is not sent again. Returns the kinds sent."""
    import time as _time
    t = capsule_target(d)
    if not t.get('mateId'):
        raise ValueError('먼저 모델을 올려 메이트를 정해 주세요')
    hist = capsule_history(d)
    folder = (hist[0].get('name') if hist else '') or ''
    imgs, src = C.auto_images(str(d))
    media = dict(t.get('media') or {})
    kinds = [k for k in ('illustration', 'card')
             if force or not media.get(k) or (media[k].get('auto') and media[k].get('src') != src)]
    if not kinds:
        return []
    sent = []
    try:
        for k in kinds:
            sent.append(dict(C.upload_media(imgs[k], folder, k), auto=True, src=src, at=_time.time()))
        C.set_images(int(t['mateId']), **{u['kind']: u['path'] for u in sent})
    except BaseException:
        C.remove([u['path'] for u in sent])
        raise
    for u in sent:
        media[u['kind']] = u
    t['media'] = media
    (d / 'capsule_target.json').write_text(json.dumps(t, ensure_ascii=False), encoding='utf-8')
    return kinds


def capsule_history(d):
    try:
        return json.loads((d / 'capsule.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []


class UploadError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def capsule_upload_job(d, job_id, name, scale=1.0, mate=None):
    """'캡슐에 올리기': the job's bundle to Supabase Storage <name>/v<n>/ + the SQL that registers it
    (py/capsule_upload.py), registered in the backend and put on the job's mate with its pictures and outfits.
    Kept in work/<job>/capsule/ (the SQL) and capsule.json (the list). UploadError when nothing went up."""
    import time as _time
    bundle = Path(ROOT) / 'bundles' / job_id
    if not (bundle / 'model.json').is_file():
        raise UploadError('모델이 아직 없습니다', 404)
    try:                                              # a rig run rewrites the bundle: never upload half of it
        st = json.loads((d / 'status.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        st = {}
    if st.get('state') in ('running', 'starting') and pid_alive(st.get('pid')):
        raise UploadError('모델을 만드는 중입니다. 끝난 뒤 올려 주세요', 409)
    C = capsule()
    try:
        res = C.upload(str(bundle), name)
    except (ValueError, RuntimeError, OSError) as err:
        raise UploadError(str(err)) from err
    if C.info()['backend']['ready']:                  # registered in the backend's database (ADR 0033)
        try:
            res['modelId'] = C.register(str(bundle), res['prefix'], scale=scale)['modelId']
        except Exception as err:  # noqa: BLE001 - not registered: the upload is undone too (all or nothing)
            left = C.remove(res['paths'])
            msg = f'백엔드 등록 실패 - 올린 파일도 지웠습니다: {err}'
            if left:
                msg += f' (지우지 못한 파일 {len(left)}개: {res["prefix"]})'
            raise UploadError(msg) from err
    res.pop('paths', None)
    if res.get('modelId') and (capsule_target(d) or mate):   # on the job's mate, by itself
        try:
            capsule_attach(C, d, res, mate)
        except Exception as err:  # noqa: BLE001 - shown on the dashboard
            res['attachError'] = f'{err}'
        if res.get('mateId'):                        # its pictures from the base illustration (the model stays up)
            try:
                res['images'] = capsule_auto_images(C, d)
            except Exception as err:  # noqa: BLE001 - shown on the dashboard
                res['imagesError'] = f'{err}'
            try:                                     # the outfits with a capsule code (ADR 0041)
                res['outfitCodes'] = capsule_outfits(C, d, name)
            except Exception as err:  # noqa: BLE001 - shown on the dashboard (the model stays up)
                res['outfitsError'] = f'{err}'
    sql = C.sql(str(bundle), res['prefix'], scale=scale, title=f'{name} v{res["version"]} (작업 {job_id})')
    (d / 'capsule').mkdir(exist_ok=True)
    fn = f'{name}-v{res["version"]}.sql'
    (d / 'capsule' / fn).write_text(sql, encoding='utf-8')
    res.update(sql=sql, sql_file=f'work/{job_id}/capsule/{fn}', at=_time.time())
    hist = capsule_history(d)
    hist.insert(0, res)
    (d / 'capsule.json').write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding='utf-8')
    return res


OUTFITS_LOCK = __import__('threading').Lock()


def outfits_auto_pending(d):
    """Outfits put in with 「다 만들면 캡슐에 올리기」 (outfits.json 'auto': {ids, at}): None when nothing waits."""
    a = outfits_file(d).get('auto')
    return a if isinstance(a, dict) and a.get('ids') else None


def outfits_auto_tick():
    """Uploads a job's model to its mate by itself once the outfits put in to go up are all made (or failed) and
    the model rigged with them: the same as '캡슐에 올리기' with the last upload's folder and scale. The result
    (or why not) stays in outfits.json 'autoDone' for the dashboard."""
    import time as _time
    if not WORK.is_dir():
        return
    for d in WORK.iterdir():
        try:
            a = outfits_auto_pending(d)
            if not a:
                continue
            st = json.loads((d / 'status.json').read_text(encoding='utf-8'))
            if st.get('state') in ('running', 'starting') and pid_alive(st.get('pid')):
                continue
            items = {o['id']: o for o in outfit_list(d)}
            ids = [i for i in a['ids'] if i in items]
            if any(items[i]['status'] in ('waiting', 'running') for i in ids):
                continue                                     # not made yet (or stopped: wait for 여기부터 다시)
            try:
                m = json.loads((Path(ROOT) / 'bundles' / d.name / 'model.json').read_text(encoding='utf-8'))
                built = {o.get('name') for o in m.get('outfits') or []}
            except (OSError, ValueError):
                built = set()
            if any(items[i]['status'] == 'done' and i not in built for i in ids):
                continue                                     # not rigged with them yet
            done = {'at': _time.time(), 'ids': ids}
            hist, t = capsule_history(d), capsule_target(d)
            made = [i for i in ids if items[i]['status'] == 'done']
            if not made:
                done['error'] = '만들어진 의상이 없어 올리지 않았습니다'
            elif not t.get('mateId') or not hist:
                done['error'] = '메이트가 없어 올리지 않았습니다 (먼저 캡슐에 한 번 올려 주세요)'
            else:
                try:
                    res = capsule_upload_job(d, d.name, hist[0]['name'], float(hist[0].get('scale') or 1.0))
                    done.update(version=res.get('version'), name=res.get('name'), outfitCodes=res.get('outfitCodes'),
                                error=res.get('outfitsError') or res.get('attachError'))
                except UploadError as err:
                    if err.status == 409:
                        continue
                    done['error'] = str(err)
            with OUTFITS_LOCK:
                got = outfits_file(d)
                if (got.get('auto') or {}).get('at') == a.get('at'):
                    got.pop('auto', None)
                got['autoDone'] = done
                (d / 'outfits.json').write_text(json.dumps(got, ensure_ascii=False), encoding='utf-8')
        except Exception:  # noqa: BLE001 - the next job, the next tick
            import traceback
            traceback.print_exc()


def outfits_auto_loop():
    import time as _time
    while True:
        _time.sleep(15)
        outfits_auto_tick()


def kill_job(pid):
    """Stop a pipeline this server started (v2_start) and everything it started."""
    if pid and pid_alive(pid):
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(int(pid)), '/T', '/F'], capture_output=True)
        else:
            os.kill(int(pid), 9)


def v2_jobs():
    out = []
    if WORK.is_dir():
        for d in WORK.iterdir():
            f = d / 'status.json'
            if f.is_file():
                try:
                    j = json.loads(f.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                if j.get('state') in ('running', 'starting') and j.get('pid') and not pid_alive(j['pid']):
                    j['state'] = 'error'          # the pipeline process is gone (closed, crashed)
                    j['dead'] = True
                    for s in (j.get('steps') or {}).values():
                        if s.get('status') == 'running':
                            s['status'], s['error'] = 'error', '작업 프로세스가 꺼졌습니다 (여기부터 다시 눌러 주세요)'
                try:
                    j['options'] = json.loads((d / 'options.json').read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    j['options'] = {}
                if j['options'].get('name'):         # renamed on a dashboard
                    j['name'] = j['options']['name']
                j['outfits'] = outfit_list(d)
                of = outfits_file(d)
                j['outfitBase'] = of.get('base') or {}
                j['outfitAuto'] = {'pending': (of.get('auto') or {}).get('ids') or [], 'done': of.get('autoDone')}
                t = capsule_target(d)
                j['capsuleMate'] = {'id': t['mateId'], 'name': t.get('mateName')} if t.get('mateId') and capsule_history(d) else None
                out.append(j)
    out.sort(key=lambda j: j.get('created', 0), reverse=True)
    return out


OUTFIT_ID = __import__('re').compile(r'o[0-9a-f]{4,12}')


def outfit_list(d):
    """The job's outfits (py/outfit.py): [{id, name, file, status, error, picture}] - picture = the dressed
    drawing once it is lined up."""
    try:
        items = json.loads((d / 'outfits.json').read_text(encoding='utf-8')).get('list', [])
    except (OSError, ValueError):
        return []
    out = []
    for o in items:
        if not isinstance(o, dict) or not OUTFIT_ID.fullmatch(str(o.get('id', ''))):
            continue
        od = d / 'outfits' / o['id']
        try:
            st = json.loads((od / 'state.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            st = {}
        out.append(dict(o, status=st.get('status') or 'waiting', error=st.get('error'),
                        picture=f'outfits/{o["id"]}/outfit.png' if (od / 'outfit.png').is_file() else None))
    return out


def outfits_file(d):
    try:
        return json.loads((d / 'outfits.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save_outfits(d, items, base=None):
    """list: [{id, name, file, code, image}] (code = the capsule outfit code, image = its picture in the bucket);
    base: the picture's own clothes {code, image} (kept as it is when not given)."""
    keep = [{k: o[k] for k in ('id', 'name', 'file', 'code', 'image') if k in o} for o in items]
    old = outfits_file(d)
    got = {k: old[k] for k in ('auto', 'autoDone') if k in old}    # 「다 만들면 캡슐에 올리기」
    got['list'] = keep
    b = old.get('base') if base is None else base
    if b:
        got['base'] = b
    (d / 'outfits.json').write_text(json.dumps(got, ensure_ascii=False), encoding='utf-8')


def capsule_outfits(C, d, folder=None):
    """The job's mate's outfits in the capsule (Backend_lab ADR 0041 · #265): every outfit with a code - the
    picture's own clothes too - with its picture (sent to the bucket once per picture), registered as a whole
    (the backend deletes outfits not sent, so nothing is sent while no outfit has a code). No model of its own:
    the outfits are inside the mate's model (setOutfit; the front finds the label = the code). Returns the codes."""
    t = capsule_target(d)
    if not t.get('mateId'):
        return None
    items, base = outfit_list(d), dict(outfits_file(d).get('base') or {})
    # the picture without its background (outfit.cutout, made at the rig), else the plain one
    pick = lambda *ps: next((p for p in ps if p.is_file()), ps[-1])
    todo = [(o, pick(d / 'outfits' / o['id'] / 'outfit_cut.png', d / 'outfits' / o['id'] / 'outfit.png'))
            for o in items if o.get('code') and o.get('status') == 'done']
    if base.get('code'):
        todo.insert(0, (base, pick(d / 'base_cut.png', d / 'base_2x.png')))
    if not todo:
        return []
    if not folder:
        hist = capsule_history(d)
        folder = (hist[0].get('name') if hist else '') or ''
    sent, rows = [], []
    try:
        for o, png in todo:
            img = o.get('image') or {}
            if png.is_file():
                data, src = C.outfit_image(str(png))
                if img.get('src') != src:
                    u = C.upload_outfit_image(data, folder, o['code'])
                    sent.append(u['path'])
                    img = o['image'] = {'path': u['path'], 'src': src}
            rows.append({'code': o['code'], 'name': (o.get('name') or '기본 옷')[:40], 'imagePath': img.get('path'),
                         'modelId': None})
        C.set_outfits(int(t['mateId']), rows)
    except BaseException:
        C.remove(sent)
        raise
    save_outfits(d, items, base or None)
    return [r['code'] for r in rows]


def v2_start(job_dir, start=None):
    """Run the pipeline for a job folder in the see-through Python, in the background (survives this request)."""
    sys.path.insert(0, str(Path(ROOT) / 'seethrough'))
    import desktop  # noqa: E402
    py = desktop.venv_python()
    if not os.path.isfile(py):
        raise RuntimeError('그림 도구(see-through)가 설치되어 있지 않습니다')
    cmd = [py, str(Path(ROOT) / 'py' / 'pipeline.py'), str(job_dir)] + (['--from', start] if start else [])
    log = open(job_dir / 'pipeline.log', 'a', encoding='utf-8')
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
    if os.name != 'nt':
        subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        return
    # npm runs this server inside a Windows job object that is closed (with every process in it) when npm stops;
    # break away from it so a 40-minute pipeline survives restarting the server
    # CREATE_NO_WINDOW, not DETACHED_PROCESS: a detached process has no console, so every console program it
    # starts (the venv python, see-through) would open its own window; a hidden console is shared instead
    base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env,
                         creationflags=base | 0x01000000)          # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env, creationflags=base)


def local_seethrough(port=None):
    """{url, mode, gpu, busy} of a tokenless see-through server on this PC, or None."""
    return seethrough.probe(port or SEETHROUGH_PORT)

for ext, mime in {'.wasm': 'application/wasm', '.data': 'application/octet-stream',
                  '.binarypb': 'application/octet-stream', '.psd': 'application/octet-stream',
                  '.ipynb': 'application/x-ipynb+json', '.json': 'application/json',
                  '.md': 'text/markdown; charset=utf-8', '.js': 'text/javascript'}.items():
    mimetypes.add_type(mime, ext)


class Handler(SimpleHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def same_origin(self):
        host = self.headers.get('Host', '')
        allowed = {f'{name}:{self.server.server_port}' for name in ('localhost', '127.0.0.1', '[::1]')}
        origin = self.headers.get('Origin')
        if host not in allowed or (origin and origin != 'http://' + host):
            self.send_error(403, 'Local same-origin requests only')
            return False
        return True

    def hidden_path(self):
        path = unquote(urlsplit(self.path).path).replace('\\', '/')
        parts = path.split('/')
        return any(p.startswith('.') and p not in ('', '.') for p in parts) or \
            path.lower().rstrip('/').endswith(('.py', '.pyc', '.bat'))

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        # files change in place (a rig run rewrites bundles/<id>/parts/*.png under the same names): always ask
        # again - unchanged files come back as a cheap 304 (Last-Modified)
        if not any(b'Cache-Control' in h for h in getattr(self, '_headers_buffer', [])):
            self.send_header('Cache-Control', 'no-cache')
        super().end_headers()

    def do_GET(self):
        if not self.same_origin():
            return
        if urlsplit(self.path).path == '/':
            self.send_response(302)
            self.send_header('Location', '/studio/')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if urlsplit(self.path).path == '/api/v2/jobs':
            return self._json({'jobs': v2_jobs(), 'seethrough': local_seethrough(), 'openai': redraw.key_info(),
                               'capsule': capsule().info()})
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/capsule', urlsplit(self.path).path)
        if m and JOB_ID.fullmatch(m.group(1)):       # what this job has uploaded so far
            return self._json({'uploads': capsule_history(WORK / m.group(1)), 'capsule': capsule().info(),
                               'target': capsule_target(WORK / m.group(1)),
                               'elevenlabs': capsule().eleven_key_info()})
        if urlsplit(self.path).path == '/api/v2/elevenlabs/voices':   # the account's voices for the voice box
            try:
                return self._json({'voices': capsule().eleven_voices()})
            except RuntimeError as err:
                return self._json({'error': str(err)}, 400)
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/export', urlsplit(self.path).path)
        if m:                                       # the capsule zip (py/export_capsule.py)
            return self._export(m.group(1))
        if urlsplit(self.path).path == '/local-config.json':
            # Probed here (not from the page) so the editor never logs a failed connection.
            return self._json({'seethrough': local_seethrough(), 'setup': self._manager_info(), 'redraw': redraw.key_info()})
        if self.hidden_path():
            self.send_error(404)
            return
        super().do_GET()

    def do_HEAD(self):
        if not self.same_origin():
            return
        if self.hidden_path():
            self.send_error(404)
            return
        super().do_HEAD()

    def _not_allowed(self):
        # Drain a small body first: answering before reading it makes Windows reset the connection.
        try:
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            size = 0
        if 0 < size <= 1 << 20:
            self.rfile.read(size)
        self.close_connection = True
        self.send_error(405)

    def _export(self, job_id):
        bundle = os.path.join(ROOT, 'bundles', job_id)
        if not os.path.exists(os.path.join(bundle, 'model.json')):
            return self._json({'error': '모델이 아직 없습니다'}, 404)
        sys.path.insert(0, os.path.join(ROOT, 'py'))
        from export_capsule import make_zip
        data = make_zip(bundle, job_id)
        self.send_response(200)
        self.send_header('Content-Type', 'application/zip')
        self.send_header('Content-Disposition', f'attachment; filename="{job_id}_capsule.zip"')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _manager_info(self):
        m = getattr(self.server, 'seethrough', None)
        return m.info() if m else None

    def _save_expression(self):
        """An expression the user set with the sliders: {name, label?, params: {id: value}, model?} or
        {name, delete: true}. Kept in expressions.user.json (every model built later gets it) and, with model =
        'bundles/<id>/model.json', written into that bundle at once (model.json + expressions/<name>.exp3.json)."""
        try:
            got = json.loads(self._body(65536) or b'{}')
        except ValueError:
            return self._json({'error': '잘못된 요청'}, 400)
        name = got.get('name')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', name):
            return self._json({'error': '이름은 영문·숫자·_·- 40자까지'}, 400)
        delete = got.get('delete') is True
        params = got.get('params') or {}
        if not delete and (not isinstance(params, dict) or not params or len(params) > 200 or not all(
                isinstance(k, str) and re.fullmatch(r'\w{1,40}', k) and isinstance(v, (int, float)) and abs(v) < 1e3
                for k, v in params.items())):
            return self._json({'error': '잘못된 파라미터'}, 400)
        label = str(got.get('label') or name)[:40]
        f = Path(ROOT) / 'expressions.user.json'
        try:
            table = json.loads(f.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            table = {'format': 'capsule-user-expressions', 'expressions': {}}
        ex = table.setdefault('expressions', {})
        if delete:
            ex.pop(name, None)
        else:
            prev = ex.get(name) or {}
            ex[name] = {'label': label, 'params': {k: round(float(v), 4) for k, v in params.items()}}
            if prev.get('add'):                       # the pose part (expressions.user.json 'add') stays
                ex[name]['add'] = prev['add']
        f.write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding='utf-8')
        bundle = got.get('model')
        mm = re.fullmatch(r'(?:\.\./|/)?bundles/([A-Za-z0-9_-]{1,40})/model\.json', bundle or '')
        if mm:
            d = Path(ROOT) / 'bundles' / mm.group(1)
            mf = d / 'model.json'
            if mf.is_file():
                model = json.loads(mf.read_text(encoding='utf-8'))
                ids = {q['id'] for q in model.get('params', [])}
                lst = [e for e in model.get('expressions', []) if e.get('name') != name]
                fn = f'expressions/{name}.exp3.json'
                if delete:
                    (d / fn).unlink(missing_ok=True)
                else:
                    vals = {k: round(float(v), 4) for k, v in params.items() if k in ids}
                    add = {k: v for k, v in (ex[name].get('add') or {}).items() if k in ids}
                    (d / 'expressions').mkdir(exist_ok=True)
                    (d / fn).write_text(json.dumps({      # = export_bundle.exp3: the face overwritten, the pose added
                        'Type': 'Live2D Expression', 'FadeInTime': 0.3, 'FadeOutTime': 0.3,
                        'Parameters': [{'Id': k, 'Value': v, 'Blend': 'Overwrite'} for k, v in vals.items()]
                        + [{'Id': k, 'Value': v, 'Blend': 'Add'} for k, v in add.items()]},
                        ensure_ascii=False, indent=1), encoding='utf-8')
                    e = {'name': name, 'label': label, 'file': fn, 'params': vals}
                    if add:
                        e['add'] = add
                    lst.append(e)
                model['expressions'] = lst
                mf.write_text(json.dumps(model, separators=(',', ':')), encoding='utf-8')
        return self._json({'expressions': ex})

    def _body(self, limit):
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            n = -1
        if n < 0 or n > limit:
            return None
        return self.rfile.read(n) if n else b''

    def do_POST(self):
        # Writes from the dashboard pages only: see-through 「설치하기」, the OpenAI key, /api/v2/*.
        # Browsers always send Origin on fetch POST, so requiring it (and same_origin) keeps other pages out.
        path = urlsplit(self.path).path
        if path.startswith('/api/v2/') and self.headers.get('Origin'):
            if not self.same_origin():
                return
            return self._v2_post(path)
        if path == '/api/capsule/config' and self.headers.get('Origin'):
            if not self.same_origin():
                return
            try:
                got = json.loads(self._body(8192) or b'{}')
                return self._json(capsule().save(got.get('url'), got.get('key'), got.get('api'), got.get('token')))
            except (ValueError, AttributeError) as err:
                return self._json({'error': str(err)}, 400)
        if path not in ('/api/seethrough/install', '/api/redraw/key') or not self.headers.get('Origin'):
            return self._not_allowed()
        if not self.same_origin():
            return
        if path == '/api/seethrough/install':
            m = getattr(self.server, 'seethrough', None)
            started = bool(m and m.install())
            return self._json({'started': started, 'setup': self._manager_info()}, 200 if started else 409)
        if path == '/api/redraw/key':
            body = self._body(4096)
            try:
                info = redraw.save_key(json.loads(body or b'{}').get('key', ''))
            except (ValueError, AttributeError) as err:
                return self._json({'error': str(err)}, 400)
            return self._json(info)
        return self._not_allowed()

    def _v2_post(self, path):
        import re
        import secrets
        import time as _time
        if path == '/api/v2/jobs':
            body = self._body(40 * 1024 * 1024)
            if not body:
                self.close_connection = True
                return self._json({'error': '그림은 40MB 이하로 보내 주세요'}, 413)
            ext = {bytes([0x89]) + b'PNG': 'png', bytes([0xFF, 0xD8, 0xFF]): 'jpg', b'RIFF': 'webp'}
            kind = next((e for sig, e in ext.items() if body.startswith(sig)), None)
            if not kind:
                return self._json({'error': 'PNG / JPG / WEBP 그림만 올릴 수 있습니다'}, 400)
            jid = _time.strftime('%m%d-%H%M%S') + '-' + secrets.token_hex(2)
            d = WORK / jid
            d.mkdir(parents=True)
            (d / f'input.{kind}').write_bytes(body)
            name = unquote(self.headers.get('X-Name', '') or jid)[:60]
            (d / 'status.json').write_text(json.dumps({'id': jid, 'name': name, 'created': _time.time(),
                                                       'state': 'starting', 'input': f'input.{kind}', 'steps': {}}, ensure_ascii=False), encoding='utf-8')
            try:
                v2_start(d)
            except RuntimeError as err:
                return self._json({'error': str(err)}, 409)
            return self._json({'id': jid}, 202)
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/rerun', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            d = WORK / m.group(1)
            start = urlsplit(self.path).query.partition('from=')[2].split('&')[0] or None
            if not (d / 'status.json').is_file() or (start and start not in STEP_KEYS):
                return self._json({'error': '작업이 없습니다'}, 404)
            st = json.loads((d / 'status.json').read_text(encoding='utf-8'))
            if st.get('state') in ('running', 'starting') and pid_alive(st.get('pid')):
                return self._json({'error': '아직 진행 중입니다'}, 409)
            try:
                v2_start(d, start)
            except RuntimeError as err:
                return self._json({'error': str(err)}, 409)
            return self._json({'id': m.group(1)}, 202)
        if path == '/api/v2/expressions':
            return self._save_expression()
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/outfits/auto', path)
        if m and JOB_ID.fullmatch(m.group(1)):          # 「다 만들면 캡슐에 올리기」 cancelled
            d = WORK / m.group(1)
            with OUTFITS_LOCK:
                got = outfits_file(d)
                if got.pop('auto', None) is not None:
                    (d / 'outfits.json').write_text(json.dumps(got, ensure_ascii=False), encoding='utf-8')
            return self._json({'ok': True})
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/outfits/(o[0-9a-f]{4,12}|base)/code', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            return self._outfit_code(WORK / m.group(1), m.group(2))
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/outfits(?:/(o[0-9a-f]{4,12})/(delete|retry))?', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            return self._outfit_post(WORK / m.group(1), m.group(2), m.group(3))
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/options', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            # per-job rig options, in their own file (the running pipeline rewrites status.json)
            d = WORK / m.group(1)
            if not (d / 'status.json').is_file():
                return self._json({'error': '작업이 없습니다'}, 404)
            try:
                got = json.loads(self._body(4096) or b'{}')
            except ValueError:
                return self._json({'error': '잘못된 옵션'}, 400)
            f = d / 'options.json'
            try:
                opts = json.loads(f.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                opts = {}
            for k in ('ears', 'earCover'):         # true / false, or null = automatic
                if k in got and (got[k] is None or isinstance(got[k], bool)):
                    if got[k] is None:
                        opts.pop(k, None)
                    else:
                        opts[k] = got[k]
            if isinstance(got.get('name'), str):         # the name shown on the dashboards (rename)
                nm = ' '.join(got['name'].split())[:60]
                if nm:
                    opts['name'] = nm
                else:
                    opts.pop('name', None)
            if 'extras' in got and isinstance(got['extras'], list):   # artisan.EXTRAS the model gets on top
                opts['extras'] = sorted({x for x in got['extras'] if x in EXTRAS})
            f.write_text(json.dumps(opts), encoding='utf-8')
            return self._json({'options': opts})
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/capsule', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            return self._capsule_upload(WORK / m.group(1), m.group(1))
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/capsule/target', path)
        if m and JOB_ID.fullmatch(m.group(1)):         # forget the job's mate (the next upload asks again)
            (WORK / m.group(1) / 'capsule_target.json').unlink(missing_ok=True)
            return self._json({'target': {}})
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/capsule/mate', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            return self._capsule_mate(WORK / m.group(1))
        if path == '/api/v2/elevenlabs/key':          # the voice box's ElevenLabs key (.local/elevenlabs.json)
            try:
                return self._json(capsule().save_eleven_key(json.loads(self._body(4096) or b'{}').get('key', '')))
            except (ValueError, AttributeError) as err:
                return self._json({'error': str(err)}, 400)
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/capsule/voice(/preview|/clear)?', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            return self._capsule_voice(WORK / m.group(1), (m.group(2) or '/set')[1:])
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/capsule/media/auto', path)
        if m and JOB_ID.fullmatch(m.group(1)):       # 「원화로 다시 만들기」: replaces pictures put in by hand too
            C = capsule()
            if not C.info()['backend']['ready']:
                return self._json({'error': '백엔드 주소와 관리용 토큰을 먼저 넣어 주세요'}, 400)
            try:
                sent = capsule_auto_images(C, WORK / m.group(1), force=True)
            except Exception as err:  # noqa: BLE001 - shown on the dashboard
                return self._json({'error': str(err)}, 400)
            return self._json({'sent': sent, 'media': capsule_target(WORK / m.group(1)).get('media') or {}})
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/capsule/media/(illustration|card)(/clear)?', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            return self._capsule_media(WORK / m.group(1), m.group(2), bool(m.group(3)))
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/stop', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            d = WORK / m.group(1)
            f = d / 'status.json'
            if not f.is_file():
                return self._json({'error': '작업이 없습니다'}, 404)
            st = json.loads(f.read_text(encoding='utf-8'))
            kill_job(st.get('pid'))
            st['state'], st['pid'] = 'error', None
            for s in (st.get('steps') or {}).values():
                if s.get('status') == 'running':
                    s['status'], s['error'] = 'error', '멈춤 버튼으로 멈췄습니다'
            f.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding='utf-8')
            return self._json({'stopped': True})
        m = re.fullmatch(r'/api/v2/jobs/([A-Za-z0-9_-]{1,40})/delete', path)
        if m and JOB_ID.fullmatch(m.group(1)):
            # the job's folder (work/<id>) and its model (bundles/<id>); a running pipeline is stopped first
            import shutil as _sh
            d = WORK / m.group(1)
            f = d / 'status.json'
            if not f.is_file():
                return self._json({'error': '작업이 없습니다'}, 404)
            try:
                kill_job(json.loads(f.read_text(encoding='utf-8')).get('pid'))
            except (OSError, ValueError):
                pass
            left = []
            for p in (d, Path(ROOT) / 'bundles' / m.group(1)):
                for _ in range(5):              # Windows: files the killed processes held are freed a moment later
                    if not p.exists():
                        break
                    _sh.rmtree(p, ignore_errors=True)
                    if p.exists():
                        _time.sleep(0.4)
                if p.exists():
                    left.append(p.name)
            if left:
                return self._json({'error': '일부 파일을 지우지 못했습니다 (다른 프로그램이 쓰는 중)'}, 500)
            return self._json({'deleted': True})
        return self._json({'error': 'not found'}, 404)

    def _capsule_upload(self, d, job_id):
        """'캡슐에 올리기' (capsule_upload_job)."""
        try:
            got = json.loads(self._body(4096) or b'{}')
        except ValueError:
            return self._json({'error': '잘못된 요청'}, 400)
        try:
            scale = float(got.get('scale', 1.0))
        except (TypeError, ValueError):
            scale = 1.0
        try:
            return self._json(capsule_upload_job(d, job_id, str(got.get('name') or '').strip().lower(), scale,
                                                 got.get('mate')))
        except UploadError as err:
            return self._json({'error': str(err)}, err.status)

    def _capsule_mate(self, d):
        """An uploaded version on a mate: {folder, version, mateId} (swap the model of that mate) or {folder,
        version, mateName, oneLiner} (a new mate). Registers the version first if that failed or the backend was not set then."""
        try:
            got = json.loads(self._body(8192) or b'{}')
        except ValueError:
            return self._json({'error': '잘못된 요청'}, 400)
        hist = capsule_history(d)
        u = next((x for x in hist if x.get('version') == got.get('version') and x.get('name') == got.get('folder')), None)
        if not u:
            return self._json({'error': '그 버전을 올린 기록이 없습니다'}, 404)
        C = capsule()
        job_id = d.name
        try:
            if not u.get('modelId'):
                u['modelId'] = C.register(str(Path(ROOT) / 'bundles' / job_id), u['prefix'])['modelId']
                u.pop('registerError', None)
            capsule_attach(C, d, u, got)
        except Exception as err:  # noqa: BLE001 - shown on the dashboard
            (d / 'capsule.json').write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding='utf-8')
            return self._json({'error': str(err)}, 400)
        try:                                          # its pictures from the base illustration
            u['images'] = capsule_auto_images(C, d)
            u.pop('imagesError', None)
        except Exception as err:  # noqa: BLE001 - shown on the dashboard
            u['imagesError'] = f'{err}'
        try:                                          # the outfits with a capsule code (ADR 0041)
            u['outfitCodes'] = capsule_outfits(C, d, u.get('name'))
            u.pop('outfitsError', None)
        except Exception as err:  # noqa: BLE001 - shown on the dashboard
            u['outfitsError'] = f'{err}'
        (d / 'capsule.json').write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding='utf-8')
        return self._json(u)

    def _capsule_media(self, d, kind, clear):
        """The job's mate's picture (illustration · card) or voice sample: the file (the body) to the bucket's
        <folder>/media/, then its path to the backend (PATCH …/mates/{id}/images). All or nothing: if the backend
        refuses, the file is deleted again. clear = the backend forgets it (the file stays: older pages may use it).
        What is set now is kept in capsule_target.json 'media'."""
        import time as _time
        t = capsule_target(d)
        if not t.get('mateId'):
            return self._json({'error': '먼저 모델을 올려 메이트를 정해 주세요'}, 409)
        C = capsule()
        if not C.info()['backend']['ready']:
            return self._json({'error': '백엔드 주소와 관리용 토큰을 먼저 넣어 주세요'}, 400)
        media = dict(t.get('media') or {})
        if clear:
            try:
                C.set_images(int(t['mateId']), **{kind: ''})
            except Exception as err:  # noqa: BLE001 - shown on the dashboard
                return self._json({'error': str(err)}, 400)
            media.pop(kind, None)
        else:
            body = self._body(C.MEDIA_MAX)
            if not body:
                self.close_connection = True
                return self._json({'error': '파일은 10MB 이하로 보내 주세요'}, 413)
            hist = capsule_history(d)
            folder = (hist[0].get('name') if hist else '') or ''
            try:
                u = C.upload_media(body, folder, kind)
            except (ValueError, RuntimeError, OSError) as err:
                return self._json({'error': str(err)}, 400)
            try:
                C.set_images(int(t['mateId']), **{kind: u['path']})
            except Exception as err:  # noqa: BLE001 - not registered: the file is undone too
                C.remove([u['path']])
                return self._json({'error': f'백엔드 등록 실패 - 올린 파일도 지웠습니다: {err}'}, 400)
            u['at'] = _time.time()
            media[kind] = u
        t['media'] = media
        (d / 'capsule_target.json').write_text(json.dumps(t, ensure_ascii=False), encoding='utf-8')
        return self._json({'media': media})

    def _capsule_voice(self, d, action):
        """The job's mate's voice (Backend_lab ADR 0036 · 0046). preview: the sample line in that voice (OpenAI or
        ElevenLabs by the model), kept as
        work/<job>/capsule/voice-preview.mp3 with its values. set: that very preview - only if the values are still
        the same - goes to the bucket's <folder>/media/ and is registered with its voice in one call (all or
        nothing). clear: the backend forgets the voice and sample (its defaults speak). Kept in capsule_target 'voice'."""
        import time as _time
        t = capsule_target(d)
        if not t.get('mateId'):
            return self._json({'error': '먼저 모델을 올려 메이트를 정해 주세요'}, 409)
        C = capsule()
        try:
            got = json.loads(self._body(8192) or b'{}')
        except ValueError:
            return self._json({'error': '잘못된 요청'}, 400)
        prev_mp3, prev_json = d / 'capsule' / 'voice-preview.mp3', d / 'capsule' / 'voice-preview.json'
        if action == 'preview':
            try:
                p = C.voice_params(got.get('voice'), got.get('model'), got.get('instructions'), got.get('text'))
                mp3 = C.speak(p)
            except (ValueError, RuntimeError) as err:
                return self._json({'error': str(err)}, 400)
            (d / 'capsule').mkdir(exist_ok=True)
            prev_mp3.write_bytes(mp3)
            prev_json.write_text(json.dumps(p, ensure_ascii=False), encoding='utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'audio/mpeg')
            self.send_header('Content-Length', str(len(mp3)))
            self.end_headers()
            self.wfile.write(mp3)
            return
        if not C.info()['backend']['ready']:
            return self._json({'error': '백엔드 주소와 관리용 토큰을 먼저 넣어 주세요'}, 400)
        if action == 'clear':
            try:
                C.set_voice(int(t['mateId']))
            except Exception as err:  # noqa: BLE001 - shown on the dashboard
                return self._json({'error': str(err)}, 400)
            t.pop('voice', None)
        else:
            try:
                p = C.voice_params(got.get('voice'), got.get('model'), got.get('instructions'), got.get('text'))
                heard = json.loads(prev_json.read_text(encoding='utf-8'))
                mp3 = prev_mp3.read_bytes()
            except ValueError as err:
                return self._json({'error': str(err)}, 400)
            except OSError:
                return self._json({'error': '먼저 들어 보기로 샘플을 만들어 주세요'}, 409)
            if heard != p:
                return self._json({'error': '들어 본 뒤 값이 바뀌었습니다. 다시 들어 보고 정해 주세요'}, 409)
            hist = capsule_history(d)
            folder = (hist[0].get('name') if hist else '') or ''
            try:
                u = C.upload_media(mp3, folder, 'voice')
            except (ValueError, RuntimeError, OSError) as err:
                return self._json({'error': str(err)}, 400)
            try:
                C.set_voice(int(t['mateId']), p, u['path'])
            except Exception as err:  # noqa: BLE001 - not registered: the file is undone too
                C.remove([u['path']])
                return self._json({'error': f'백엔드 등록 실패 - 올린 파일도 지웠습니다: {err}'}, 400)
            t['voice'] = dict(p, path=u['path'], url=u['url'], at=_time.time(),
                              voiceName=' '.join(str(got.get('voiceName') or '').split())[:80])
        (d / 'capsule_target.json').write_text(json.dumps(t, ensure_ascii=False), encoding='utf-8')
        return self._json({'voice': t.get('voice')})

    def _outfit_code(self, d, oid):
        """An outfit's capsule code ({code}, '' = none; oid 'base' = the picture's own clothes). The model's label
        becomes the code at once (bundles/<job>/model.json, no rig) and the mate's outfits are registered again
        when it has a mate. The app's model shows the new label from the next upload."""
        sys.path.insert(0, os.path.join(ROOT, 'py'))
        import outfit_code as O
        try:
            code = str(json.loads(self._body(256) or b'{}').get('code') or '').strip()
        except (ValueError, AttributeError):
            return self._json({'error': '잘못된 요청'}, 400)
        if code and not O.CODE.fullmatch(code):
            return self._json({'error': 'code는 영문 소문자로 시작, 영문 소문자 · 숫자 · _ (예: school_uniform)'}, 400)
        items, base = outfit_list(d), dict(outfits_file(d).get('base') or {})
        if code and code in [o.get('code') for o in items if o['id'] != oid] + ([base.get('code')] if oid != 'base' else []):
            return self._json({'error': f'이미 다른 의상의 code입니다: {code}'}, 409)
        if oid == 'base':
            base['code'] = code
            if not code:
                base.pop('image', None)
        else:
            o = next((x for x in items if x['id'] == oid), None)
            if o is None:
                return self._json({'error': '의상이 없습니다'}, 404)
            o['code'] = code
            if not code:
                o.pop('image', None)
        save_outfits(d, items, base if base else {})
        O.relabel(str(Path(ROOT) / 'bundles' / d.name / 'model.json'), str(d))
        out = {'outfits': outfit_list(d), 'base': outfits_file(d).get('base') or {}, 'sent': None}
        C = capsule()
        if capsule_target(d).get('mateId') and C.info()['backend']['ready']:
            try:
                out['sent'] = capsule_outfits(C, d)
            except Exception as err:  # noqa: BLE001 - saved here, shown on the dashboard
                out['error'] = f'저장했지만 캡슐에 보내지 못했습니다: {err}'
        return self._json(out)

    def _outfit_post(self, d, oid, action):
        """Outfits of a job (py/outfit.py): add one (the body is the picture of the top, X-Name its name), delete
        one, or make one again. The pipeline goes on from 'outfits' (or the rig after a delete) when it is idle;
        a running pipeline picks a new outfit up at its 'outfits' step."""
        import secrets
        import shutil as _sh
        f = d / 'status.json'
        if not f.is_file():
            return self._json({'error': '작업이 없습니다'}, 404)
        items = outfit_list(d)
        if oid is None:
            body = self._body(40 * 1024 * 1024)
            if not body:
                self.close_connection = True
                return self._json({'error': '그림은 40MB 이하로 보내 주세요'}, 413)
            ext = {bytes([0x89]) + b'PNG': 'png', bytes([0xFF, 0xD8, 0xFF]): 'jpg', b'RIFF': 'webp'}
            kind = next((e for sig, e in ext.items() if body.startswith(sig)), None)
            if not kind:
                return self._json({'error': 'PNG / JPG / WEBP 그림만 올릴 수 있습니다'}, 400)
            if len(items) >= 12:
                return self._json({'error': '의상은 12벌까지 넣을 수 있습니다'}, 409)
            sys.path.insert(0, os.path.join(ROOT, 'py'))
            import outfit_code as OC
            code = unquote(self.headers.get('X-Code', '') or '').strip()   # the capsule code, put in beforehand
            if code and not OC.CODE.fullmatch(code):
                return self._json({'error': f'code는 영문 소문자로 시작, 영문 소문자 · 숫자 · _ (예: school_uniform): {code}'}, 400)
            if code and code in [o.get('code') for o in items] + [(outfits_file(d).get('base') or {}).get('code')]:
                return self._json({'error': f'이미 다른 의상의 code입니다: {code}'}, 409)
            oid = 'o' + secrets.token_hex(3)
            od = d / 'outfits' / oid
            od.mkdir(parents=True)
            (od / f'cloth.{kind}').write_bytes(body)
            name = ' '.join(unquote(self.headers.get('X-Name', '') or '').split())[:40] or f'의상 {len(items) + 1}'
            items.append(dict({'id': oid, 'name': name, 'file': f'outfits/{oid}/cloth.{kind}'}, **({'code': code} if code else {})))
            start = 'outfits'
        else:
            o = next((x for x in items if x['id'] == oid), None)
            if o is None:
                return self._json({'error': '의상이 없습니다'}, 404)
            od = d / 'outfits' / oid
            if action == 'delete':
                items.remove(o)
                _sh.rmtree(od, ignore_errors=True)
                start = 'rig'
            else:                                      # retry: the drawing and the split again
                for n in ('dressed.png', 'outfit.png', 'outfit.psd', 'state.json'):
                    try:
                        (od / n).unlink()
                    except OSError:
                        pass
                start = 'outfits'
        with OUTFITS_LOCK:
            save_outfits(d, items)
            if oid and action is None and self.headers.get('X-Auto-Upload') == '1':   # 다 만들면 캡슐에 올리기
                import time as _time
                got = outfits_file(d)
                a = got.get('auto') or {'ids': []}
                a.update(ids=a['ids'] + [oid], at=_time.time())
                got['auto'] = a
                got.pop('autoDone', None)
                (d / 'outfits.json').write_text(json.dumps(got, ensure_ascii=False), encoding='utf-8')
        if oid and action is None and self.headers.get('X-Defer') == '1':   # more coming: the last one starts it
            return self._json({'outfits': outfit_list(d), 'started': False, 'id': oid})
        st = json.loads(f.read_text(encoding='utf-8'))
        busy = st.get('state') in ('running', 'starting') and pid_alive(st.get('pid'))
        started = False
        if not busy and (st.get('steps') or {}).get('rig', {}).get('status') in ('done', 'error'):
            try:
                v2_start(d, start)
                started = True
            except RuntimeError as err:
                return self._json({'error': str(err)}, 409)
        return self._json({'outfits': outfit_list(d), 'started': started, 'id': oid})

    do_PUT = do_DELETE = do_PATCH = _not_allowed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--open-browser', action='store_true')
    parser.add_argument('--camera', action='store_true', help='open the editor with the camera on (?cam=1)')
    parser.add_argument('--no-seethrough', action='store_true', help='do not start / offer the see-through conversion server')
    parser.add_argument('--seethrough-port', type=int, default=seethrough.DEFAULT_PORT, help='port of the conversion server (tests)')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('port must be between 1 and 65535')
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError as error:
        parser.exit(1, f'Cannot start local server on port {args.port}: {error}\nUse --port to select another port.\n')
    url = f'http://127.0.0.1:{args.port}/'
    global SEETHROUGH_PORT
    SEETHROUGH_PORT = args.seethrough_port
    server.seethrough = None if args.no_seethrough else seethrough.Manager(args.port, port=args.seethrough_port)
    __import__('threading').Thread(target=outfits_auto_loop, daemon=True).start()   # 「다 만들면 캡슐에 올리기」
    print('Aliving2D: ' + url + 'studio/')
    if args.open_browser:
        webbrowser.open(url + ('?cam=1' if args.camera else ''))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server.seethrough:
            server.seethrough.stop()
        server.server_close()


if __name__ == '__main__':
    main()
