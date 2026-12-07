"""Dropcut studio: a one-at-a-time job queue around the engine, uploads and finished films, reachable through the relay or a local port.

Mac (dev):  keys run anthropic dropcutstudio dropcutpair -- .venv/bin/python server/server.py --port 8787 [--relay]
HP (24/7):  venv\\Scripts\\python.exe -X utf8 server\\server.py --relay     secrets come from studio.env, jobs go through the hp queue
"""
import argparse
import asyncio
import base64
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))
import host

ENGINE = ROOT / 'engine'
APP = ROOT / 'app'
JOBS = host.JOBS
STATE = JOBS.parent / 'server.json'
UPLOADS = JOBS / '_uploads'
COOKIE = 'dropcut'
ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
MEDIA_EXT = {'.jpg', '.jpeg', '.png', '.heic', '.webp', '.mp4', '.mov', '.m4v', '.webm', '.mkv'}
MAX_FILE = 3 * 1024 ** 3
KEEP_FULL, KEEP_DAYS = 12, 30
STATION = Path.home() / 'stacja'
HPQ = host.WINDOWS and (STATION / 'runner.ps1').exists()
RAM = int(os.environ.get('DROPCUT_RAM', '1300'))
HIDE = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
CHUNK, WINDOW, ACK = 256 << 10, 4 << 20, 256 << 10
PUSH_HOSTS = ('fcm.googleapis.com', '.push.apple.com', '.push.services.mozilla.com', '.notify.windows.com')
PUSH_SITE = 'https://dropcut.gzowo.fun'

ENSURE = r"""
$root = Join-Path $env:USERPROFILE 'stacja'
$pidFile = Join-Path $root 'runner.pid'
$alive = $false
if (Test-Path $pidFile) { $id = Get-Content $pidFile; if (Get-Process -Id $id -ErrorAction SilentlyContinue) { $alive = $true } }
if (-not $alive) {
  $cmd = 'powershell -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $root 'runner.ps1') + '"'
  Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd } | Out-Null
}
"""

queue = asyncio.Queue()
running = {'id': None, 'proc': None, 'hp': None}
codes = {}
lock = {'strikes': 0, 'until': 0.0}


def load(p):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def save(p, data):
    p = Path(p)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=1), encoding='utf-8')
    if p == STATE and not host.WINDOWS:
        tmp.chmod(0o600)
    tmp.replace(p)


def token():
    fixed = os.environ.get('DROPCUTPAIR_API_KEY')
    if fixed:
        return fixed
    st = load(STATE) or {}
    if not st.get('token'):
        st['token'] = secrets.token_urlsafe(24)
        STATE.parent.mkdir(parents=True, exist_ok=True)
        save(STATE, st)
    return st['token']


def vapid():
    try:
        import pywebpush
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError:
        return None
    st = load(STATE) or {}
    if not st.get('vapid'):
        key = ec.generate_private_key(ec.SECP256R1())
        point = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        pack = lambda b: base64.urlsafe_b64encode(b).rstrip(b'=').decode()
        st['vapid'] = {'private': pack(key.private_numbers().private_value.to_bytes(32, 'big')), 'public': pack(point)}
        STATE.parent.mkdir(parents=True, exist_ok=True)
        save(STATE, st)
    return st['vapid']


TOKEN = token()
PIN = os.environ.get('DROPCUT_PIN', '').strip()
VAPID = vapid()


def same(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


def subs():
    return (load(STATE) or {}).get('subs', [])


def keep_subs(items):
    st = load(STATE) or {}
    st['subs'] = items[-12:]
    save(STATE, st)


def push_send(payload):
    from pywebpush import WebPushException, webpush
    gone = []
    for s in subs():
        try:
            webpush(subscription_info=s, data=json.dumps(payload), vapid_private_key=VAPID['private'],
                    vapid_claims={'sub': PUSH_SITE}, ttl=86400, headers={'Urgency': 'high'}, timeout=15)
        except WebPushException as e:
            code = e.response.status_code if e.response is not None else 0
            print(f'push: {code} {str(e)[:160]}', flush=True)
            if code in (404, 410):
                gone.append(s['endpoint'])
        except Exception as e:
            print(f'push: {type(e).__name__} {str(e)[:160]}', flush=True)
    if gone:
        keep_subs([s for s in subs() if s['endpoint'] not in gone])


def slug(s, n=28):
    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')[:n].strip('-')


def job_dir(jid):
    if not ID.match(jid or '') or jid.startswith('_'):
        return None
    d = JOBS / jid
    return d if d.is_dir() else None


def set_status(d, **kw):
    st = load(d / 'status.json') or {}
    st.update(kw, updated=time.time())
    save(d / 'status.json', st)
    return st


def seconds(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(path)],
                       capture_output=True, text=True, creationflags=HIDE)
    try:
        return round(float(r.stdout.strip()), 1)
    except ValueError:
        return None


def adopt(d):
    films = sorted(p for p in d.glob('*.mp4') if re.search(r'-v\d+\.mp4$', p.name))
    if not films:
        return None
    log = (d / 'log.txt').read_text(encoding='utf-8', errors='replace') if (d / 'log.txt').exists() else ''
    cost = {}
    for tag, c in re.findall(r'done: .*?-(v\d+)\.mp4 .*?\$([\d.]+)', log):
        cost[tag] = cost.get(tag, 0) + float(c)
    vers = [{'tag': re.search(r'-(v\d+)\.mp4$', p.name).group(1), 'file': p.name, 'seconds': seconds(p), 'feedback': None, 'made': p.stat().st_mtime}
            for p in films]
    for v in vers:
        v['cost'] = round(cost.get(v['tag'], 0), 2) or None
    song = ((load(d / 'song.json') or {}).get('grid') or {}).get('song') or ''
    return set_status(d, state='done', stage='done', progress=1.0, versions=vers, song=song.split(' | ')[0],
                      title=(load(d / 'concept.json') or {}).get('title', ''), cost=round(sum(cost.values()), 2) or None)


def born(d):
    st = d.stat()
    return getattr(st, 'st_birthtime', st.st_ctime)


def describe(d):
    req = load(d / 'request.json') or {}
    st = load(d / 'status.json')
    if st is None:
        st = adopt(d) or {}
    log = d / 'log.txt'
    state = st.get('state')
    if not state:
        state = 'running' if log.exists() and time.time() - log.stat().st_mtime < 600 else 'failed'
    media = d / 'media'
    return {'id': d.name, 'prompt': req.get('prompt', ''), 'mode': req.get('mode', 'edit'), 'song_request': req.get('song') or '',
            'title': st.get('title') or (load(d / 'concept.json') or {}).get('title', ''), 'song': st.get('song', ''),
            'state': state, 'stage': st.get('stage', ''), 'progress': st.get('progress', 0), 'error': st.get('error', ''),
            'cost': st.get('cost'), 'versions': st.get('versions', []), 'created': st.get('created') or born(d),
            'updated': st.get('updated') or d.stat().st_mtime, 'recut': (d / 'cat').is_dir(),
            'media': sum(1 for p in media.iterdir() if p.suffix.lower() in MEDIA_EXT) if media.is_dir() else 0}


def all_jobs():
    JOBS.mkdir(parents=True, exist_ok=True)
    out = [describe(d) for d in JOBS.iterdir() if d.is_dir() and ID.match(d.name) and (d / 'request.json').exists()]
    return sorted(out, key=lambda j: -j['created'])


def prune():
    done = [j for j in all_jobs() if j['state'] == 'done']
    for n, j in enumerate(done):
        if n < KEEP_FULL and time.time() - j['updated'] < KEEP_DAYS * 86400:
            continue
        d = JOBS / j['id']
        for name in ('src', 'music', 'cat', 'img', 'media'):
            shutil.rmtree(d / name, ignore_errors=True)
        for p in list(d.glob('review_*.jpg')) + list(d.glob('sources.jpg')):
            p.unlink(missing_ok=True)
    for d in UPLOADS.iterdir() if UPLOADS.is_dir() else []:
        if time.time() - d.stat().st_mtime > 2 * 86400:
            shutil.rmtree(d, ignore_errors=True)


def powershell(script):
    enc = base64.b64encode(("$ProgressPreference = 'SilentlyContinue'\n" + script).encode('utf-16-le')).decode()
    return subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-EncodedCommand', enc], capture_output=True, text=True, creationflags=HIDE)


def hp_stop(name):
    (STATION / 'kolejka' / f'{name}.cmd').unlink(missing_ok=True)
    pid = STATION / 'teraz' / 'pid'
    if (STATION / 'teraz' / f'{name}.cmd').exists() and pid.exists():
        n = pid.read_text().strip()
        seen = subprocess.run(['tasklist', '/FI', f'PID eq {n}', '/FO', 'CSV', '/NH'], capture_output=True, text=True, creationflags=HIDE).stdout
        if n.isdigit() and 'cmd.exe' in seen.lower():
            subprocess.run(['taskkill', '/T', '/F', '/PID', n], capture_output=True, creationflags=HIDE)


def hp_find(jid):
    mine = re.compile(r'\d{8}-\d{6}-dropcut-' + re.escape(jid) + r'\.cmd')
    for folder in ('teraz', 'kolejka'):
        box = STATION / folder
        for p in (sorted(box.iterdir()) if box.is_dir() else []):
            if mine.fullmatch(p.name):
                return p.stem
    return None


async def run_hp(d, name):
    if name is None:
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-dropcut-{d.name}"
        python = Path(sys.executable).with_name('python.exe')
        lines = ['@echo off', f'rem ram={RAM}', 'set PYTHONUTF8=1', f'set DROPCUT_THREADS={host.THREADS}', f'cd /d "{ENGINE}"',
                 f'"{python}" dropcut.py run --job {d.name}']
        for folder in ('kolejka', 'logi'):
            (STATION / folder).mkdir(parents=True, exist_ok=True)
        (STATION / 'kolejka' / f'{name}.cmd').write_bytes(('\r\n'.join(lines) + '\r\n').encode('cp1250', 'replace'))
    running.update(id=d.name, hp=name)
    done = STATION / 'logi' / f'{name}.exit'
    n = 0
    while not done.exists():
        if n % 20 == 0 and (STATION / 'kolejka' / f'{name}.cmd').exists():
            await asyncio.to_thread(powershell, ENSURE)
        n += 1
        await asyncio.sleep(3)
        if not d.is_dir():
            await asyncio.to_thread(hp_stop, name)
            return 0, ''
    code = done.read_text(errors='replace').strip()
    err = STATION / 'logi' / f'{name}.log.err'
    tail = err.read_text(encoding='utf-8', errors='replace').strip().splitlines()[-1:] if err.exists() else []
    return (0 if code == '0' else 1), (code if not code.isdigit() else (tail[0] if tail else 'stopped'))


async def run_local(d):
    cmd = ([] if host.WINDOWS else ['nice', '-n', '10']) + [sys.executable, 'dropcut.py', 'run', '--job', d.name]
    with open(d / 'run.log', 'ab') as out:
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=ENGINE, stdout=out, stderr=subprocess.STDOUT)
        running.update(id=d.name, proc=proc)
        code = await proc.wait()
    tail = (d / 'run.log').read_text(encoding='utf-8', errors='replace').strip().splitlines()[-1:] if d.is_dir() else []
    return code, (tail[0] if tail else 'stopped')


async def run(task):
    d = job_dir(task['id'])
    if d is None:
        return
    taken = hp_find(d.name) if HPQ else None
    if taken is None:
        set_status(d, state='queued' if HPQ else 'running', stage='queued' if HPQ else 'start', progress=0.0, error='', task=task)
    try:
        code, tail = await (run_hp(d, taken) if HPQ else run_local(d))
    finally:
        running.update(id=None, proc=None, hp=None)
    if not d.is_dir():
        return
    st = load(d / 'status.json') or {}
    if st.get('state') not in ('done', 'failed'):
        st = set_status(d, state='failed', error=tail[:400] if code else 'Studio przerwało pracę.')
    if st.get('state') == 'done':
        set_status(d, task=None)
        prune()
    if VAPID and subs():
        info = describe(d)
        note = {'title': 'Film gotowy' if info['state'] == 'done' else 'Film się nie udał',
                'body': info['title'] or info['prompt'][:120] or 'Film z Twoich materiałów', 'job': d.name}
        await asyncio.to_thread(push_send, note)


async def worker():
    while True:
        task = await queue.get()
        try:
            await run(task)
        except Exception as e:
            d = job_dir(task['id'])
            if d:
                set_status(d, state='failed', error=f'{type(e).__name__}: {e}'[:400])


def enqueue(d, task):
    set_status(d, state='queued', stage='queued', progress=0.0, error='', task=task)
    queue.put_nowait(task)


async def startup():
    UPLOADS.mkdir(parents=True, exist_ok=True)
    pending = []
    for d in JOBS.iterdir():
        st = load(d / 'status.json') if d.is_dir() else None
        if st and st.get('state') in ('queued', 'running') and st.get('task'):
            pending.append((st.get('updated', 0), st['task']))
    for _, task in sorted(pending, key=lambda x: x[0]):
        queue.put_nowait(task)
    prune()
    asyncio.create_task(worker())


def authed(request):
    return same(request.cookies.get(COOKIE, ''), TOKEN)


def guard(fn):
    async def inner(request):
        if not authed(request):
            return JSONResponse({'error': 'pair'}, status_code=401)
        return await fn(request)
    return inner


def welcome(request):
    res = JSONResponse({'ok': True})
    res.set_cookie(COOKIE, TOKEN, max_age=400 * 86400, httponly=True, samesite='lax',
                   secure=request.headers.get('x-forwarded-proto', request.url.scheme) == 'https')
    return res


async def pair(request):
    if authed(request):
        return welcome(request)
    try:
        k = str((await request.json()).get('k', '')).strip()
    except (ValueError, AttributeError):
        k = ''
    if same(k, TOKEN):
        return welcome(request)
    now = time.time()
    if now < lock['until']:
        return JSONResponse({'error': 'wait', 'minutes': max(1, round((lock['until'] - now) / 60))}, status_code=429)
    for c in [c for c, until in codes.items() if until < now]:
        codes.pop(c)
    ok = (len(PIN) >= 4 and same(k, PIN)) or (len(k) == 6 and codes.pop(k, None) is not None)
    if not ok:
        lock['strikes'] += 1
        if lock['strikes'] >= 5:
            lock['until'] = now + min(86400, 900 * 2 ** (lock['strikes'] - 5))
            codes.clear()
        await asyncio.sleep(0.8)
        return JSONResponse({'error': 'pair'}, status_code=401)
    lock['strikes'] = 0
    return welcome(request)


async def code(request):
    codes.clear()
    c = f'{secrets.randbelow(10 ** 6):06d}'
    codes[c] = time.time() + 600
    return JSONResponse({'code': c, 'minutes': 10})


async def state(request):
    return JSONResponse({'jobs': all_jobs(), 'busy': running['id'], 'waiting': queue.qsize(), 'push': VAPID['public'] if VAPID else None},
                        headers={'Cache-Control': 'no-store'})


async def push_on(request):
    try:
        sub = (await request.json()).get('sub') or {}
        endpoint, keys = str(sub.get('endpoint', '')), sub.get('keys') or {}
        where = urlsplit(endpoint).hostname or ''
        p256dh, auth = str(keys.get('p256dh', '')), str(keys.get('auth', ''))
    except (ValueError, AttributeError):
        return JSONResponse({'error': 'bad'}, status_code=400)
    known = any(where == h or (h.startswith('.') and where.endswith(h)) for h in PUSH_HOSTS)
    if not (VAPID and known and endpoint.startswith('https://') and len(endpoint) < 1000 and 20 < len(p256dh) < 200 and 10 < len(auth) < 100):
        return JSONResponse({'error': 'bad'}, status_code=400)
    keep_subs([s for s in subs() if s['endpoint'] != endpoint] + [{'endpoint': endpoint, 'keys': {'p256dh': p256dh, 'auth': auth}}])
    return JSONResponse({'ok': True})


async def push_off(request):
    try:
        endpoint = str((await request.json()).get('endpoint', ''))
    except (ValueError, AttributeError):
        endpoint = ''
    keep_subs([s for s in subs() if s['endpoint'] != endpoint])
    return JSONResponse({'ok': True})


async def create(request):
    body = await request.json()
    prompt = str(body.get('prompt', '')).strip()[:2000]
    mode = body.get('mode') if body.get('mode') in ('edit', 'film') else 'edit'
    song = str(body.get('song', '')).strip()[:200]
    up = str(body.get('upload', ''))
    src = UPLOADS / up if re.fullmatch(r'[a-f0-9]{8,32}', up) else None
    has_media = bool(src and src.is_dir() and any(src.iterdir()))
    if not prompt and not has_media:
        return JSONResponse({'error': 'empty'}, status_code=400)
    jid = f"{slug(prompt) or 'film'}-{secrets.token_hex(2)}"
    d = JOBS / jid
    d.mkdir(parents=True)
    media = None
    if has_media:
        shutil.move(str(src), str(d / 'media'))
        media = str(d / 'media')
    save(d / 'request.json', {'prompt': prompt, 'mode': mode, 'media': media, 'song': song or None})
    set_status(d, created=time.time())
    enqueue(d, {'kind': 'make', 'id': jid})
    return JSONResponse(describe(d))


async def recut(request):
    d = job_dir(request.path_params['id'])
    body = await request.json()
    feedback = str(body.get('feedback', '')).strip()[:2000]
    if d is None or not feedback or not (d / 'cat').is_dir():
        return JSONResponse({'error': 'bad'}, status_code=400)
    st = load(d / 'status.json') or {}
    if st.get('state') in ('queued', 'running'):
        return JSONResponse({'error': 'busy'}, status_code=409)
    enqueue(d, {'kind': 'recut', 'id': d.name, 'feedback': feedback})
    return JSONResponse(describe(d))


async def retry(request):
    d = job_dir(request.path_params['id'])
    if d is None:
        return JSONResponse({'error': 'bad'}, status_code=400)
    st = load(d / 'status.json') or {}
    if st.get('state') in ('queued', 'running'):
        return JSONResponse({'error': 'busy'}, status_code=409)
    enqueue(d, st.get('task') or {'kind': 'make', 'id': d.name})
    return JSONResponse(describe(d))


async def remove(request):
    d = job_dir(request.path_params['id'])
    if d is None:
        return JSONResponse({'error': 'bad'}, status_code=400)
    if running['id'] == d.name:
        if running['proc']:
            running['proc'].terminate()
        if running['hp']:
            await asyncio.to_thread(hp_stop, running['hp'])
    for _ in range(4):
        shutil.rmtree(d, ignore_errors=True)
        if not d.exists():
            break
        await asyncio.sleep(1.5)
    return JSONResponse({'ok': True})


async def upload(request):
    uid, name = request.path_params['uid'], Path(request.path_params['name']).name
    if not re.fullmatch(r'[a-f0-9]{8,32}', uid) or Path(name).suffix.lower() not in MEDIA_EXT:
        return JSONResponse({'error': 'bad'}, status_code=400)
    folder = UPLOADS / uid
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / re.sub(r'[^A-Za-z0-9._-]+', '_', name)[-80:]
    try:
        offset = max(0, int(request.query_params.get('o', '0')))
    except ValueError:
        offset = 0
    have = dest.stat().st_size if dest.exists() else 0
    if offset and offset != have:
        return JSONResponse({'error': 'offset', 'size': have}, status_code=409)
    size = offset
    with open(dest, 'ab' if offset else 'wb') as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_FILE:
                f.close()
                dest.unlink(missing_ok=True)
                return JSONResponse({'error': 'big'}, status_code=413)
            f.write(chunk)
    return JSONResponse({'ok': True, 'name': dest.name, 'size': size})


async def media(request):
    d = job_dir(request.path_params['id'])
    name = Path(request.path_params['name']).name
    if d is None or Path(name).suffix not in ('.mp4', '.jpg'):
        return Response(status_code=404)
    p = d / name
    if not p.exists() and p.suffix == '.jpg' and p.with_suffix('.mp4').exists():
        await asyncio.to_thread(subprocess.run, ['ffmpeg', '-v', 'error', '-y', '-ss', '5', '-i', str(p.with_suffix('.mp4')), '-frames:v', '1',
                                                 '-vf', 'scale=540:-2', str(p)], capture_output=True, creationflags=HIDE)
    if not p.exists():
        return Response(status_code=404)
    title = slug((describe(d).get('title') or d.name), 48) or d.name
    extra = {'Content-Disposition': f'attachment; filename="{title}{p.suffix}"'} if request.query_params.get('dl') else {}
    return FileResponse(p, headers={'Cache-Control': 'private, max-age=86400', **extra})


class Fresh(StaticFiles):
    async def get_response(self, path, scope):
        res = await super().get_response(path, scope)
        res.headers['Cache-Control'] = 'no-cache'
        return res


app = Starlette(routes=[
    Route('/api/pair', pair, methods=['POST']),
    Route('/api/code', guard(code), methods=['POST']),
    Route('/api/state', guard(state)),
    Route('/api/push', guard(push_on), methods=['POST']),
    Route('/api/push', guard(push_off), methods=['DELETE']),
    Route('/api/jobs', guard(create), methods=['POST']),
    Route('/api/jobs/{id}/recut', guard(recut), methods=['POST']),
    Route('/api/jobs/{id}/retry', guard(retry), methods=['POST']),
    Route('/api/jobs/{id}', guard(remove), methods=['DELETE']),
    Route('/api/uploads/{uid}/{name}', guard(upload), methods=['PUT']),
    Route('/media/{id}/{name}', guard(media)),
] + ([Mount('/', Fresh(directory=APP, html=True))] if APP.is_dir() else []))


class Call:
    def __init__(self):
        self.inbox = asyncio.Queue()
        self.credit = asyncio.Event()
        self.over = asyncio.Event()
        self.sent = self.acked = self.got = self.told = 0
        self.gone = False

    def drop(self):
        self.gone = True
        self.inbox.put_nowait(None)
        self.credit.set()
        self.over.set()


async def serve(ws, rid, head, call, calls):
    path, _, query = head['u'].partition('?')
    scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1', 'method': head['m'], 'scheme': 'https',
             'path': unquote(path), 'raw_path': path.encode(), 'query_string': query.encode(), 'root_path': '', 'state': {},
             'headers': [(k.lower().encode('latin-1'), v.encode('latin-1')) for k, v in head['h']], 'client': ('relay', 0), 'server': ('dropcut', 443)}
    box = {'ended': False, 'started': False}
    buf = bytearray()

    async def receive():
        if box['ended'] or call.gone:
            await call.over.wait()
            return {'type': 'http.disconnect'}
        chunk = await call.inbox.get()
        if chunk is None:
            box['ended'] = True
            return {'type': 'http.disconnect'} if call.gone else {'type': 'http.request', 'body': b'', 'more_body': False}
        call.got += len(chunk)
        if call.got - call.told >= ACK:
            call.told = call.got
            await ws.send(b'a' + rid + str(call.got).encode())
        return {'type': 'http.request', 'body': chunk, 'more_body': True}

    async def send(msg):
        if call.gone:
            raise OSError('client gone')
        if msg['type'] == 'http.response.start':
            box['started'] = True
            hs = [[k.decode('latin-1'), v.decode('latin-1')] for k, v in msg.get('headers', [])]
            await ws.send(b'H' + rid + json.dumps({'s': msg['status'], 'h': hs}).encode())
        elif msg['type'] == 'http.response.body':
            buf.extend(msg.get('body', b''))
            more = msg.get('more_body', False)
            while len(buf) >= CHUNK or (buf and not more):
                part = bytes(buf[:CHUNK])
                del buf[:CHUNK]
                while call.sent - call.acked > WINDOW and not call.gone:
                    call.credit.clear()
                    try:
                        await asyncio.wait_for(call.credit.wait(), 120)
                    except asyncio.TimeoutError:
                        call.drop()
                if call.gone:
                    raise OSError('client gone')
                await ws.send(b'D' + rid + part)
                call.sent += len(part)
            if not more:
                await ws.send(b'F' + rid)

    try:
        await app(scope, receive, send)
    except Exception:
        if not box['started'] and not call.gone:
            try:
                await ws.send(b'H' + rid + json.dumps({'s': 500, 'h': [['content-type', 'application/json']]}).encode())
                await ws.send(b'D' + rid + b'{"error":"studio"}')
                await ws.send(b'F' + rid)
            except Exception:
                pass
    finally:
        calls.pop(rid, None)
        call.over.set()


async def session(ws):
    calls = {}
    seen = {'t': time.time()}

    async def pulse():
        while True:
            await asyncio.sleep(25)
            if time.time() - seen['t'] > 80:
                await ws.close()
                return
            await ws.send('p')

    beat = asyncio.create_task(pulse())
    try:
        async for msg in ws:
            seen['t'] = time.time()
            if isinstance(msg, str) or len(msg) < 5:
                continue
            kind, rid, data = msg[:1], msg[1:5], msg[5:]
            call = calls.get(rid)
            if kind == b'Q':
                call = calls[rid] = Call()
                asyncio.create_task(serve(ws, rid, json.loads(data), call, calls))
            elif call is None:
                continue
            elif kind == b'B':
                call.inbox.put_nowait(data)
            elif kind == b'E':
                call.inbox.put_nowait(None)
            elif kind == b'X':
                call.drop()
            elif kind == b'A':
                call.acked = int(data)
                if call.sent - call.acked <= WINDOW:
                    call.credit.set()
    finally:
        beat.cancel()
        for call in list(calls.values()):
            call.drop()


async def relay(url, secret):
    import websockets
    delay = 2
    while True:
        try:
            async with websockets.connect(url, subprotocols=['dropcut', secret], max_size=4 << 20, ping_interval=None, open_timeout=30) as ws:
                delay = 2
                print('relay: connected', flush=True)
                await session(ws)
        except Exception as e:
            print(f'relay: {type(e).__name__} {str(e)[:120]}', flush=True)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


async def main(a):
    await startup()
    tasks = []
    if a.relay:
        url = (ROOT / 'relay' / 'relay.url').read_text().strip()
        secret = os.environ.get('DROPCUTSTUDIO_API_KEY')
        if not secret:
            sys.exit('no DROPCUTSTUDIO_API_KEY: run through `keys run dropcutstudio -- ...` or put it in studio.env')
        tasks.append(relay(url + '/studio', secret))
    if a.port:
        import uvicorn
        tasks.append(uvicorn.Server(uvicorn.Config(app, host=a.host, port=a.port, log_level='warning')).serve())
    if not tasks:
        sys.exit('nothing to do: pass --relay and/or --port')
    await asyncio.gather(*tasks)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=0)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--relay', action='store_true')
    ap.add_argument('--log')
    a = ap.parse_args()
    if a.log:
        log = ROOT / a.log
        if log.exists() and log.stat().st_size > 1 << 20:
            log.replace(log.with_suffix('.old'))
        sys.stdout = sys.stderr = open(log, 'a', buffering=1, encoding='utf-8')
    asyncio.run(main(a))
