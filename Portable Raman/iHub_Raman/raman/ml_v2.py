"""Opt-in CPU worker. V2 starts from a session's already calibrated detector axis."""
import hashlib
import io
import json
from pathlib import Path
import sys

import numpy as np

if __package__:
    from . import ml_infer
else:  # Isolated worker (-I) has no application directories on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ml_infer

VERSION = "pca_svm_v2.1"
MODEL_SHA256 = "c09256b8e3c781b6793af6d1cd1bdcc51a1565a69d1e937d9bb88e0b45ad20c7"
TARGETS = ("r6g", "methylene_blue", "adenine")
GRID = np.arange(330., 3201., 2.)
CENTERS = (612, 774, 1360, 1510, 450, 770, 1395, 1625, 730, 1330, 1460)
THRESHOLD = 0.50


def axis_array(values):
    axis = np.asarray(values)
    if (axis.shape != (2048,) or axis.dtype.kind not in "fiu" or not np.isfinite(axis).all()
            or not (np.diff(axis.astype(float)) > 0).all()
            or axis[90] > GRID[0] or axis[-1] < GRID[-1]):
        raise ValueError("Need 2048 increasing shifts covering 330–3200 cm^-1 after cropping")
    return axis.astype(float)


def correct(raw, dark):
    """Paired detector counts, before dark removal. Keep pixel-domain baseline for parity."""
    values = np.asarray([raw, dark])
    if (values.shape != (2, 2048) or values.dtype.kind not in "fiu"
            or not np.isfinite(values).all() or values.min() < 0 or values.max() > 65535):
        return None, "invalid raw or dark frame"
    if values.max() >= 65535:
        return None, "ADC saturation"
    signal, reason = ml_infer.preprocess((values[0].astype(float) - values[1]).tolist())
    return (None, reason) if signal is None else (signal.astype(np.float32), "")


def align(rows, axis):
    """Figure 4 rows enter here, after dark/baseline. Do not subtract again."""
    rows = np.asarray(rows)
    if rows.ndim != 2 or rows.shape[1] != 1958 or not np.isfinite(rows).all():
        raise ValueError("Invalid baseline-corrected spectra")
    cropped = axis_array(axis)[90:]
    return np.array([np.interp(GRID, cropped, r) for r in rows], dtype=np.float32)


def peak_features(x):
    """Define windows and adjacent background in cm^-1, never detector fractions."""
    columns = []
    for center in CENTERS:
        distance = np.abs(GRID - center)
        peak = x[:, distance <= 30]
        background = x[:, (distance > 30) & (distance <= 90)]
        columns.extend((peak.max(1), np.trapezoid(peak, dx=2., axis=1),
                        peak.mean(1) - background.mean(1)))
    columns.extend((x.max(1), x.std(1), (x > 0.3).sum(1),
                    np.percentile(x, 95, axis=1) - np.percentile(x, 5, axis=1)))
    return np.column_stack(columns).astype(np.float32)


def project(x, bundle, peaks=peak_features):
    scaled = bundle["scaler"].transform(x)
    pca = bundle["pca"]
    pc = pca.transform(scaled)
    errors = np.linalg.norm(scaled - pca.inverse_transform(pc), axis=1)
    columns = [pc, peaks(x)]
    if "projection" in bundle:
        # Four least-squares coordinates in the training-only pure reference basis.
        # Features for SVM, not estimates of chemical concentrations.
        columns.append(x @ bundle["projection"])
    return np.column_stack(columns), errors


def score(x, bundle, peaks=peak_features):
    features, errors = project(x, bundle, peaks)
    transformed = bundle["feature_scaler"].transform(features)
    scores = np.column_stack([model.predict_proba(transformed)[:, 1] for model in bundle["models"]])
    return scores, errors


def unit_shapes(x):
    centered = x - x.mean(axis=1, keepdims=True)
    return centered / np.maximum(np.linalg.norm(centered, axis=1, keepdims=True), 1e-12)


def similarity(x, bundle):
    return (unit_shapes(x) @ bundle["references"].T).max(1)


def quality(x, errors, bundle):
    reasons = []
    for corr, err in zip(similarity(x, bundle), errors, strict=True):
        if not np.isfinite(corr) or corr < bundle["min_similarity"]:
            reasons.append(f"spectral shape outside training range (r={corr:.3f}, min={bundle['min_similarity']:.3f})")
        elif not np.isfinite(err) or err > bundle["recon_limit"]:
            reasons.append(f"high PCA reconstruction error ({err:.2f})")
        else:
            reasons.append("")
    return reasons


def load_model():
    import joblib

    data = (ml_infer.MODELS / "pca_svm_v2_1" / "model.joblib").read_bytes()
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ValueError("V2 model checksum mismatch")
    bundle = joblib.load(io.BytesIO(data))
    if (bundle["version"] != VERSION or bundle["targets"] != TARGETS
            or bundle["threshold"] != THRESHOLD or not np.array_equal(bundle["grid"], GRID)):
        raise ValueError("Incompatible V2 model")
    return bundle


def infer(payload):
    axis = axis_array(payload["shift_cm_1"])
    model = load_model()
    results, rows, indices = [], [], []
    for raw in payload["points"]:
        row, reason = correct(raw, payload["dark"])
        if row is not None:
            indices.append(len(results))
            rows.append(row)
        results.append(dict(scores=None, reason=reason))
    if rows:
        x = align(rows, axis)
        scores, errors = score(x, model)
        for i, probs, reason in zip(indices, scores, quality(x, errors, model), strict=True):
            if reason:
                results[i]["reason"] = reason
            else:
                results[i]["scores"] = probs.tolist()
    return {"version": VERSION, "threshold": THRESHOLD, "rows": results}


if __name__ == "__main__":
    print(json.dumps(infer(json.load(sys.stdin)), allow_nan=False))
