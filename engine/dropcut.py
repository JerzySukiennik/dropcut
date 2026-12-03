"""Dropcut: one line of direction or a folder of media in, a finished vertical edit or film out.

Usage: dropcut.py make "<direction>" [--mode edit|film] [--media DIR] [--song "Artist - Title"] [--job NAME]
       dropcut.py recut --job NAME --feedback "<what to change>"
       dropcut.py run --job NAME        (what the studio server queues: reads request.json and the pending task)
Run through `keys run anthropic -- .venv/bin/python engine/dropcut.py ...` or keep the Claude key in studio.env.
"""
import argparse
import json
import os
import platform
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import host
import cv2
import numpy as np
from PIL import Image, ImageDraw

import audio
import director
import framing
import llm
import music
import render
import shots
import sources

ROOT = host.ROOT
JOBS = host.JOBS
WATERMARK = os.environ.get('DROPCUT_WATERMARK', str(Path(__file__).resolve().parent / 'brand' / 'watermark.png'))


class Job:
    def __init__(self, name):
        self.dir = JOBS / name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.t0 = time.time()

    def log(self, msg):
        line = f'[{time.time() - self.t0:6.0f}s] {msg}'
        print(line, flush=True)
        with open(self.dir / 'log.txt', 'a') as f:
            f.write(line + '\n')

    def step(self, name, fn, redo=False):
        p = self.dir / f'{name}.json'
        if p.exists() and not redo:
            return json.loads(p.read_text())
        out = fn()
        p.write_text(json.dumps(out, indent=1))
        return out

    def save(self, name, data):
        (self.dir / f'{name}.json').write_text(json.dumps(data, indent=1))

    def load(self, name):
        p = self.dir / f'{name}.json'
        return json.loads(p.read_text()) if p.exists() else None

    def status(self, **kw):
        st = self.load('status') or {}
        st.update(kw, updated=time.time())
        tmp = self.dir / 'status.tmp'
        tmp.write_text(json.dumps(st, indent=1))
        tmp.replace(self.dir / 'status.json')
        return st

    def stage(self, key, progress, note=''):
        self.status(state='running', stage=key, progress=round(progress, 3), note=note)


def heic_to_jpg(items, folder):
    folder.mkdir(parents=True, exist_ok=True)
    for it in items:
        p = Path(it['path'])
        if p.suffix.lower() == '.heic':
            dest = folder / (p.stem + '.jpg')
            if not dest.exists():
                try:
                    import pillow_heif
                    pillow_heif.register_heif_opener()
                    Image.open(p).convert('RGB').save(dest, quality=93)
                except Exception:
                    if platform.system() == 'Darwin':
                        subprocess.run(['sips', '-s', 'format', 'jpeg', str(p), '--out', str(dest)], capture_output=True)
            if dest.exists():
                it['path'] = str(dest)
    return [it for it in items if Path(it['path']).suffix.lower() != '.heic']


def poster(video, t):
    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000)
    ok, fr = cap.read()
    cap.release()
    if ok:
        cv2.imwrite(str(Path(video).with_suffix('.jpg')), cv2.resize(fr, (540, 960), interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, 84])


def gather(job, con):
    found = []
    job.stage('search', 0.12)
    for q in con['video_queries'][:8]:
        res = [v for v in sources.yt_search(q['q'], 8) if v['id'] and 15 <= v['duration'] <= 1300]
        job.log(f"search \"{q['q']}\": {len(res)} results")
        found.append({'q': q['q'], 'part': q['part'], 'results': res})
    job.save('found', found)
    known = {v['id']: v for q in found for v in q['results']}
    picks = [p for p in director.pick_videos(con, found) if p['id'] in known]
    job.save('picks', picks)
    items = []
    job.stage('download', 0.16)

    def fetch(p):
        path = sources.yt_video(p['id'], job.dir / 'src')
        return p, path

    with ThreadPoolExecutor(3) as ex:
        for k, (p, path) in enumerate(ex.map(fetch, picks[:7])):
            job.stage('download', 0.16 + 0.22 * (k + 1) / max(1, len(picks[:7])))
            v = known[p['id']]
            job.log(f"video {'ok ' if path else 'FAILED'} {p['id']} {v['title'][:70]}")
            if path:
                items.append({'path': str(path), 'kind': 'video', 'title': f"{v['title']} [{p['part']}]"})
    for q in con.get('image_queries', [])[:4]:
        for im in sources.commons_images(q['q'], job.dir / 'img', 2):
            job.log(f"image {im['title'][:70]}")
            items.append({'path': im['path'], 'kind': 'image', 'title': f"{im['title']} ({q['q']}) [{q['part']}]"})
    return items


def choose_song(job, con, mode):
    intro = min(14.0, max(0.0, float(con.get('intro_seconds', 6)))) if mode == 'edit' else 0.0
    body = float(con.get('body_seconds', 14))
    body = min(26.0, max(6.0, body)) if mode == 'edit' else min(90.0, max(10.0, body))
    if not con.get('music', True):
        return None, music.silent_grid(body)
    best, fixed = None, bool(con.get('song_fixed'))
    for i, s in enumerate(con['songs'][:5]):
        wav, info = sources.yt_audio(s['query'], job.dir / 'music', f'song{i + 1}')
        if not wav:
            job.log(f"song FAILED \"{s['query']}\"")
            continue
        an = audio.analyse(wav)
        grid = music.edit_fragment(an, intro, body) if mode == 'edit' else music.film_fragment(an, body)
        job.log(f"song \"{s['query']}\" -> {info[:70]} | {an['bpm']:.0f} bpm | " + (f"drop gain {grid['gain']} at {grid['drop_time']}s" if grid else 'no usable fragment'))
        if not grid:
            continue
        grid['song'] = info
        if mode != 'edit' or fixed or grid['gain'] >= 0.25:
            return str(wav), grid
        if best is None or grid['gain'] > best[1]['gain']:
            best = (str(wav), grid)
    if best:
        return best
    return None, music.silent_grid(intro + body)


def review_sheet(tl, path):
    r = render.Renderer(tl, scale=0.25)
    cells = []
    for s in tl['segments']:
        d = s['t1'] - s['t0']
        fr = r.frame(s['t0'] + min(d * 0.55, max(0.3, d - 0.05)))
        cells.append(Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)))
    f = shots.label_font(15)
    out, cols, per = [], 6, 18
    for s0 in range(0, len(cells), per):
        part = cells[s0:s0 + per]
        w, h = part[0].size
        rows = (len(part) + cols - 1) // cols
        img = Image.new('RGB', (cols * w, rows * (h + 22)), (16, 16, 16))
        d = ImageDraw.Draw(img)
        for k, c in enumerate(part):
            x, y = (k % cols) * w, (k // cols) * (h + 22)
            img.paste(c, (x, y + 22))
            d.text((x + 4, y + 3), f"{s0 + k}  {tl['segments'][s0 + k]['clip']}", fill=(255, 255, 255), font=f)
        p = Path(str(path).replace('.jpg', f'_{len(out) + 1}.jpg'))
        img.save(p, quality=86)
        out.append(str(p))
    return out


def source_crops(job, cat):
    vids = [s for s in cat['sources'] if s['kind'] == 'video']
    if not vids:
        return {}
    f = shots.label_font(22)
    img = Image.new('RGB', (3 * 480, len(vids) * 296), (16, 16, 16))
    d = ImageDraw.Draw(img)
    for r, s in enumerate(vids):
        cap = cv2.VideoCapture(s['path'])
        for c, frac in enumerate((0.22, 0.5, 0.78)):
            cap.set(cv2.CAP_PROP_POS_MSEC, s.get('duration', 10) * frac * 1000)
            ok, fr = cap.read()
            if ok:
                k = min(480 / fr.shape[1], 270 / fr.shape[0])
                fr = cv2.resize(fr, (int(fr.shape[1] * k), int(fr.shape[0] * k)), interpolation=cv2.INTER_AREA)
                img.paste(Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)), (c * 480 + (480 - fr.shape[1]) // 2, r * 296 + 26))
        cap.release()
        d.text((8, r * 296 + 1), f"{s['sid']}  {s['title'][:90]}", fill=(255, 255, 255), font=f)
    sheet = job.dir / 'sources.jpg'
    img.save(sheet, quality=88)
    out = {}
    marks = {m['sid']: m for m in director.inspect(cat, str(sheet))}
    for s in vids:
        m = marks.get(s['sid'], {})
        bars = s.get('bars') or [0, 0, 1, 1]
        c = [max(bars[0], min(0.3, m.get('trim_left', 0))), max(bars[1], min(0.3, m.get('trim_top', 0))),
             min(bars[2], 1 - min(0.3, m.get('trim_right', 0))), min(bars[3], 1 - min(0.3, m.get('trim_bottom', 0)))]
        if c != [0, 0, 1, 1]:
            out[s['path']] = [round(v, 3) for v in c]
            job.log(f"  crop {s['sid']}: {out[s['path']]}  {m.get('note', '')[:90]}")
    return out


def finish(job, args, mode, prompt, con, cat, wav, grid, edl, tag, feedback=None):
    job.stage('review', 0.72)
    crops = job.step('crops', lambda: source_crops(job, cat))

    def build():
        return framing.autofocus(director.resolve(edl, cat, grid, mode, audio=wav, watermark=WATERMARK, crops=crops), job.log)

    tl = build()
    if not args.no_review:
        for rnd in (1, 2, 3):
            rv = director.review(prompt, mode, tl, review_sheet(tl, job.dir / f'review_{tag}_r{rnd}.jpg'), cat)
            job.save(f'review_{tag}_r{rnd}', rv)
            job.log(f"review {rnd}: {rv['verdict'][:160]} ({len(rv['fixes'])} fixes)")
            job.stage('review', 0.72 + 0.04 * rnd)
            if not director.apply_fixes(edl, rv['fixes']):
                break
            tl = build()
    job.save(f'edl_{tag}', edl)
    job.save(f'timeline_{tag}', tl)
    out = job.dir / f"{sources.slug(con['title'], 40)}-{tag}.mp4"
    job.log(f"render {len(tl['segments'])} segments, {tl['duration']:.1f}s, layout {tl['layout']}, grade {tl['grade']}")
    job.stage('render', 0.85)
    render.render(tl, out, scale=args.scale, fps=args.fps, quiet=True, progress=lambda x: job.stage('render', 0.85 + 0.15 * x))
    drop = next((s['t0'] for s in tl['segments'] if s.get('drop')), None)
    poster(out, drop + 0.25 if drop is not None else min(2.0, tl['duration'] * 0.3))
    job.log(f'done: {out}   Claude: {llm.USAGE["calls"]} calls, ${llm.cost():.2f}')
    old = (job.load('status') or {}).get('versions', [])
    ver = {'tag': tag, 'file': out.name, 'seconds': round(tl['duration'], 1), 'cost': round(llm.cost(), 2), 'feedback': feedback,
           'shots': len(tl['segments']), 'made': time.time()}
    job.status(state='done', stage='done', progress=1.0, note='', versions=[v for v in old if v['tag'] != tag] + [ver],
               cost=round(sum(v['cost'] for v in old if v['tag'] != tag) + ver['cost'], 2))
    return out


def make(args):
    job = Job(args.job or sources.slug(args.prompt or Path(args.media).name, 32))
    mode, prompt = args.mode, args.prompt or ''
    job.save('request', {'prompt': prompt, 'mode': mode, 'media': args.media, 'song': args.song})
    job.log(f'{mode}: {prompt[:120]}')
    if args.media:
        job.stage('scan', 0.05)
        cat = job.step('catalogue', lambda: shots.catalogue(heic_to_jpg(sources.local_media(args.media), job.dir / 'img'), job.dir / 'cat', log=job.log))
        job.stage('concept', 0.3)
        con = job.step('concept', lambda: director.concept(prompt, mode, None, args.song, media=cat))
        job.status(title=con['title'])
        if con.get('video_queries') or con.get('image_queries'):
            extra = job.step('items', lambda: gather(job, con))
            cat = job.step('catalogue_all', lambda: shots.catalogue(
                [{'path': s['path'], 'kind': s['kind'], 'title': s['title']} for s in cat['sources']] + extra, job.dir / 'cat', log=job.log))
    else:
        job.stage('research', 0.02)
        notes = job.step('research', lambda: {'notes': director.research(prompt, mode) if not args.no_research else ''})['notes']
        job.stage('concept', 0.07)
        con = job.step('concept', lambda: director.concept(prompt, mode, notes, args.song))
        job.status(title=con['title'])
        job.log(f"concept: {con['title']} | {con['premise'][:140]}")
        items = job.step('items', lambda: gather(job, con))
        job.stage('scan', 0.40)
        cat = job.step('catalogue', lambda: shots.catalogue(items, job.dir / 'cat', log=job.log))
    job.log(f"catalogue: {len(cat['moments'])} moments from {len(cat['sources'])} sources, {len(cat['sheets'])} sheets")
    job.stage('song', 0.54)
    song = job.step('song', lambda: dict(zip(('wav', 'grid'), choose_song(job, con, mode))))
    wav, grid = song['wav'], song['grid']
    job.status(song=(grid.get('song') or '').split(' | ')[0])
    job.stage('cut', 0.60)
    job.log(f"grid: {len(grid['times']) - 1} units of {grid['unit']:.2f}s, drop at unit {grid['drop_unit']}, song: {grid.get('song', 'none')[:80]}")
    edl = job.step('edl_v1_raw', lambda: director.direct(prompt, mode, con, cat, grid, wav is not None))
    job.log(f"cut: {len(edl['segments'])} segments | {edl['notes'][:200]}")
    return finish(job, args, mode, prompt, con, cat, wav, grid, edl, 'v1')


def recut(args):
    job = Job(args.job)
    req, con, song = job.load('request'), job.load('concept'), job.load('song')
    cat = job.load('catalogue_all') or job.load('catalogue')
    n = 1
    while job.load(f'edl_v{n + 1}'):
        n += 1
    prev = job.load(f'edl_v{n}')
    job.log(f'recut v{n + 1}: {args.feedback[:160]}')
    job.stage('cut', 0.30)
    edl = director.direct(req['prompt'], req['mode'], con, cat, song['grid'], song['wav'] is not None, feedback=args.feedback, previous=prev)
    job.log(f"cut: {len(edl['segments'])} segments | {edl['notes'][:200]}")
    return finish(job, args, req['mode'], req['prompt'], con, cat, song['wav'], song['grid'], edl, f'v{n + 1}', args.feedback)


def run_job(a):
    job = Job(a.job)
    task, req = (job.load('status') or {}).get('task') or {'kind': 'make'}, job.load('request') or {}
    base = dict(job=a.job, scale=a.scale, fps=a.fps, no_review=a.no_review)
    if task.get('kind') == 'recut':
        return recut(argparse.Namespace(feedback=task.get('feedback', ''), **base))
    return make(argparse.Namespace(prompt=req.get('prompt', ''), mode=req.get('mode', 'edit'), media=req.get('media'), song=req.get('song'),
                                   no_research=False, **base))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('make')
    m.add_argument('prompt', nargs='?', default='')
    m.add_argument('--mode', choices=['edit', 'film'], default='edit')
    m.add_argument('--media')
    m.add_argument('--song')
    m.add_argument('--no-research', action='store_true')
    r = sub.add_parser('recut')
    r.add_argument('--feedback', required=True)
    q = sub.add_parser('run')
    for p in (m, r, q):
        p.add_argument('--job', required=p is not m)
        p.add_argument('--scale', type=float, default=1.0)
        p.add_argument('--fps', type=int, default=60)
        p.add_argument('--no-review', action='store_true')
    a = ap.parse_args()
    try:
        print({'make': make, 'recut': recut, 'run': run_job}[a.cmd](a))
    except Exception as e:
        if a.job:
            Job(a.job).status(state='failed', error=f'{type(e).__name__}: {e}'[:400])
        raise
