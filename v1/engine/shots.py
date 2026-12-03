"""Dropcut shot catalogue: scans sources, finds cuts, splits them into short moments and draws labelled thumbnail sheets."""
import json
import math
import subprocess
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import faces
import host

SCAN_FPS = 8
SW, SH = 240, 136
CELL_W, CELL_H, LABEL = 240, 136, 22
COLS, ROWS = 6, 9


def label_font(size=16):
    f = ImageFont.truetype(str(Path(__file__).resolve().parent / 'fonts' / 'Inter.ttf'), size)
    try:
        f.set_variation_by_axes([min(max(size, a['minimum']), a['maximum']) if b'ptical' in a['name'] else 600 for a in f.get_variation_axes()])
    except Exception:
        pass
    return f


def face(jpg):
    f = faces.largest(cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR))
    return (round(f['h'], 2), round(f['x'], 2)) if f else (0.0, 0.5)


def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                        'stream=width,height,r_frame_rate:format=duration', '-of', 'json', str(path)], capture_output=True, text=True)
    j = json.loads(r.stdout or '{}')
    st = (j.get('streams') or [{}])[0]
    num, den = (st.get('r_frame_rate') or '30/1').split('/')
    return {'w': st.get('width', 0), 'h': st.get('height', 0), 'fps': float(num) / float(den or 1),
            'duration': float(j.get('format', {}).get('duration', 0) or 0)}


def scan(path):
    cmd = ['ffmpeg', '-v', 'error', '-threads', str(host.THREADS), '-i', str(path), '-an', '-vf',
           f'fps={SCAN_FPS},scale={SW}:{SH}:force_original_aspect_ratio=decrease,pad={SW}:{SH}:(ow-iw)/2:(oh-ih)/2',
           '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    n = SW * SH * 3
    rows, thumbs, prev, prev_hist, i = [], {}, None, None, 0
    total = np.zeros((SH, SW), np.float64)
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n:
            break
        fr = np.frombuffer(buf, np.uint8).reshape(SH, SW, 3)
        g = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        hist = cv2.calcHist([cv2.cvtColor(fr, cv2.COLOR_BGR2HSV)], [0, 2], None, [12, 16], [0, 180, 0, 256]).flatten()
        hist /= hist.sum() + 1e-9
        dh = float(0.5 * np.abs(hist - prev_hist).sum()) if prev is not None else 0.0
        dp = float(np.abs(g.astype(np.int16) - prev.astype(np.int16)).mean()) if prev is not None else 0.0
        rows.append((dh, dp, float(g.mean()), float(g.std())))
        total += g
        if i % 2 == 0:
            thumbs[i] = cv2.imencode('.jpg', fr, [cv2.IMWRITE_JPEG_QUALITY, 82])[1].tobytes()
        prev, prev_hist = g, hist
        i += 1
    p.wait()
    mean = total / max(1, i)
    rm, cm = mean.mean(axis=1), mean.mean(axis=0)
    t = next((k for k in range(SH // 3) if rm[k] > 9), 0)
    b = next((k for k in range(SH // 3) if rm[SH - 1 - k] > 9), 0)
    l = next((k for k in range(SW // 3) if cm[k] > 9), 0)
    r = next((k for k in range(SW // 3) if cm[SW - 1 - k] > 9), 0)
    bars = [round((l + 1) / SW, 3) if l else 0.0, round((t + 1) / SH, 3) if t else 0.0,
            round(1 - (r + 1) / SW, 3) if r else 1.0, round(1 - (b + 1) / SH, 3) if b else 1.0]
    return np.array(rows, np.float32).reshape(-1, 4), thumbs, bars


def moments_for_video(path, sid, title, max_len=3.4):
    info = probe(path)
    rows, thumbs, bars = scan(path)
    info['bars'] = bars
    if len(rows) < SCAN_FPS:
        return info, []
    dh, dp = rows[:, 0], rows[:, 1]
    cuts = [0] + [i for i in range(1, len(rows)) if dh[i] > 0.42 or (dh[i] > 0.26 and dp[i] > 28)] + [len(rows)]
    out = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        s, e = a / SCAN_FPS + 0.2, b / SCAN_FPS - 0.25
        if e - s < 0.9:
            continue
        n = max(1, math.ceil((e - s) / max_len))
        step = (e - s) / n
        for k in range(n):
            ms = s + k * step
            i0, i1 = int(ms * SCAN_FPS), max(int(ms * SCAN_FPS) + 1, int((ms + step) * SCAN_FPS))
            seg = rows[i0:i1]
            luma, std, motion = float(seg[:, 2].mean()), float(seg[:, 3].mean()), float(seg[1:, 1].mean()) if len(seg) > 1 else 0.0
            if luma < 14 or std < 7:
                continue
            mid = int((ms + step / 2) * SCAN_FPS) // 2 * 2
            if mid not in thumbs:
                continue
            peak = int(np.argmax(seg[:, 1])) / SCAN_FPS if len(seg) > 2 else 0.0
            fh, fx = face(thumbs[mid])
            out.append({'id': f'{sid}{len(out) + 1}', 'src': str(path), 'kind': 'video', 'title': title, 'start': round(ms, 2), 'face': fh, 'face_x': fx,
                        'dur': round(step, 2), 'shot_end': round(e, 2), 'motion': round(min(1.0, motion / 22), 2), 'peak': round(peak, 2),
                        'luma': round(luma), 'vertical': info['h'] > info['w'], '_thumb': thumbs[mid]})
    return info, out


def moment_for_image(path, sid, title):
    im = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if im is None:
        return None
    if im.ndim == 2:
        im = cv2.cvtColor(im, cv2.COLOR_GRAY2BGR)
    if im.shape[2] == 4:
        a = im[..., 3:4].astype(np.float32) / 255
        im = (im[..., :3] * a + 24 * (1 - a)).astype(np.uint8)
    h, w = im.shape[:2]
    k = min(SW / w, SH / h)
    small = cv2.resize(im, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((SH, SW, 3), np.uint8)
    y, x = (SH - small.shape[0]) // 2, (SW - small.shape[1]) // 2
    canvas[y:y + small.shape[0], x:x + small.shape[1]] = small
    return {'id': f'{sid}1', 'src': str(path), 'kind': 'image', 'title': title, 'start': 0.0, 'dur': 0.0, 'shot_end': 0.0,
            'motion': 0.0, 'peak': 0.0, 'luma': round(float(canvas.mean())), 'vertical': h > w,
            '_thumb': cv2.imencode('.jpg', canvas, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()}


def thin(moms, limit):
    if len(moms) <= limit:
        return moms
    by_src = {}
    for m in moms:
        by_src.setdefault(m['src'], []).append(m)
    share = max(6, limit // len(by_src))
    out = []
    for lst in by_src.values():
        if len(lst) > share:
            idx = np.linspace(0, len(lst) - 1, share).round().astype(int)
            lst = [lst[i] for i in sorted(set(idx.tolist()))]
        out += lst
    return out[:limit]


def sid_for(i):
    letters = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
    return letters[i] if i < len(letters) else letters[i // len(letters) - 1] + letters[i % len(letters)]


def catalogue(items, out_dir, limit=COLS * ROWS * 6, log=print):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    moms, srcs = [], []
    for i, it in enumerate(items):
        sid = sid_for(i)
        if it.get('kind') == 'image':
            m = moment_for_image(it['path'], sid, it.get('title', ''))
            got = [m] if m else []
            info = {}
        else:
            info, got = moments_for_video(it['path'], sid, it.get('title', ''))
        log(f"  {sid}: {len(got)} moments  {it.get('title', '')[:60]}")
        srcs.append({'sid': sid, 'path': it['path'], 'kind': it.get('kind', 'video'), 'title': it.get('title', ''), **info})
        moms += got
    moms = thin(moms, limit)
    f = label_font()
    sheets = []
    per = COLS * ROWS
    for s in range(0, len(moms), per):
        part = moms[s:s + per]
        rows = (len(part) + COLS - 1) // COLS
        img = Image.new('RGB', (COLS * CELL_W, rows * (CELL_H + LABEL)), (16, 16, 16))
        d = ImageDraw.Draw(img)
        for k, m in enumerate(part):
            x, y = (k % COLS) * CELL_W, (k // COLS) * (CELL_H + LABEL)
            th = cv2.imdecode(np.frombuffer(m['_thumb'], np.uint8), cv2.IMREAD_COLOR)
            img.paste(Image.fromarray(cv2.cvtColor(th, cv2.COLOR_BGR2RGB)), (x, y + LABEL))
            tag = f"{m['id']}  {m['dur']:.1f}s" if m['kind'] == 'video' else f"{m['id']}  image"
            d.text((x + 5, y + 2), tag, fill=(255, 255, 255), font=f)
            d.rectangle([x, y, x + CELL_W - 1, y + CELL_H + LABEL - 1], outline=(60, 60, 60))
        p = out_dir / f'sheet{len(sheets) + 1}.jpg'
        img.save(p, quality=84)
        sheets.append(str(p))
    clean = [{k: v for k, v in m.items() if k != '_thumb'} for m in moms]
    (out_dir / 'catalogue.json').write_text(json.dumps({'sources': srcs, 'moments': clean, 'sheets': sheets}, indent=1))
    return {'sources': srcs, 'moments': clean, 'sheets': sheets}
