"""Frozen pure-library screen for simultaneous R6G and MB. No acquisition or training at inference."""
import hashlib
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raman import ml_v2
import numpy as np
from scipy.ndimage import gaussian_filter1d

VERSION = "six20-pooled-v1"
MANIFEST = "011a1fa696ef9a7d6bc5221e0043322c82804740efe0ccbfb8a17dbb011bd61a"
FILE = ml_v2.ml_infer.MODELS / "mixture_six20_v1" / "model.json"
GRID = ml_v2.GRID
ANCHORS = (612, 1361, 1509, 1649, 1395, 1624)


def scores_input(x, centers):
    """Input is the V2 aligned, baseline-corrected spectrum before normalization."""
    diff = np.diff(x[:, (GRID >= 1000) & (GRID <= 1800)], axis=1)
    noise = np.median(abs(diff - np.median(diff, axis=1, keepdims=True)), axis=1) / .95387
    noise = noise.clip(min=1.)[:, None]
    contrasts = []
    for c in centers:
        d = abs(GRID - c)
        contrasts.append(x[:, d <= 5].mean(1) - x[:, (d >= 16) & (d <= 24)].mean(1))
    profile = (x - gaussian_filter1d(x, 10., axis=1)) / noise
    return np.stack(contrasts, axis=1) / noise, profile


def mask(centers):
    return (abs(np.asarray(centers)[:, None] - GRID).min(0) <= 20)


def load(path=FILE, digest=MANIFEST):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Mixture checkpoint checksum mismatch")
    model = json.loads(raw)
    if (model["version"] != VERSION or model["n_train"] != 6000 or
            model["grid"] != GRID.tolist() or len(model["centers"]) != 6):
        raise ValueError("Incompatible mixture release")
    return model


def scores(x, model):
    x = np.asarray(x, dtype=float)
    if x.ndim != 2 or x.shape[1] != len(GRID) or not np.isfinite(x).all():
        raise ValueError("Invalid aligned spectra")
    features, profile = scores_input(x, model["centers"])
    a = (features - model["window_zero"]) @ np.asarray(model["window_weights"])
    b = (profile[:, mask(model["centers"])] - model["shape_zero"]) @ np.asarray(model["shape_weights"])
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError("Nonfinite mixture score")
    return a, b


def classify(x, model):
    a, b = scores(x, model)
    prelim = a > model["window_cut"]
    simultaneous = prelim.any(axis=1) & (b > model["shape_cut"]).all(axis=1)
    return [dict(both=bool(dual), window_both=bool(pre.all()),
                 window_R6G=float(u[0]), window_MB=float(u[1]),
                 shape_R6G=float(v[0]), shape_MB=float(v[1]))
            for dual, pre, u, v in zip(simultaneous, prelim, a, b, strict=True)]


def infer(batches):
    model = load()
    output, valid, indices = [], [], []
    for batch in batches:
        axis = ml_v2.axis_array(batch["shift_cm_1"])
        for raw in batch["points"]:
            sig, reason = ml_v2.correct(raw, batch["dark"])
            if sig is not None:
                aligned = ml_v2.align([sig], axis)[0]
                if np.ptp(aligned) > 1e-12:
                    indices.append(len(output))
                    valid.append(aligned)
                else:
                    reason = "flat aligned spectrum"
            output.append(dict(reason=reason or ""))
    if valid:
        for i, s in zip(indices, classify(valid, model), strict=True):
            output[i].update(s)
    return dict(version=VERSION, rows=output)


if __name__ == "__main__":
    if sys.argv[1:] != [VERSION]:
        raise SystemExit("Unsupported mixture worker request")
    json.dump(infer(json.load(sys.stdin)), sys.stdout, allow_nan=False)
