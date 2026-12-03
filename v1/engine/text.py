"""Dropcut text: kinetic captions that light up word by word, name tags, impact words, meme bars and the watermark."""
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONTS = Path(__file__).resolve().parent / 'fonts'
EMOJI = [p for p in ('/System/Library/Fonts/Apple Color Emoji.ttc', str(FONTS / 'NotoColorEmoji.ttf'), 'C:/Windows/Fonts/seguiemj.ttf')
         if Path(p).exists()]
ACCENTS = {'red': (255, 58, 58), 'green': (70, 255, 120), 'purple': (190, 110, 255), 'gold': (255, 205, 70),
           'blue': (90, 170, 255), 'white': (255, 255, 255)}
FACES = {'sans': ('Inter.ttf', 800, 0.033, 0.07), 'italic': ('Montserrat-Italic.ttf', 800, 0.033, 0.08),
         'serif': ('PlayfairDisplay-Italic.ttf', 700, 0.042, 0.02)}


def font(name, size, weight=None):
    f = ImageFont.truetype(str(FONTS / name), size)
    if weight:
        try:
            f.set_variation_by_axes([min(max(size, a['minimum']), a['maximum']) if b'ptical' in a['name'] else weight
                                     for a in f.get_variation_axes()])
        except Exception:
            pass
    return f


def tracked_width(f, s, track):
    return sum(f.getlength(c) for c in s) + track * max(0, len(s) - 1)


def wrap(words, f, track, max_w):
    space = f.getlength(' ') + track
    lines, cur, cur_w = [], [], 0
    for w in words:
        ww = tracked_width(f, w, track)
        if cur and cur_w + space + ww > max_w:
            lines.append(cur)
            cur, cur_w = [w], ww
        else:
            cur_w = cur_w + space + ww if cur else ww
            cur.append(w)
    if cur:
        lines.append(cur)
    if len(lines) == 2 and len(lines[1]) == 1 and len(lines[0]) > 2:
        lines[1].insert(0, lines[0].pop())
    return lines


def draw_lines(lines, f, track, colors, line_h, pad, shear=0.0):
    space = f.getlength(' ') + track
    widths = [sum(tracked_width(f, w, track) for w in ln) + space * (len(ln) - 1) for ln in lines]
    W = int(max(widths) + pad * 2)
    H = int(line_h * len(lines) + pad * 2)
    ink = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ink)
    k = 0
    for li, ln in enumerate(lines):
        x = (W - widths[li]) / 2
        y = pad + li * line_h
        for w in ln:
            col = colors[k]
            k += 1
            for c in w:
                d.text((x, y), c, font=f, fill=col + (255,))
                x += f.getlength(c) + track
            x += space - track
    if shear:
        ink = ink.transform(ink.size, Image.AFFINE, (1, shear, -shear * H / 2, 0, 1, 0), Image.BICUBIC)
    return ink


def glow_sprite(ink, radii=((9, 0.95), (26, 0.5)), shadow=0.45, k=1.0):
    a = np.asarray(ink).astype(np.float32)
    alpha = a[..., 3:4] / 255
    pre = a[..., :3] * alpha
    add = pre.copy()
    pm = Image.fromarray(np.dstack([pre, a[..., 3:4]]).astype(np.uint8), 'RGBA')
    for r, gain in radii:
        g = np.asarray(pm.filter(ImageFilter.GaussianBlur(r * k))).astype(np.float32)[..., :3]
        add += g * gain
    sh = np.asarray(ink.getchannel('A').filter(ImageFilter.GaussianBlur(7 * k))).astype(np.float32) / 255
    occ = np.clip(alpha[..., 0] + sh * shadow * (1 - alpha[..., 0]), 0, 1)
    return np.clip(add, 0, 255)[..., ::-1].copy(), occ


def word_sprite(word, f, track, ink_rgb, glow_rgb, pad, k, glow):
    w = int(tracked_width(f, word, track) + pad * 2)
    asc, desc = f.getmetrics()
    h = int(asc + desc + pad * 2)
    mask = Image.new('L', (w, h), 0)
    d = ImageDraw.Draw(mask)
    x = pad
    for c in word:
        d.text((x, pad), c, font=f, fill=255)
        x += f.getlength(c) + track
    a = np.asarray(mask).astype(np.float32) / 255
    ink = a[..., None] * np.array(ink_rgb[::-1], np.float32)
    halo = np.zeros_like(ink)
    if glow:
        for r, gain in ((7, 0.9), (22, 0.55)):
            b = np.asarray(mask.filter(ImageFilter.GaussianBlur(r * k))).astype(np.float32) / 255
            halo += b[..., None] * np.array(glow_rgb[::-1], np.float32) * gain * glow
    sh = np.asarray(mask.filter(ImageFilter.GaussianBlur(6 * k))).astype(np.float32) / 255
    occ = np.clip(a + sh * 0.5 * (1 - a), 0, 1)
    return ink, halo, occ


def kinetic(text, width=1080, face='sans', accent=None, color='white', scale=1.0, sub=None, glow=1.0, upper=True, size=None, weight=None,
            track=None):
    name, wght, rel, trk = FACES.get(face, FACES['sans'])
    k = width / 1080
    px = int(width * (size or rel) * scale)
    f = font(name, px, weight or wght)
    tr = px * (trk if track is None else track)
    words = (text.upper() if upper else text).split()
    lines = wrap(words, f, tr, width * 0.80)
    acc = {w.upper().strip('.,!?') for w in (accent or [])}
    tint = ACCENTS.get(color, ACCENTS['white'])
    pad = int(64 * k) if glow else int(18 * k)
    space = f.getlength(' ') + tr
    line_h = px * 1.24
    out, widths = [], [sum(tracked_width(f, w, tr) for w in ln) + space * (len(ln) - 1) for ln in lines]
    total_h = line_h * len(lines) + (px * 0.9 if sub else 0)
    i = 0
    for li, ln in enumerate(lines):
        x = -widths[li] / 2
        y = -total_h / 2 + li * line_h + line_h / 2
        for w in ln:
            hot = w.upper().strip('.,!?') in acc
            ink_rgb = tint if hot else tuple(int(255 - (255 - c) * 0.12) for c in tint)
            ww = tracked_width(f, w, tr)
            ink, halo, occ = word_sprite(w, f, tr, ink_rgb, tint, pad, k, glow)
            out.append({'ink': ink, 'halo': halo, 'occ': occ, 'x': x + ww / 2, 'y': y, 'i': i})
            x += ww + space
            i += 1
    if sub:
        fs = font('Inter.ttf', max(10, int(px * 0.50)), 600)
        ink, halo, occ = word_sprite(sub.upper(), fs, fs.size * 0.36, (215, 215, 215), tint, int(26 * k), k, 0.0)
        out.append({'ink': ink, 'halo': halo, 'occ': occ, 'x': 0.0, 'y': -total_h / 2 + line_h * len(lines) + px * 0.42, 'i': i, 'sub': True})
    bw, bh = int(max(widths) + px * 2.4), int(total_h + px * 2.2)
    yy, xx = np.mgrid[0:bh, 0:bw].astype(np.float32)
    rx, ry = (xx - bw / 2) / (bw / 2), (yy - bh / 2) / (bh / 2)
    plate = np.clip(1.25 - np.sqrt(rx ** 4 + ry ** 2) * 1.25, 0, 1) ** 1.5
    return {'words': out, 'plate': plate.astype(np.float32)}


def blend(frame, add, occ, cx, cy, alpha=1.0, scale=1.0):
    if alpha <= 0.003:
        return
    if abs(scale - 1) > 0.004:
        add = cv2.resize(add, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
        occ = cv2.resize(occ, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    h, w = occ.shape
    x0, y0 = int(round(cx - w / 2)), int(round(cy - h / 2))
    fx0, fy0 = max(0, x0), max(0, y0)
    fx1, fy1 = min(frame.shape[1], x0 + w), min(frame.shape[0], y0 + h)
    if fx1 <= fx0 or fy1 <= fy0:
        return
    sa = add[fy0 - y0:fy1 - y0, fx0 - x0:fx1 - x0]
    so = occ[fy0 - y0:fy1 - y0, fx0 - x0:fx1 - x0, None]
    roi = frame[fy0:fy1, fx0:fx1].astype(np.float32)
    frame[fy0:fy1, fx0:fx1] = np.clip(roi * (1 - alpha * so) + alpha * sa, 0, 255).astype(np.uint8)


def luma_under(frame, mask, cx, cy):
    h, w = mask.shape
    x0, y0 = int(round(cx - w / 2)), int(round(cy - h / 2))
    fx0, fy0 = max(0, x0), max(0, y0)
    fx1, fy1 = min(frame.shape[1], x0 + w), min(frame.shape[0], y0 + h)
    if fx1 - fx0 < 8 or fy1 - fy0 < 8:
        return 0.0
    st = 4 if w > 400 else 2
    sel = mask[fy0 - y0:fy1 - y0:st, fx0 - x0:fx1 - x0:st] > 0.5
    if not sel.any():
        return 0.0
    lum = cv2.cvtColor(np.ascontiguousarray(frame[fy0:fy1:st, fx0:fx1:st]), cv2.COLOR_BGR2GRAY)
    return float(np.percentile(lum[sel], 85))


def shade(frame, mask, cx, cy, amount):
    if amount <= 0.01:
        return
    h, w = mask.shape
    x0, y0 = int(round(cx - w / 2)), int(round(cy - h / 2))
    fx0, fy0 = max(0, x0), max(0, y0)
    fx1, fy1 = min(frame.shape[1], x0 + w), min(frame.shape[0], y0 + h)
    if fx1 <= fx0 or fy1 <= fy0:
        return
    m = mask[fy0 - y0:fy1 - y0, fx0 - x0:fx1 - x0, None]
    frame[fy0:fy1, fx0:fx1] = (frame[fy0:fy1, fx0:fx1].astype(np.float32) * (1 - amount * m)).astype(np.uint8)


def ease(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def draw_kinetic(frame, block, cx, cy, t, t0, t1, times=None, stagger=0.085, backing=0.0):
    life = min(1.0, (t1 - t) / 0.16)
    if life <= 0:
        return
    shade(frame, block['plate'], cx, cy, backing * ease(life) * ease((t - t0) / 0.2))
    for wd in block['words']:
        r = times[wd['i']] if times and wd['i'] < len(times) else t0 + wd['i'] * stagger
        p = (t - r) / 0.15
        if p <= 0:
            continue
        lit = ease((p - 0.25) / 0.75)
        flare = 0.55 * float(np.exp(-max(0.0, p - 1.0) / 0.9)) if p > 0.6 else 0.0
        sc = 1.0 + 0.11 * (1 - ease(p)) ** 2
        gi = 1.0 if wd.get('sub') else 0.42 + 0.58 * lit
        add = wd['ink'] * gi + wd['halo'] * (lit * (1 + flare) * ease(life * 1.6))
        blend(frame, np.minimum(add, 255), wd['occ'], cx + wd['x'] * sc, cy + wd['y'] * sc, ease(p * 2.2) * ease(life), sc)


def label(text, width=1080, scale=1.0):
    return kinetic(text, width, 'sans', scale=scale, glow=0.0, size=0.030, weight=600, track=0.32)


def title(text, width=1080, scale=1.0):
    return kinetic(text, width, 'sans', scale=scale, glow=0.0, upper=False, size=0.066, weight=700, track=-0.012)


def tag(text, width=1080, color='white', scale=1.0, sub=None):
    return kinetic(text, width, 'sans', color=color, scale=scale, sub=sub, glow=0.9, size=0.042, weight=800, track=0.10)


def impact(text, width=1080, color='white', scale=1.0):
    s = text.upper()
    k = width / 1080
    size = int(width * 0.30 * scale)
    f = font('Anton-Regular.ttf', size)
    track = size * 0.02
    while tracked_width(f, s, track) > width * 0.84 and size > 60:
        size = int(size * 0.94)
        f = font('Anton-Regular.ttf', size)
        track = size * 0.02
    ink = draw_lines([[s]] if ' ' not in s else wrap(s.split(), f, track, width * 0.84), f, track,
                     [ACCENTS.get(color, ACCENTS['white'])] * len(s.split()), size * 1.12, int(110 * k), shear=0.12)
    return glow_sprite(ink, radii=((12, 0.5), (44, 0.3)), shadow=0.7, k=k)


def is_emoji(c):
    o = ord(c)
    return o >= 0x1F000 or 0x2600 <= o <= 0x27BF or o in (0x200D, 0xFE0F)


def emoji_tile(s, size):
    for path in EMOJI:
        for strike in (160, 109, 96, 64, 48):
            try:
                f = ImageFont.truetype(path, strike)
            except OSError:
                continue
            im = Image.new('RGBA', (int(f.getlength(s)) + strike, strike * 2), (0, 0, 0, 0))
            ImageDraw.Draw(im).text((strike // 2, strike // 2), s, font=f, embedded_color=True)
            box = im.getbbox()
            if not box:
                break
            im = im.crop(box)
            h = int(size * 1.15)
            return im.resize((max(1, int(im.width * h / im.height)), h), Image.LANCZOS)
    return None


def bar(text, width=1080):
    runs = []
    for c in text.strip():
        e = is_emoji(c)
        if runs and runs[-1][0] == e:
            runs[-1][1] += c
        else:
            runs.append([e, c])
    size = int(width * 0.044)
    while True:
        f = font('Inter.ttf', size, 700)
        parts = [(emoji_tile(r, size) if e else None, r) for e, r in runs]
        parts = [(t, r) for t, r in parts if t is not None or not is_emoji(r[0])]
        widths = [t.width + size * 0.2 if t is not None else f.getlength(r) for t, r in parts]
        if sum(widths) <= width * 0.92 or size < 22:
            break
        size = int(size * 0.93)
    h = int(width * 0.044 * 2.7)
    img = Image.new('RGB', (width, h), (255, 255, 255))
    d = ImageDraw.Draw(img)
    x = (width - sum(widths)) / 2
    for (t, r), w in zip(parts, widths):
        if t is not None:
            img.paste(t, (int(x + size * 0.1), int((h - t.height) / 2)), t)
        else:
            d.text((x, (h - size * 1.22) / 2), r, font=f, fill=(0, 0, 0))
        x += w
    return np.asarray(img).astype(np.float32)[..., ::-1].copy(), np.ones((h, width), np.float32)


def watermark(path, width=1080, rel_w=0.20, opacity=0.62):
    im = Image.open(path).convert('RGBA')
    box = im.getchannel('A').getbbox()
    if box:
        im = im.crop(box)
    w = int(width * rel_w)
    k = width / 1080
    im = im.resize((w, max(1, int(im.height * w / im.width))), Image.LANCZOS)
    pad = int(40 * k)
    box = Image.new('RGBA', (im.width + pad * 2, im.height + pad * 2), (0, 0, 0, 0))
    box.paste(im, (pad, pad))
    a = np.asarray(box).astype(np.float32)
    alpha = a[..., 3] / 255 * opacity
    sh = np.asarray(box.getchannel('A').filter(ImageFilter.GaussianBlur(5 * k))).astype(np.float32) / 255 * 0.25
    wide = np.asarray(box.getchannel('A').filter(ImageFilter.GaussianBlur(13 * k))).astype(np.float32) / 255
    return (a[..., :3] * alpha[..., None])[..., ::-1].copy(), np.clip(alpha + sh * (1 - alpha), 0, 1), np.clip(wide * 4.0, 0, 1)


def put(frame, sprite, cx, cy, alpha=1.0, scale=1.0, dim=0.0):
    add, occ = sprite[0], sprite[1]
    if dim > 0.01 and len(sprite) > 2:
        occ = np.clip(occ + sprite[2] * dim * (1 - occ), 0, 1)
    blend(frame, add, occ, cx, cy, alpha, scale)
