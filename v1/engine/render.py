"""Dropcut renderer: turns a resolved timeline into a vertical video (blurred transitions through the cut, beat pulse, grade, kinetic text)."""
import bisect
import json
import math
import platform
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

import host
import text as T

cv2.setNumThreads(host.THREADS)

GRADES = {
    'cold': dict(sat=0.52, con=0.24, black=0.018, sh=(1.08, 1.01, 0.94), hi=(1.02, 1.0, 0.99), sharp=0.85, glow=0.14, vig=0.24, clar=0.42, lift=0.9),
    'vivid': dict(sat=1.36, con=0.28, black=0.022, sh=(1.10, 1.02, 0.90), hi=(0.93, 1.0, 1.07), sharp=0.85, glow=0.30, vig=0.22, clar=0.40, lift=0.9),
    'film': dict(sat=0.94, con=0.20, black=0.015, sh=(1.06, 1.02, 0.94), hi=(0.96, 1.0, 1.05), sharp=0.4, glow=0.15, vig=0.24, clar=0.16, lift=0.3),
    'warm': dict(sat=1.12, con=0.18, black=0.01, sh=(0.97, 1.0, 1.03), hi=(0.94, 1.0, 1.06), sharp=0.4, glow=0.12, vig=0.20, clar=0.16, lift=0.3),
    'bw': dict(sat=0.0, con=0.32, black=0.02, sh=(1.0, 1.0, 1.0), hi=(1.0, 1.0, 1.0), sharp=0.85, glow=0.10, vig=0.26, clar=0.45, lift=0.9),
    'clean': dict(sat=1.06, con=0.10, black=0.0, sh=(1.0, 1.0, 1.0), hi=(1.0, 1.0, 1.0), sharp=0.35, glow=0.0, vig=0.12, clar=0.10, lift=0.0),
}
TA, TB, XF = 0.15, 0.22, 0.034
TRANS = ('cut', 'zoom', 'whip_l', 'whip_r', 'whip_up', 'whip_down', 'spin', 'flash')


def trans_of(seg):
    t = seg.get('trans')
    if t in TRANS:
        return t
    m = seg.get('move', 'hold')
    if m in ('punch_in', 'punch_out'):
        return 'zoom'
    return m if m.startswith('whip') else 'cut'


def build_grade(name):
    g = GRADES.get(name, GRADES['clean'])
    x = np.linspace(0, 1, 256)
    y = x + (x * x * (3 - 2 * x) - x) * g['con'] * 2.2
    y = np.clip((y - g['black']) / (1 - g['black']), 0, 1)
    lut = np.zeros((256, 1, 3), np.uint8)
    for c in range(3):
        gain = g['sh'][c] * (1 - x) + g['hi'][c] * x
        lut[:, 0, c] = np.clip(y * gain * 255, 0, 255)
    s = g['sat']
    w = np.array([0.114, 0.587, 0.299])
    m = np.outer(np.ones(3), w) * (1 - s) + np.eye(3) * s
    return dict(g, lut=lut, m=m.astype(np.float32))


class Clip:
    def __init__(self, seg):
        self.kind = seg.get('kind', 'video')
        self.cache = {}
        self.pos = -1
        if self.kind == 'video':
            self.cap = cv2.VideoCapture(seg['src'])
            self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
            self.n = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 10 ** 9
            self.w = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            self.h = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            l, t, r, b = seg.get('crop') or [0, 0, 1, 1]
            self.rect = (int(l * self.w), int(t * self.h), max(int(l * self.w) + 16, int(r * self.w)), max(int(t * self.h) + 16, int(b * self.h)))
            self.w, self.h = self.rect[2] - self.rect[0], self.rect[3] - self.rect[1]
        else:
            if self.kind == 'image':
                im = cv2.imread(seg['src'], cv2.IMREAD_UNCHANGED)
                if im is None:
                    im = np.zeros((1080, 1920, 3), np.uint8)
                if im.ndim == 2:
                    im = cv2.cvtColor(im, cv2.COLOR_GRAY2BGR)
                if im.shape[2] == 4:
                    a = im[..., 3:4].astype(np.float32) / 255
                    bg = 255 if seg.get('bg') == 'white' else 0
                    im = (im[..., :3].astype(np.float32) * a + bg * (1 - a)).astype(np.uint8)
            else:
                im = np.zeros((1080, 1920, 3), np.uint8)
            self.still = im
            self.fps = 0
            self.h, self.w = im.shape[:2]

    def get(self, i):
        i = max(0, min(self.n - 1, i))
        if i in self.cache:
            return self.cache[i]
        if not (self.pos < i <= self.pos + 16):
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, i)
            self.pos = i - 1
        fr = None
        while self.pos < i:
            if self.pos < i - 1:
                self.cap.grab()
                self.pos += 1
                continue
            ok, fr = self.cap.read()
            self.pos += 1
            if not ok:
                fr = None
        if fr is None:
            fr = next(reversed(self.cache.values())) if self.cache else np.zeros((self.h or 1080, self.w or 1920, 3), np.uint8)
        else:
            x0, y0, x1, y1 = self.rect
            fr = np.ascontiguousarray(fr[y0:y1, x0:x1])
        self.cache[i] = fr
        while len(self.cache) > 4:
            self.cache.pop(next(iter(self.cache)))
        return fr

    def at(self, t, blend):
        if self.kind != 'video':
            return self.still
        f = max(0.0, t * self.fps)
        i = int(f)
        frac = f - i
        if blend and 0.04 < frac < 0.96:
            return cv2.addWeighted(self.get(i), 1 - frac, self.get(i + 1), frac, 0)
        return self.get(i + (1 if frac >= 0.96 else 0))

    def close(self):
        if self.kind == 'video':
            self.cap.release()
        self.cache = {}


def advance(seg, a, d):
    sp = seg.get('speed', 1.0)
    r = seg.get('ramp', 'none')
    if r == 'none' or d <= 0 or a <= 0 or a >= d:
        return sp * a
    k = 2.6
    x = a / d
    w = lambda u: (1 - math.exp(-k * u)) / (1 - math.exp(-k))
    return sp * d * (w(x) if r == 'fast_in' else 1 - w(1 - x))


def wob(t, seed):
    return math.sin(t * 41.3 + seed * 12.9) * 0.6 + math.sin(t * 67.9 + seed * 4.1) * 0.4


def camera(seg, a, d, nxt, beat, span_y):
    e = seg.get('energy', 0.6)
    m = seg.get('move', 'hold')
    i = seg.get('_i', 0)
    x = min(max(a / d, 0), 1) if d > 0 else 0
    sm = x * x * (3 - 2 * x)
    sgn = 1 if i % 2 == 0 else -1
    z, dx, dy, roll = 1.0, 0.0, 0.0, 0.0
    if m in ('push_in', 'punch_in'):
        z = 1.02 + e * 0.12 * (x if m == 'punch_in' else sm)
    elif m in ('pull_out', 'punch_out'):
        z = 1.02 + e * 0.12 * (1 - (x if m == 'punch_out' else sm))
    elif m == 'drift':
        z = 1.07
        dx = sgn * e * 46 * (x - 0.5)
    elif m.startswith('whip'):
        z = 1.05 + e * 0.05 * x
    smear = [0.0, 0.0, 0.0, 0.0]
    tin = trans_of(seg)
    if tin != 'cut' and i > 0 and a < TB:
        u = min(1.25, max(0.0, 1 - a / TB)) ** 2.6
        roll += sgn * e * 0.8 * x
        if tin == 'zoom':
            z *= 1 + 0.52 * e * u
            roll -= sgn * 3.0 * e * u
            smear[0] += 0.34 * e * u
        elif tin == 'flash':
            z *= 1 + 0.20 * e * min(1.0, max(0.0, 1 - a / 0.15)) ** 2
        elif tin == 'spin':
            z *= 1 + 0.36 * e * u
            roll -= sgn * 24 * u
            smear[0] += 0.14 * e * u
            smear[1] -= sgn * 11 * u
        elif tin in ('whip_l', 'whip_r'):
            w = 1 if tin == 'whip_l' else -1
            dx += w * 900 * u
            smear[2] += w * 330 * u
        elif tin in ('whip_up', 'whip_down'):
            w = 1 if tin == 'whip_up' else -1
            dy += w * span_y * 0.85 * u
            smear[3] += w * 330 * u
        amp = 18 * e * math.exp(-max(a, 0) / 0.2)
        dx += amp * wob(a * 2.2, i)
        dy += amp * wob(a * 2.2 + 3.1, i + 5)
    elif 'shake' in seg.get('fx', []):
        amp = 22 * e * math.exp(-max(a, 0) / 0.2)
        dx += amp * wob(a * 2.2, i)
        dy += amp * wob(a * 2.2 + 3.1, i + 5)
    tout = trans_of(nxt) if nxt is not None else 'cut'
    if tout not in ('cut', 'flash') and a > d - TA:
        en = nxt.get('energy', 0.6)
        v = min(1.2, (a - (d - TA)) / TA) ** 2.2
        if tout == 'zoom':
            z *= 1 - 0.15 * en * v
            roll -= sgn * 2.0 * en * v
            smear[0] += 0.30 * en * v
        elif tout == 'spin':
            z *= 1 - 0.08 * en * v
            roll -= sgn * 20 * v
            smear[0] += 0.10 * en * v
            smear[1] += sgn * 10 * v
        elif tout in ('whip_l', 'whip_r'):
            w = 1 if tout == 'whip_l' else -1
            dx -= w * 900 * v
            smear[2] += w * 330 * v
        elif tout in ('whip_up', 'whip_down'):
            w = 1 if tout == 'whip_up' else -1
            dy -= w * span_y * 0.85 * v
            smear[3] += w * 330 * v
    z *= 1 + 0.032 * e * beat
    return z, dx, dy, math.radians(roll), smear


def streak(img, zoom, roll, dx, dy):
    h, w = img.shape[:2]
    reach = max(abs(zoom) * w * 0.6, abs(roll) * w * 0.011, abs(dx), abs(dy))
    if reach < 2.5:
        return img, False
    out = img
    for j in range(5 if reach > 48 else 4 if reach > 14 else 3):
        f = 0.5 ** (j + 1)
        m = cv2.getRotationMatrix2D((w / 2, h / 2), roll * f, 1 + zoom * f)
        m[0, 2] += dx * f
        m[1, 2] += dy * f
        out = cv2.addWeighted(out, 0.5, cv2.warpAffine(out, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101), 0.5, 0)
    return out, True


def matrix(sw, sh, cw, ch, seg, z, dx, dy, roll, x):
    base = min(cw / sw, ch / sh) * 0.86 if seg.get('fit') == 'contain' else max(cw / sw, ch / sh)
    S = base * z
    f0 = seg.get('focus', [0.5, 0.5])
    f1 = seg.get('focus_end', f0)
    fx, fy = f0[0] + (f1[0] - f0[0]) * x, f0[1] + (f1[1] - f0[1]) * x
    hx, hy = cw / (2 * S), ch / (2 * S)
    cx = min(max(fx * sw, hx), sw - hx) if hx * 2 <= sw else sw / 2
    cy = min(max(fy * sh, hy), sh - hy) if hy * 2 <= sh else sh / 2
    c, s = math.cos(roll) * S, math.sin(roll) * S
    return np.array([[c, -s, cw / 2 + dx - (c * cx - s * cy)], [s, c, ch / 2 + dy - (s * cx + c * cy)]], np.float32)


class Renderer:
    def __init__(self, tl, scale=1.0, fps=None):
        self.tl = tl
        self.W, self.H = int(tl.get('size', [1080, 1920])[0] * scale) // 2 * 2, int(tl.get('size', [1080, 1920])[1] * scale) // 2 * 2
        self.k = self.W / 1080
        self.fps = fps or tl.get('fps', 60)
        self.segs = sorted(tl['segments'], key=lambda s: s['t0'])
        for i, s in enumerate(self.segs):
            s['_i'] = i
        self.dur = tl.get('duration') or self.segs[-1]['t1']
        lay = tl.get('layout', 'full')
        self.ch = {'full': self.H, 'square': self.W, 'tall': int(self.W * 1.25) // 2 * 2}.get(lay, self.H)
        self.cy0 = (self.H - self.ch) // 2
        self.grades = {}
        self.clips = {}
        self.vig = {}
        self.sprites = {}
        self.shades = {}
        self.pulses = sorted((float(p[0]), float(p[1])) for p in tl.get('pulse', []))
        self.ptimes = [p[0] for p in self.pulses]
        mark = tl.get('watermark')
        self.wm = T.watermark(mark, self.W) if mark and Path(mark).exists() else None
        self.sting = float(tl.get('sting') or 0)
        self.big = T.watermark(mark, self.W, rel_w=0.50, opacity=1.0) if self.wm is not None and self.sting else None

    def beat(self, t):
        i = bisect.bisect_right(self.ptimes, t) - 1
        if i < 0:
            return 0.0
        return self.pulses[i][1] * math.exp(-(t - self.pulses[i][0]) / 0.11)

    def grade(self, name):
        if name not in self.grades:
            self.grades[name] = build_grade(name)
        return self.grades[name]

    def vignette(self, amount):
        key = round(amount, 2)
        if key not in self.vig:
            yy, xx = np.mgrid[0:self.ch, 0:self.W].astype(np.float32)
            r = np.sqrt(((xx - self.W / 2) / (self.W * 0.75)) ** 2 + ((yy - self.ch / 2) / (self.ch * 0.75)) ** 2)
            m = 1 - amount * np.clip(r - 0.35, 0, 1) ** 1.6 * 1.6
            self.vig[key] = cv2.merge([np.clip(m * 255, 0, 255).astype(np.uint8)] * 3)
        return self.vig[key]

    def clip(self, seg):
        if seg['_i'] not in self.clips:
            self.clips[seg['_i']] = Clip(seg)
        return self.clips[seg['_i']]

    def exposure(self, seg, strength):
        if '_ex' not in seg:
            seg['_ex'] = None
            if seg.get('kind') == 'video' and strength > 0:
                d = seg['t1'] - seg['t0']
                cl = self.clip(seg)
                fr = cl.at(seg.get('src_in', 0.0) + advance(seg, d * 0.4, d), False)
                g = cv2.cvtColor(cv2.resize(fr, (160, 90), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
                hi, med = float(np.percentile(g, 98)), float(np.percentile(g, 50))
                if hi > 48:
                    gain = min(1.75, max(1.0, 236 / hi))
                    m2 = min(254.0, med * gain)
                    gamma = min(1.0, max(0.68, math.log(0.40) / math.log(max(m2, 4) / 255))) if m2 < 102 else 1.0
                    if gain > 1.03 or gamma < 0.97:
                        x = np.arange(256, dtype=np.float32) / 255
                        y = np.clip(x * gain, 0, 1) ** gamma
                        seg['_ex'] = np.clip((x + (y - x) * strength) * 255, 0, 255).astype(np.uint8)
        return seg['_ex']

    def shot(self, seg, t, nxt):
        d = seg['t1'] - seg['t0']
        a = t - seg['t0']
        cl = self.clip(seg)
        dt = 0.25 / self.fps
        local = (advance(seg, a + dt, d) - advance(seg, a, d)) / dt
        src = cl.at(seg.get('src_in', 0.0) + advance(seg, a, d), cl.fps > 0 and local * cl.fps / self.fps < 0.8)
        x = min(max(a / d, 0), 1) if d > 0 else 0
        sh = 0.8 / self.fps
        span_y = self.ch / self.k

        def mat(j, n):
            ts = sh * j / max(1, n - 1)
            c = camera(seg, a - ts, d, nxt, self.beat(t - ts), span_y)
            return matrix(cl.w, cl.h, self.W, self.ch, seg, c[0], c[1] * self.k, c[2] * self.k, c[3], x)

        first, last = mat(0, 2), mat(1, 2)
        sm = camera(seg, a, d, nxt, 0.0, span_y)[4]
        heavy = abs(sm[0]) > 0.02 or abs(sm[1]) > 1 or abs(sm[2]) > 12 or abs(sm[3]) > 12
        corners = np.array([[0, 0, 1], [cl.w, 0, 1], [0, cl.h, 1], [cl.w, cl.h, 1]], np.float32).T
        disp = float(np.abs(first @ corners - last @ corners).max())
        border = cv2.BORDER_CONSTANT if seg.get('fit') == 'contain' else cv2.BORDER_REFLECT_101
        if disp < 3 or heavy:
            img, soft = cv2.warpAffine(src, first, (self.W, self.ch), flags=cv2.INTER_LINEAR, borderMode=border), False
        else:
            n = min(12, 3 + int(disp / (9 * self.k + 1)))
            acc = np.zeros((self.ch, self.W, 3), np.float32)
            for j in range(n):
                cv2.accumulate(cv2.warpAffine(src, mat(j, n), (self.W, self.ch), flags=cv2.INTER_LINEAR, borderMode=border), acc)
            img, soft = cv2.convertScaleAbs(acc, alpha=1.0 / n), True
        img, smeared = streak(img, sm[0], sm[1], sm[2] * self.k, sm[3] * self.k)
        return img, soft or smeared

    def finish(self, img, seg, t, blurred):
        fx = seg.get('fx', [])
        a = t - seg['t0']
        b = seg['t1'] - t
        g = self.grade('bw' if 'bw' in fx else seg.get('grade') or self.tl.get('grade', 'clean'))
        ex = self.exposure(seg, g['lift'])
        if ex is not None:
            img = cv2.LUT(img, ex)
        img = cv2.LUT(cv2.transform(img, g['m']), g['lut'])
        if g['clar'] > 0:
            small = cv2.resize(img, (self.W // 4, self.ch // 4), interpolation=cv2.INTER_AREA)
            soft = cv2.resize(cv2.GaussianBlur(small, (0, 0), 9 * self.k + 1), (self.W, self.ch), interpolation=cv2.INTER_LINEAR)
            img = cv2.addWeighted(img, 1 + g['clar'], soft, -g['clar'], 0)
        if g['sharp'] > 0 and not blurred:
            soft = cv2.GaussianBlur(img, (0, 0), 1.3 * self.k + 0.3)
            img = cv2.addWeighted(img, 1 + g['sharp'], soft, -g['sharp'], 0)
        if g['glow'] > 0 or 'glow' in fx:
            small = cv2.resize(img, (self.W // 4, self.ch // 4), interpolation=cv2.INTER_AREA)
            small = cv2.GaussianBlur(cv2.subtract(small, (150, 150, 150, 0)), (0, 0), 7 * self.k + 1)
            img = cv2.add(img, cv2.resize(cv2.convertScaleAbs(small, alpha=max(g['glow'], 0.5 if 'glow' in fx else 0)), (self.W, self.ch), interpolation=cv2.INTER_LINEAR))
        if g['vig'] > 0:
            img = cv2.multiply(img, self.vignette(g['vig']), scale=1 / 255)
        if 'rgb' in fx:
            s = int(round(16 * self.k * math.exp(-max(a, 0) / 0.13)))
            if s > 0:
                img[..., 2] = np.roll(img[..., 2], s, axis=1)
                img[..., 0] = np.roll(img[..., 0], -s, axis=1)
        if 'dim' in fx:
            img = cv2.convertScaleAbs(img, alpha=0.42)
        e = seg.get('energy', 0.6)
        gain = 1 + 0.07 * e * self.beat(t)
        tin = trans_of(seg)
        if tin != 'cut' and seg['_i'] > 0 and a >= 0:
            gain += (0.50 if tin == 'flash' else 0.26) * e * math.exp(-a / 0.05)
        if gain > 1.004:
            img = cv2.convertScaleAbs(img, alpha=gain)
        if 'flash' in fx and a >= 0:
            f = 0.78 * e * math.exp(-a / 0.085)
            if f > 0.01:
                img = cv2.addWeighted(img, 1, np.full_like(img, 255), f, 0)
        fade = 1.0
        if seg.get('fade_in'):
            fade = min(fade, a / seg['fade_in'])
        if seg.get('fade_out'):
            fade = min(fade, b / seg['fade_out'])
        if fade < 0.999:
            img = cv2.convertScaleAbs(img, alpha=max(0.0, fade))
        return img

    def sprite(self, tx):
        key = json.dumps([tx.get('text'), tx.get('style'), tx.get('accent'), tx.get('color'), tx.get('scale'), tx.get('sub'), tx.get('face')], sort_keys=True)
        if key not in self.sprites:
            st = tx.get('style', 'caption')
            film = self.tl.get('mode') == 'film'
            if st == 'impact':
                sp = T.impact(tx['text'], self.W, tx.get('color', 'white'), tx.get('scale', 1.0))
            elif st == 'bar':
                sp = T.bar(tx['text'], self.W)
            elif st == 'title' and film:
                sp = T.title(tx['text'], self.W, tx.get('scale', 1.0))
            elif st in ('title', 'tag'):
                sp = T.tag(tx['text'], self.W, tx.get('color', 'white'), tx.get('scale', 1.0), tx.get('sub'))
            elif film:
                sp = T.label(tx['text'], self.W, tx.get('scale', 1.0))
            else:
                sp = T.kinetic(tx['text'], self.W, tx.get('face', 'sans'), tx.get('accent'), tx.get('color', 'white'), tx.get('scale', 1.0))
            self.sprites[key] = sp
        return self.sprites[key]

    def shade(self, kind, key, want):
        old = self.shades.get(kind)
        val = want if old is None or old[0] != key else old[1] + (want - old[1]) * 0.3
        self.shades[kind] = (key, val)
        return val

    def overlay(self, frame, t, cur=None):
        full = self.ch == self.H
        cap_y = self.cy0 + self.ch * (0.62 if full else 0.80)
        for n, tx in enumerate(self.tl.get('texts', [])):
            if not (tx['t0'] <= t < tx['t1']):
                continue
            a = t - tx['t0']
            sp = self.sprite(tx)
            st = tx.get('style', 'caption')
            if st == 'impact':
                frame[self.cy0:self.cy0 + self.ch] = cv2.convertScaleAbs(frame[self.cy0:self.cy0 + self.ch], alpha=0.30 + 0.5 * math.exp(-a / 0.05))
                sc = 1 + 0.75 * math.exp(-a / 0.05)
                amp = 16 * self.k * math.exp(-a / 0.14)
                cx, cy = self.W / 2 + amp * wob(a * 2.5, 1), self.cy0 + self.ch * tx.get('y', 0.46) + amp * wob(a * 2.5, 7)
                T.put(frame, sp, cx, cy, min(1, a * self.fps / 2 + 0.5), sc)
                s = int(round(14 * self.k * math.exp(-a / 0.07)))
                if s > 0:
                    frame[..., 2] = np.roll(frame[..., 2], s, axis=1)
                    frame[..., 0] = np.roll(frame[..., 0], -s, axis=1)
            elif st == 'bar':
                y = self.cy0 - sp[1].shape[0] / 2 if not full else self.H * 0.115
                T.put(frame, sp, self.W / 2, y, min(1.0, a / 0.12 + 0.2))
            else:
                y = cap_y if st in ('caption', 'tag') or (st == 'title' and self.tl.get('mode') != 'film') else self.cy0 + self.ch * tx.get('y', 0.5)
                lum = T.luma_under(frame, sp['plate'], self.W / 2, y)
                back = self.shade(('cap', n), cur, 0.34 + min(1.0, max(0.0, (lum - 70) / 120)) * 0.40)
                drift = (1 - T.ease(a / 0.5)) * 14 * self.k
                T.draw_kinetic(frame, sp, self.W / 2, y + drift, t, tx['t0'], tx['t1'], tx.get('times'), backing=back)
        tail = (t - (self.dur - self.sting)) / self.sting if self.sting else -1
        if self.wm is not None:
            wy = self.cy0 + self.ch * 0.705 if full else self.cy0 + self.ch + self.H * 0.043
            lum = T.luma_under(frame, self.wm[2], self.W / 2, wy)
            dim = self.shade('wm', cur, min(1.0, max(0.0, (lum - 120) / 100)) * 0.5)
            T.put(frame, self.wm, self.W / 2, wy, 1.0 - T.ease(tail * 3) if tail > 0 else 1.0, 1.0, dim)
        if tail > 0 and self.big is not None:
            frame[:] = cv2.convertScaleAbs(frame, alpha=1 - 0.74 * T.ease(tail * 1.7))
            p = T.ease((tail - 0.12) / 0.45)
            T.put(frame, self.big, self.W / 2, self.cy0 + self.ch * 0.5, p, 1.0 + 0.22 * (1 - p) ** 2)

    def view(self, seg, t, nxt):
        img, blurred = self.shot(seg, t, nxt)
        return self.finish(img, seg, t, blurred)

    def frame(self, t):
        cur = None
        for i, s in enumerate(self.segs):
            if s['t0'] <= t < s['t1']:
                cur = i
                break
        out = np.zeros((self.H, self.W, 3), np.uint8)
        for k in [k for k in self.clips if cur is None or k < cur - 1]:
            self.clips.pop(k).close()
        if cur is not None:
            seg = self.segs[cur]
            joined = lambda i: 0 <= i < len(self.segs) - 1 and self.segs[i + 1]['t0'] - self.segs[i]['t1'] < 0.02
            nxt = self.segs[cur + 1] if joined(cur) else None
            prev = self.segs[cur - 1] if joined(cur - 1) else None
            img = self.view(seg, t, nxt)
            xf = seg.get('xfade', 0)
            if xf and prev is not None and t - seg['t0'] < xf:
                w = (t - seg['t0']) / xf
                w = w * w * (3 - 2 * w)
                img = cv2.addWeighted(self.view(dict(prev, fx=[f for f in prev.get('fx', []) if f != 'flash'], fade_out=0), t, None), 1 - w, img, w, 0)
            elif nxt is not None and trans_of(nxt) not in ('cut', 'flash') and seg['t1'] - t < XF:
                w = 0.5 * (1 - (seg['t1'] - t) / XF)
                img = cv2.addWeighted(img, 1 - w, self.view(nxt, t, None), w, 0)
            elif prev is not None and trans_of(seg) not in ('cut', 'flash') and t - seg['t0'] < XF:
                w = 0.5 + 0.5 * (t - seg['t0']) / XF
                img = cv2.addWeighted(self.view(prev, t, seg), 1 - w, img, w, 0)
            out[self.cy0:self.cy0 + self.ch] = img
        self.overlay(out, t, cur)
        return out


def build_audio(tl, dur, out_wav):
    inputs, chains, labels = [], [], []
    au = tl.get('audio')
    if au and au.get('path'):
        inputs += ['-ss', f"{au.get('start', 0):.3f}", '-t', f'{dur:.3f}', '-i', au['path']]
        fo = au.get('fade_out', 0.35)
        chains.append(f"[0:a]aresample=48000,volume={au.get('gain', 1.0)},afade=t=in:d={au.get('fade_in', 0.04)},afade=t=out:st={max(0, dur - fo):.3f}:d={fo}[m]")
        labels.append('[m]')
    n = len(labels)
    for s in tl['segments']:
        if not s.get('keep_audio') or s.get('kind', 'video') != 'video' or abs(s.get('speed', 1.0) - 1) > 0.01 or s.get('ramp', 'none') != 'none':
            continue
        d = s['t1'] - s['t0']
        inputs += ['-ss', f"{s.get('src_in', 0):.3f}", '-t', f'{d:.3f}', '-i', s['src']]
        ms = int(s['t0'] * 1000)
        chains.append(f"[{n}:a]aresample=48000,aformat=channel_layouts=stereo,volume={s['keep_audio']},afade=t=in:d=0.04,afade=t=out:st={max(0, d - 0.06):.3f}:d=0.06,adelay={ms}|{ms}[s{n}]")
        labels.append(f'[s{n}]')
        n += 1
    if not labels:
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-t', f'{dur:.3f}', '-i', 'anullsrc=r=48000:cl=stereo', str(out_wav)], check=True)
        return
    mix = ''.join(labels) + f'amix=inputs={len(labels)}:normalize=0:duration=longest,alimiter=limit=0.94,apad[o]'
    subprocess.run(['ffmpeg', '-v', 'error', '-y'] + inputs + ['-filter_complex', ';'.join(chains + [mix]), '-map', '[o]', '-t', f'{dur:.3f}',
                    '-ar', '48000', '-ac', '2', str(out_wav)], check=True)


def render(tl, out, scale=1.0, fps=None, t_range=None, quiet=False, progress=None):
    out = Path(out)
    r = Renderer(tl, scale, fps)
    t0, t1 = t_range or (0.0, r.dur)
    wav = out.with_suffix('.wav')
    build_audio(tl, r.dur, wav)
    enc = ['-c:v', 'h264_videotoolbox', '-b:v', f'{11 * scale * scale + 1.5:.1f}M', '-profile:v', 'high'] if platform.system() == 'Darwin' \
        else ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-maxrate', f'{13 * scale * scale + 1.5:.1f}M',
              '-bufsize', f'{26 * scale * scale + 3:.1f}M', '-threads', str(host.THREADS)]
    cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{r.W}x{r.H}', '-r', str(r.fps), '-i', '-',
           '-ss', f'{t0:.3f}', '-i', str(wav), '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p',
           '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709'] + enc + \
          ['-c:a', 'aac', '-b:a', '256k', '-shortest', '-movflags', '+faststart', str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    n = int(round((t1 - t0) * r.fps))
    start = time.time()
    for i in range(n):
        p.stdin.write(r.frame(t0 + i / r.fps).tobytes())
        if progress and i % 45 == 0:
            progress(i / max(1, n))
        if not quiet and i % 120 == 0:
            print(f'  frame {i}/{n}  {time.time() - start:.0f}s', flush=True)
    p.stdin.close()
    p.wait()
    wav.unlink(missing_ok=True)
    if not quiet:
        print(f'rendered {out}  {n} frames in {time.time() - start:.0f}s')
    return out


if __name__ == '__main__':
    tl = json.loads(Path(sys.argv[1]).read_text())
    render(tl, sys.argv[2], scale=float(sys.argv[3]) if len(sys.argv) > 3 else 1.0, fps=int(sys.argv[4]) if len(sys.argv) > 4 else None)
