"""Dropcut music: picks the song fragment and builds the cut grid (units) around the drop."""
import numpy as np


def level(an, t0, t1):
    v, step = np.array(an['rms']['v']), an['rms']['step']
    seg = v[int(max(0, t0) / step):max(int(max(0, t0) / step) + 1, int(t1 / step))]
    return float(seg.mean()) if len(seg) else 0.0


def edit_fragment(an, intro_s, body_s):
    beats = np.array(an['beats'])
    strength = np.array(an.get('beat_strength') or np.ones(len(beats)))
    if len(beats) < 24:
        return None
    period = float(np.median(np.diff(beats)))
    k = 2 if period < 0.47 else 1
    unit = period * k
    best = None
    for d in an.get('drops', []):
        near = np.where((beats > d['t'] - 0.8) & (beats < d['t'] + 0.55))[0]
        if not len(near):
            continue
        di = int(near[np.argmax(strength[near])])
        intro_u = int(round(intro_s / unit))
        intro_u = intro_u // 4 * 4 if intro_u >= 4 else intro_u
        while intro_u > 0 and di - intro_u * k < 0:
            intro_u -= 4 if intro_u > 4 else 1
        intro_u = max(0, intro_u)
        body_u = max(8, int(round(body_s / unit / 8)) * 8)
        while body_u > 8 and di + body_u * k >= len(beats) - 1:
            body_u -= 4
        if di + body_u * k >= len(beats):
            continue
        t_drop, t_end = float(beats[di]), float(beats[di + body_u * k])
        before, after = level(an, t_drop - 3, t_drop), level(an, t_drop, t_drop + 3)
        hold = level(an, t_drop, t_end) / (after + 1e-6)
        score = d['gain'] * min(1.0, hold + 0.15) * (1.0 if intro_u * unit >= intro_s * 0.6 else 0.6) + 0.1 * (after - before)
        if best is None or score > best['score'] + 0.03:
            idx = [di + (u - intro_u) * k for u in range(intro_u + body_u + 1)]
            start = float(beats[idx[0]])
            best = {'score': round(float(score), 3), 'start': round(start, 4), 'unit': round(unit, 4), 'bpm': round(60 / period, 1),
                    'times': [round(float(beats[i]) - start, 4) for i in idx], 'drop_unit': intro_u,
                    'strong': [u for u in range(intro_u + body_u) if (u - intro_u) % 4 == 0], 'gain': d['gain'],
                    'drop_time': round(t_drop, 3)}
    return best


def film_fragment(an, total_s):
    beats = np.array(an['beats'])
    if len(beats) < 16:
        return None
    period = float(np.median(np.diff(beats)))
    k = 2 if period < 0.40 else 1
    unit = period * k
    phase = an.get('downbeat_phase', 0)
    n = int(round(total_s / unit))
    drops = [d['t'] for d in an.get('drops', [])]
    best = None
    for i in range(phase, len(beats) - n * k - 1, 4):
        s = float(beats[i])
        score = level(an, s, s + total_s) + (0.2 if any(abs(s - d) < 0.6 for d in drops) else 0) - 0.0005 * s
        if best is None or score > best[0]:
            best = (score, i)
    if best is None:
        return None
    i = best[1]
    idx = [i + u * k for u in range(n + 1)]
    start = float(beats[i])
    return {'score': round(best[0], 3), 'start': round(start, 4), 'unit': round(unit, 4), 'bpm': round(60 / period, 1),
            'times': [round(float(beats[j]) - start, 4) for j in idx], 'drop_unit': -1,
            'strong': [u for u in range(n) if u % 4 == 0], 'gain': 0, 'drop_time': -1}


def silent_grid(total_s, unit=0.5):
    n = int(round(total_s / unit))
    return {'score': 0, 'start': 0.0, 'unit': unit, 'bpm': 0, 'times': [round(u * unit, 4) for u in range(n + 1)], 'drop_unit': -1,
            'strong': [u for u in range(n) if u % 4 == 0], 'gain': 0, 'drop_time': -1}


def unit_time(grid, u):
    times = grid['times']
    u = min(max(u, 0.0), len(times) - 1)
    i = min(int(u), len(times) - 2)
    return times[i] + (times[i + 1] - times[i]) * (u - i)
