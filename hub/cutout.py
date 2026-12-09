"""Cut the subject out of a photo: everything that isn't the subject becomes blank paper.

The engine is U²-Net (Qin et al., "U²-Net: Going Deeper with Nested U-Structure for Salient Object
Detection", Pattern Recognition 2020), a salient-object model: it finds the thing a photo is *of*.
Its code and trained weights are Apache-2.0 (github.com/xuebinqin/U-2-Net); the ONNX copy of the
weights fetched here is the one the rembg project (MIT) publishes. It runs in OpenCV's own DNN
module, so there is no new Python dependency: the only extra is the 176 MB weights file, downloaded
once on first use into the hub's data folder and checked against its SHA-256.

    python -m hub.cutout fetch          download the weights now (rather than on the first job)
    python -m hub.cutout photo.jpg      write photo.cutout.png next to it, to see what it keeps
"""
import hashlib
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

import cv2
import numpy as np

from .config import DATA_DIR

MODEL = dict(
    name="u2net.onnx",
    url="https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx",
    sha256="8d10d2f3bb75ae3b6d527c77944fc5e7dcd94b29809d47a739a7a728a912b491",
    size=320,                                 # the square it looks at
)
MODEL_DIR = Path(os.environ.get("POLARPLOT_MODELS", DATA_DIR / "models"))
MEAN = np.array([0.485, 0.456, 0.406], np.float32)   # ImageNet, which its encoder was trained on
STD = np.array([0.229, 0.224, 0.225], np.float32)

_net = None


def model_path(fetch=True):
    """Where the weights are, downloading (and checking) them first if they aren't there yet."""
    f = MODEL_DIR / MODEL["name"]
    if f.exists() or not fetch:
        return f
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(dir=MODEL_DIR, suffix=".part")
    try:
        with urllib.request.urlopen(MODEL["url"], timeout=60) as r, os.fdopen(fd, "wb") as out:
            while chunk := r.read(1 << 20):
                h.update(chunk)
                out.write(chunk)
        if h.hexdigest() != MODEL["sha256"]:
            raise RuntimeError("the cut-out model downloaded wrongly (checksum doesn't match); try again")
        os.replace(tmp, f)
    except OSError as e:
        raise RuntimeError(f"couldn't download the cut-out model ({e}); is the hub online?") from e
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return f


def _model():
    global _net
    if _net is None:
        _net = cv2.dnn.readNetFromONNX(str(model_path()))
    return _net


def subject_mask(img):
    """uint8 BGR (or grey) picture -> float32 map of the same size, 1 on the subject and 0 off it,
    with soft edges."""
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    h, w = img.shape[:2]
    n = MODEL["size"]
    x = cv2.resize(img, (n, n), interpolation=cv2.INTER_AREA)[:, :, ::-1].astype(np.float32)
    x = (x / max(1.0, float(x.max())) - MEAN) / STD
    net = _model()
    net.setInput(np.ascontiguousarray(x.transpose(2, 0, 1)[None]))
    out = net.forward()[0, 0]                 # the first output is the finest, already 0..1
    lo, hi = float(out.min()), float(out.max())
    out = (out - lo) / max(hi - lo, 1e-6)
    return np.clip(cv2.resize(out, (w, h), interpolation=cv2.INTER_LINEAR), 0.0, 1.0)


def cached_mask(image_path, img):
    """subject_mask, kept as a PNG next to the picture: the model takes a second or two, and a job
    is regenerated every time a setting changes. Remade if the picture is newer than the mask."""
    p = Path(image_path)
    f = p.with_name(p.stem + ".subject.png")
    if f.exists() and f.stat().st_mtime >= p.stat().st_mtime:
        m = cv2.imread(str(f), cv2.IMREAD_GRAYSCALE)
        if m is not None and m.shape[:2] == img.shape[:2]:
            return m.astype(np.float32) / 255.0
    m = subject_mask(img)
    cv2.imwrite(str(f), (m * 255).round().astype(np.uint8))
    return m


def on_paper(img, mask):
    """The picture with everything off the subject faded to white paper."""
    a = mask[:, :, None] if img.ndim == 3 else mask
    return (img.astype(np.float32) * a + 255.0 * (1 - a)).round().astype(np.uint8)


if __name__ == "__main__":
    if sys.argv[1:] == ["fetch"]:
        print(model_path())
    elif len(sys.argv) == 2:
        src = cv2.imread(sys.argv[1], cv2.IMREAD_COLOR)
        if src is None:
            sys.exit(f"couldn't read {sys.argv[1]}")
        out = Path(sys.argv[1]).with_suffix(".cutout.png")
        cv2.imwrite(str(out), on_paper(src, subject_mask(src)))
        print(out)
    else:
        sys.exit(__doc__)
