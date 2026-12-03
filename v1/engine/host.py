"""Dropcut host setup: tool paths, the studio secrets file and the thread budget, so the engine runs the same on macOS and Windows."""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == 'nt'


def prepare():
    extra = [str(p) for p in (ROOT / 'bin', Path(sys.executable).parent) if p.is_dir()]
    os.environ['PATH'] = os.pathsep.join(extra + [os.environ.get('PATH', '')])
    env = Path(os.environ.get('DROPCUT_ENV', ROOT / 'studio.env'))
    if env.exists():
        for line in env.read_text(encoding='utf-8-sig').splitlines():
            k, _, v = line.partition('=')
            k, v = k.replace('export ', '').strip(), v.strip().strip('"\'')
            if k and v and not k.startswith('#') and not os.environ.get(k):
                os.environ[k] = v


prepare()
THREADS = max(1, int(os.environ.get('DROPCUT_THREADS', '2')))
JOBS = Path(os.environ.get('DROPCUT_JOBS') or (ROOT / 'jobs' if (ROOT / 'jobs').is_dir() else ROOT / 'Niepotrzebne' / 'jobs'))
YT = ['yt-dlp'] + ([] if shutil.which('deno') or not shutil.which('node') else ['--js-runtimes', 'node'])
