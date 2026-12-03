"""Dropcut faces: finds the largest face in a frame with OpenCV's YuNet detector (model from opencv_zoo, MIT)."""
from pathlib import Path

import cv2

MODEL = str(Path(__file__).parent / 'models' / 'face_detection_yunet_2023mar.onnx')
_det = {}


def largest(bgr, score=0.72, upscale=2):
    if upscale != 1:
        bgr = cv2.resize(bgr, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)
    h, w = bgr.shape[:2]
    if 'd' not in _det:
        _det['d'] = cv2.FaceDetectorYN.create(MODEL, '', (w, h), score, 0.3, 20)
    d = _det['d']
    d.setInputSize((w, h))
    d.setScoreThreshold(score)
    _, found = d.detect(bgr)
    if found is None or len(found) == 0:
        return None
    x, y, fw, fh = [float(v) for v in max(found, key=lambda f: f[2] * f[3])[:4]]
    return {'x': (x + fw / 2) / w, 'y': (y + fh / 2) / h, 'w': fw / w, 'h': fh / h}
