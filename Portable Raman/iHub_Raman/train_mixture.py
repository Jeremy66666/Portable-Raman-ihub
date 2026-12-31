"""Reproduce the Six20 release from only the 15 frozen pure grids. Never replaces a deployed model."""
from pathlib import Path
import argparse
import hashlib
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from raman import ml_mixture as mix, machine_learning as ml, ml_pure as pure, ml_v2
import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks


def library(base):
    data, trace, seen = [], [], set()
    for i, label in enumerate(pure.LABELS):
        groups = []
        for sid in pure.TRAINING_GRIDS[i::3]:
            fr = ml.read_frames(base / "Data_Base" / label, sid, v2=True)
            if not fr["calibrated"] or len(fr["points"]) != 400:
                raise ValueError(sid)
            rows = []
            source = hashlib.sha256(np.asarray(fr["shift_cm_1"], "<f8").tobytes())
            for raw, dark, meta in ml.paired_points(fr):
                key = hashlib.sha256(np.asarray(raw, "<f8").tobytes()).digest()
                if key in seen or meta["power"] != "HIGH" or meta["integration_ms"] != 300:
                    raise ValueError("Duplicate or incompatible training point")
                seen.add(key)
                source.update(key)
                source.update(np.asarray(dark, "<f8").tobytes())
                row, error = ml_v2.correct(raw, dark)
                if error or row is None:
                    raise ValueError(f"{sid} failed quality control")
                rows.append(row)
            groups.append(ml_v2.align(rows, fr["shift_cm_1"]).astype(float))
            trace.append(dict(scan=sid, inputs_sha256=source.hexdigest()))
        data.append(groups)
    return np.array(data), trace


def find_centers(train):
    med = np.median(train, axis=1)
    out = []
    for i, ref in enumerate(mix.ANCHORS):
        p, props = find_peaks(gaussian_filter1d(med[int(i >= 4)], 1.), prominence=1.)
        choices = np.flatnonzero(abs(mix.GRID[p] - ref) <= 12)
        if not len(choices):
            raise ValueError(f"Missing pure band at {ref}")
        best = choices[np.argmax(props["prominences"][choices])]
        out.append(float(mix.GRID[p[best]]))
    return out


def detector(f, signature, requested):
    cov = (np.cov(f[1-requested], rowvar=False) + np.cov(f[2], rowvar=False)) * .5
    cov = .9*cov + .1*np.trace(cov)/len(cov)*np.eye(len(cov))
    part = np.linalg.solve(cov, signature)
    return part @ np.linalg.solve(signature.T @ part, np.eye(signature.shape[1])[:, 0])


def fit(data):
    train = data.reshape(3, -1, len(mix.GRID))
    centers = find_centers(train)
    windows, profiles = zip(*(mix.scores_input(x, centers) for x in train))
    wmed = np.median(windows, axis=1)
    pmed = np.median(profiles, axis=1)
    bins = mix.mask(centers)
    wf, pf = [], []
    for i in (0, 1):
        w = np.stack([wmed[i]-wmed[2], wmed[1-i]-wmed[2]], axis=1)
        wf.append(detector(windows, w, i))
        # Null the opposite dye and shifted replicas at +/-2 and +/-4 cm^-1.
        p = np.stack([pmed[i]-pmed[2]] +
                     [np.roll(pmed[1-i]-pmed[2], j) for j in range(-2, 3)], axis=1)
        pf.append(detector([x[:, bins] for x in profiles], p[bins], i))
    return dict(centers=centers, window_zero=wmed[2].tolist(), window_weights=np.column_stack(wf).tolist(),
                shape_zero=pmed[2,bins].tolist(), shape_weights=np.column_stack(pf).tolist())


def train(data, trace):
    held = []
    for k in range(5):
        model = fit(np.delete(data, k, axis=1))
        held.append(np.array([mix.scores(x, model) for x in data[:, k]]))
    # [class, grid, method, point, dye]. Pool each non-target class across held-out groups.
    scores = np.stack(held, axis=1)
    final = fit(data)
    for method, field, q in [(0, "window_cut", .99), (1, "shape_cut", .995)]:
        final[field] = [float(max(np.quantile(scores[cls,:,method,:,i], q) for cls in (1-i, 2)))
                        for i in (0, 1)]
    final.update(version=mix.VERSION, n_train=6000, library=trace, grid=mix.GRID.tolist(),
                 profile_half_width_cm=20, input_power="HIGH", integration_ms=300,
                 score_order=["R6G","MB"], calibration="five held-out groups, pooled per negative class")
    return final


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path, required=True, help="New candidate JSON file")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new candidate file")
    final = train(*library(args.root))
    payload = (json.dumps(final, sort_keys=True, allow_nan=False, indent=2) + "\n").encode()
    with args.out.open("xb") as out:
        out.write(payload)
    print(final["centers"], final["window_cut"], final["shape_cut"], hashlib.sha256(payload).hexdigest())

