"""Dropcut audio analysis: tempo, beats, downbeats, hits, energy and section structure (numpy + scipy)."""
import json
import subprocess
from pathlib import Path

import numpy as np
from scipy.signal import butter, find_peaks, sosfilt, stft

SR = 22050
HOP = 256
FPS = SR / HOP


def load(path, sr=SR):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-ac', '1', '-ar', str(sr), '-f', 'f32le', '-'],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def onset_envelope(y, band=None):
    if band:
        kind = 'bandpass' if isinstance(band, (list, tuple)) else 'lowpass'
        y = sosfilt(butter(4, band, btype=kind, fs=SR, output='sos'), y)
    _, _, Z = stft(y, fs=SR, nperseg=2048, noverlap=2048 - HOP, boundary=None, padded=False)
    S = np.log1p(100 * np.abs(Z))
    flux = np.concatenate([[0], np.maximum(0, np.diff(S, axis=1)).sum(axis=0)])
    k = int(FPS * 0.5)
    env = np.maximum(0, flux - np.convolve(flux, np.ones(k) / k, mode='same'))
    return env / (env.max() + 1e-9)


def tempo(env, lo=70, hi=180):
    ac = np.correlate(env, env, mode='full')[len(env) - 1:]
    lags = np.arange(len(ac))
    bpm = 60 * FPS / np.maximum(lags, 1)
    mask = (bpm >= lo) & (bpm <= hi)
    w = np.exp(-0.5 * (np.log2(np.maximum(bpm, 1) / 115) / 0.9) ** 2)
    score = ac * w * mask
    lag = int(np.argmax(score))
    if 1 <= lag < len(ac) - 1:
        a, b, c = score[lag - 1:lag + 2]
        lag = lag + 0.5 * (a - c) / (a - 2 * b + c + 1e-12)
    return 60 * FPS / lag, lag


def track_beats(env, period, tightness=400):
    n = len(env)
    score = env.copy()
    back = np.full(n, -1)
    lo, hi = int(round(period * 0.5)), int(round(period * 2))
    if n <= hi + 2:
        return np.array([])
    offs = np.arange(-hi, -lo + 1)
    penalty = -tightness * (np.log(-offs / period)) ** 2
    for i in range(hi, n):
        cand = score[i + offs] + penalty
        j = int(np.argmax(cand))
        score[i] = env[i] + cand[j]
        back[i] = i + offs[j]
    i = int(np.argmax(score[-hi:])) + n - hi
    beats = []
    while i >= 0:
        beats.append(i)
        i = back[i]
    return np.array(beats[::-1]) / FPS


def downbeat_phase(beats, low_env):
    idx = np.clip((beats * FPS).astype(int), 0, len(low_env) - 1)
    strength = np.array([low_env[max(0, i - 2):i + 3].max() for i in idx])
    scores = [float(strength[p::4].mean()) if len(strength[p::4]) else 0.0 for p in range(4)]
    return int(np.argmax(scores)), scores, strength


def rms_curve(y, win_s=0.25):
    w = int(SR * win_s)
    n = len(y) // w
    r = np.sqrt((y[:n * w].reshape(n, w) ** 2).mean(axis=1))
    return r / (r.max() + 1e-9), win_s


def band_energy(y, band, win_s=0.25):
    kind = 'bandpass' if isinstance(band, (list, tuple)) else 'lowpass'
    z = sosfilt(butter(4, band, btype=kind, fs=SR, output='sos'), y)
    return rms_curve(z, win_s)[0]


def hits(env, k=2.2):
    w = int(FPS * 2)
    local = np.convolve(env, np.ones(w) / w, mode='same')
    peaks, _ = find_peaks(env, height=local * k + 0.08, distance=int(FPS * 0.12))
    return [{'t': round(float(p / FPS), 4), 's': round(float(env[p]), 3)} for p in peaks]


def find_drops(rms, bass, step, min_gap=6.0):
    n = len(rms)
    look = max(2, int(2.0 / step))
    out = []
    for i in range(look, n - look):
        before = 0.6 * rms[i - look:i].mean() + 0.4 * bass[i - look:i].mean()
        after = 0.6 * rms[i:i + look].mean() + 0.4 * bass[i:i + look].mean()
        out.append((after - before, i))
    out.sort(reverse=True)
    picked = []
    for gain, i in out:
        if gain < 0.12:
            break
        t = i * step
        if all(abs(t - p['t']) > min_gap for p in picked):
            picked.append({'t': round(t, 3), 'gain': round(float(gain), 3)})
        if len(picked) >= 6:
            break
    return sorted(picked, key=lambda d: d['t'])


def analyse(path, write=True):
    path = Path(path)
    y = load(path)
    env = onset_envelope(y)
    low = onset_envelope(y, band=150)
    bpm, lag = tempo(env)
    beats = track_beats(env, lag)
    beats = beats[beats > 0.05]
    phase, pscores, strength = downbeat_phase(beats, low) if len(beats) else (0, [0, 0, 0, 0], np.array([]))
    rms, step = rms_curve(y)
    bass = band_energy(y, 150)
    out = {
        'file': path.name, 'duration': round(len(y) / SR, 3), 'bpm': round(float(bpm), 2),
        'beats': np.round(beats, 4).tolist(), 'beat_strength': np.round(strength, 3).tolist(),
        'downbeat_phase': phase, 'downbeats': np.round(beats[phase::4], 4).tolist(),
        'hits': hits(env), 'rms': {'step': step, 'v': np.round(rms, 3).tolist()},
        'bass': {'step': step, 'v': np.round(bass, 3).tolist()},
        'drops': find_drops(rms, bass, step),
    }
    if write:
        path.with_suffix('.analysis.json').write_text(json.dumps(out))
    return out


if __name__ == '__main__':
    import sys
    for p in sys.argv[1:]:
        a = analyse(p)
        print(f"{a['file']}: {a['duration']:.1f}s {a['bpm']:.1f} bpm {len(a['beats'])} beats drops {[d['t'] for d in a['drops']]}")
