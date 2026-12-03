"""Dropcut framing: finds where the subject is in each shot so the vertical crop keeps it, and follows it when it moves."""
import cv2
import numpy as np

import faces

W = 288


def grab(cap, t, crop):
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000)
    ok, fr = cap.read()
    if not ok:
        return None
    h, w = fr.shape[:2]
    l, tp, r, b = crop
    fr = fr[int(tp * h):max(int(tp * h) + 2, int(b * h)), int(l * w):max(int(l * w) + 2, int(r * w))]
    return cv2.resize(fr, (W, max(2, int(fr.shape[0] * W / fr.shape[1]))), interpolation=cv2.INTER_AREA)


def saliency(a, b=None):
    g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    edge = cv2.GaussianBlur(np.hypot(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)), (0, 0), 3)
    lab = cv2.GaussianBlur(cv2.cvtColor(a, cv2.COLOR_BGR2LAB).astype(np.float32), (0, 0), 2)
    col = np.linalg.norm(lab - np.median(lab.reshape(-1, 3), axis=0), axis=2)
    s = 0.45 * edge / (edge.max() + 1e-6) + 0.35 * col / (col.max() + 1e-6)
    if b is not None and b.shape == a.shape:
        mot = cv2.GaussianBlur(np.abs(g - cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float32)), (0, 0), 4)
        if mot.max() > 6:
            s += 0.55 * mot / mot.max()
    f = faces.largest(a)
    if f:
        H, Wd = a.shape[:2]
        yy, xx = np.mgrid[0:H, 0:Wd].astype(np.float32)
        s += 3.0 * np.exp(-(((xx - f['x'] * Wd) / (f['w'] * Wd * 0.9)) ** 2 + ((yy - f['y'] * H) / (f['h'] * H * 0.9)) ** 2))
    return s


def best(profile, frac, prior):
    n = len(profile)
    win = max(2, int(round(n * frac)))
    if win >= n - 1:
        return 0.5, 1.0, 1.0
    c = np.concatenate([[0], np.cumsum(profile)])
    sums = c[win:] - c[:-win]
    centres = (np.arange(len(sums)) + win / 2) / n
    i = int(np.argmax(sums))
    j = int(np.argmin(np.abs(centres - prior)))
    total = float(profile.sum()) + 1e-6
    if sums[j] >= 0.82 * sums[i]:
        return float(centres[j]), float(sums[j] / total), float(sums[j] / (sums[i] + 1e-6))
    return float(centres[i]), float(sums[i] / total), float(sums[j] / (sums[i] + 1e-6))


def exposure(fr, x, y, fx, fy):
    h, w = fr.shape[:2]
    x0, y0 = int(max(0.0, min(1 - fx, x - fx / 2)) * w), int(max(0.0, min(1 - fy, y - fy / 2)) * h)
    g = cv2.cvtColor(fr[y0:y0 + max(2, int(fy * h)), x0:x0 + max(2, int(fx * w))], cv2.COLOR_BGR2GRAY)
    return float((g > 232).mean()), float((g < 22).mean())


def autofocus(tl, log=None):
    W_out, H_out = tl.get('size', [1080, 1920])
    ch = {'full': H_out, 'square': W_out, 'tall': int(W_out * 1.25)}.get(tl.get('layout', 'full'), H_out)
    caps = {}
    for i, s in enumerate(tl['segments']):
        if s.get('kind') != 'video' or s.get('fit') == 'contain':
            continue
        if s['src'] not in caps:
            caps[s['src']] = cv2.VideoCapture(s['src'])
        cap = caps[s['src']]
        crop = s.get('crop', [0, 0, 1, 1])
        d = s['t1'] - s['t0']
        span = d * s.get('speed', 1.0)
        f0, f0b = grab(cap, s['src_in'] + 0.05, crop), grab(cap, s['src_in'] + 0.30, crop)
        f1, f1b = grab(cap, s['src_in'] + max(0.1, span - 0.05), crop), grab(cap, s['src_in'] + max(0.1, span - 0.30), crop)
        if f0 is None or f1 is None:
            continue
        sh, sw = f0.shape[:2]
        scale = max(W_out / sw, ch / sh) * 1.09
        fx, fy = min(1.0, W_out / (scale * sw)), min(1.0, ch / (scale * sh))
        out = []
        for a, b in ((f0, f0b), (f1, f1b)):
            sal = saliency(a, b)
            x, share, kept = best(sal.sum(axis=0), fx, s['focus'][0])
            y, _, _ = best(sal.sum(axis=1), fy, s['focus'][1])
            out.append((x, y, share, kept))
        s['interest'] = round(min(out[0][2], out[1][2]), 2)
        s['contrast'] = round(float(min(f0.std(), f1.std())), 1)
        aim = [s['focus'], s['focus']] if s.get('focus_locked') else [o[:2] for o in out]
        ex = [exposure(f, a[0], a[1], fx, fy) for f, a in zip((f0, f1), aim)]
        s['blown'] = round((ex[0][0] + ex[1][0]) / 2, 2)
        s['dark'] = round(min(ex[0][1], ex[1][1]), 2)
        if s.get('focus_locked'):
            continue
        moved = abs(out[0][0] - s['focus'][0]) > 0.03 or abs(out[1][0] - s['focus'][0]) > 0.03
        s['focus'] = [round(out[0][0], 3), round(out[0][1], 3)]
        if abs(out[1][0] - out[0][0]) > 0.025 or abs(out[1][1] - out[0][1]) > 0.025:
            s['focus_end'] = [round(out[1][0], 3), round(out[1][1], 3)]
        if log and moved:
            log(f"  framing {i} {s['clip']}: focus -> {s['focus'][0]:.2f}" + (f" .. {s['focus_end'][0]:.2f}" if 'focus_end' in s else ''))
    for cap in caps.values():
        cap.release()
    return tl
