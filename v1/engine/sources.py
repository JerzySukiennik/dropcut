"""Dropcut sources: find and download footage, songs and images from the web, and ingest local media."""
import json
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

import host

UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) media-fetch/0.1'
VIDEO_EXT = {'.mp4', '.mov', '.m4v', '.mkv', '.webm', '.avi'}
IMAGE_EXT = {'.jpg', '.jpeg', '.png', '.webp', '.heic', '.bmp', '.tif', '.tiff'}


def slug(text, n=48):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')[:n] or 'x'


def run(cmd, timeout=900):
    return subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)


def yt_search(query, n=8):
    r = run(host.YT + ['--no-warnings', '--flat-playlist', '--dump-json', f'ytsearch{n}:{query}'], timeout=120)
    out = []
    for line in r.stdout.splitlines():
        try:
            j = json.loads(line)
        except json.JSONDecodeError:
            continue
        out.append({'id': j.get('id'), 'title': j.get('title') or '', 'duration': j.get('duration') or 0,
                    'channel': j.get('channel') or j.get('uploader') or '', 'views': j.get('view_count') or 0})
    return out


def yt_video(vid, folder, max_h=1080, section=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    done = [p for p in folder.glob(f'{vid}.*') if p.suffix in VIDEO_EXT]
    if done:
        return done[0]
    base = host.YT + ['-q', '--no-warnings', '--no-playlist', '-S', f'res:{max_h},vcodec:h264,fps',
            '-f', 'bv*+ba/b', '--merge-output-format', 'mp4', '-o', str(folder / '%(id)s.%(ext)s')]
    if section:
        base += ['--download-sections', f'*{section[0]}-{section[1]}', '--force-keyframes-at-cuts']
    url = f'https://www.youtube.com/watch?v={vid}'
    for extra in ([], ['--extractor-args', 'youtube:player_client=mweb']):
        try:
            run(base + extra + [url], timeout=1200)
        except subprocess.TimeoutExpired:
            continue
        done = [p for p in folder.glob(f'{vid}.*') if p.suffix in VIDEO_EXT]
        if done:
            return done[0]
    return None


def yt_audio(query_or_url, folder, name):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    wav = folder / f'{name}.wav'
    if wav.exists():
        return wav, (folder / f'{name}.txt').read_text().strip() if (folder / f'{name}.txt').exists() else name
    src = query_or_url if query_or_url.startswith('http') else f'ytsearch1:{query_or_url}'
    info = ''
    for extra in ([], ['--extractor-args', 'youtube:player_client=mweb']):
        r = run(host.YT + ['-q', '--no-warnings', '--no-simulate', '--no-playlist', '-x', '--audio-format', 'wav',
                 '--match-filter', 'duration < 600', '-o', str(folder / f'{name}.%(ext)s'),
                 '--print', '%(title)s | %(duration)ss | %(uploader)s | %(webpage_url)s'] + extra + [src], timeout=600)
        info = r.stdout.strip()
        if wav.exists():
            (folder / f'{name}.txt').write_text(info + '\n')
            return wav, info
    return None, info


def commons_images(query, folder, n=3, width=1600):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    q = urllib.parse.urlencode({'action': 'query', 'generator': 'search', 'gsrsearch': query, 'gsrnamespace': 6,
                                'gsrlimit': n * 3, 'prop': 'imageinfo', 'iiprop': 'url|size|mime', 'iiurlwidth': width,
                                'format': 'json'})
    req = urllib.request.Request(f'https://commons.wikimedia.org/w/api.php?{q}', headers={'User-Agent': UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            pages = json.load(r).get('query', {}).get('pages', {})
    except Exception:
        return []
    out = []
    for p in sorted(pages.values(), key=lambda p: p.get('index', 0)):
        info = (p.get('imageinfo') or [{}])[0]
        if not info.get('mime', '').startswith('image/') or info.get('width', 0) < 500:
            continue
        url = info.get('thumburl') or info.get('url')
        ext = '.png' if 'png' in url.lower().rsplit('.', 1)[-1] else '.jpg'
        dest = folder / f'{slug(query, 30)}-{len(out)}{ext}'
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=60) as r:
                dest.write_bytes(r.read())
        except Exception:
            continue
        out.append({'path': str(dest), 'title': p.get('title', ''), 'query': query})
        if len(out) >= n:
            break
    return out


def local_media(folder):
    items = []
    for p in sorted(Path(folder).rglob('*')):
        if p.name.startswith('.') or not p.is_file():
            continue
        if p.suffix.lower() in VIDEO_EXT:
            items.append({'path': str(p), 'kind': 'video', 'title': p.stem})
        elif p.suffix.lower() in IMAGE_EXT:
            items.append({'path': str(p), 'kind': 'image', 'title': p.stem})
    return items


if __name__ == '__main__':
    import sys
    for row in yt_search(' '.join(sys.argv[1:])):
        print(f"{row['id']}  {row['duration']:>5.0f}s  {row['views']:>10}  {row['channel'][:22]:22}  {row['title'][:80]}")
