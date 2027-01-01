"""Offline Campaign 05 controls. Receives only detector counts, paired darks and axes."""
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import torch
from raman import ml_v2 as v2, ml_pure_qc as qc, ml_multilabel as labels
from raman import ml_adapted as a, ml_adapted_svm as svm
from raman.ml_multilabel_worker import checked

FOLDER = v2.ml_infer.MODELS / "adapted_multilabel_v1"
PIN = "a470af9871ef885368408a109b448c5f7f48749fef98bd7863de45b6a1b76a8a"


def load_controls(folder=FOLDER, pin=PIN):
    spec = json.load(checked(folder/"manifest.json", pin))
    if (spec["version"] != a.VERSION or tuple(spec["order"]) != a.ORDER
            or tuple(spec["models"]) != a.KEYS or spec["source_points"] != 6000
            or spec["split_sha256"] != a.SPLIT_SHA or len(set(spec["source_grids"])) != 15
            or spec["measured_mixture_training_points"] != 0):
        raise ValueError("Unexpected multi-label control release")
    for module in (a, svm):
        path = Path(module.__file__)
        checked(path, spec["implementation"][path.name])
    hashes = spec["sha256"]
    with np.load(checked(folder/"pca_svm.npz", hashes["pca_svm.npz"]), allow_pickle=False) as f:
        models = {"pca_svm":dict(f)}
    for name in a.KEYS[1:]:
        filename = name+".pt"
        net = a.build(name)
        weights = torch.load(checked(folder/filename, hashes[filename]),
                             map_location="cpu", weights_only=True)
        net.load_state_dict(weights, strict=True)
        models[name] = net.eval()
    return models, spec["water"]


@torch.inference_mode()
def predict(models, paired, raw, aligned):
    scores = {"pca_svm":svm.scores(models["pca_svm"], svm.features(paired))}
    for name, data in (("deepcnn", raw), ("ramanformer", aligned)):
        x = torch.from_numpy(a.inputs(name, data))
        scores[name] = torch.cat([models[name](part) for part in x.split(128)]).numpy()
    if any(z.shape != (len(raw), 2) or not np.isfinite(z).all() for z in scores.values()):
        raise ValueError("Invalid control margins")
    return scores


def infer(batches, release=None):
    if not isinstance(batches, list) or not batches:
        raise ValueError("Expected a list of detector batches")
    models, gate = load_controls() if release is None else release
    rows, valid, stats, pairs, raw_rows, idx = [], [], [], [], [], []
    # Use V3 input exclusions before any model decision. The two branches
    # exchange neither features nor outputs, and fit their own water gates.
    for batch in batches:
        if set(batch) != {"shift_cm_1", "dark", "points"}:
            raise ValueError("Detector data only")
        axis = v2.axis_array(batch["shift_cm_1"])
        cleaned, paired, edges = [], [], []
        for raw in batch["points"]:
            signal, reason = v2.correct(raw, batch["dark"])
            if signal is not None:
                diff = np.asarray(raw, float)-batch["dark"]
                edge = qc.edge_contrast(diff, axis)
                center = (axis >= 330) & (axis < 620)
                if (edge is None or not np.isfinite(edge) or
                        (abs(edge) < qc.MIN_EDGE_COUNTS and np.median(abs(diff[center])) < 128.)):
                    reason = "dark-like detector response"
                else:
                    edges.append(edge)
                    cleaned.append(signal)
                    paired.append(diff[90:])
                    raw_rows.append(raw)
                    idx.append(len(rows))
            rows.append(dict(excluded=reason or "", calls={}))
        if cleaned:
            x, p = v2.align(cleaned, axis), v2.align(paired, axis)
            valid.append(x)
            pairs.append(p)
            stats.append(np.column_stack([qc.observations(x,p), edges]))
    if valid:
        obs = np.concatenate(stats)
        ok = np.isfinite(obs).all(1) & (obs[:,5] > 1.e-9) & (obs[:,0] > 1.e-9)
        for j, i in enumerate(idx):
            if not ok[j]:
                rows[i]["excluded"] = "invalid signal statistics"
        if ok.any():
            water = labels.blank_pass(obs[ok], gate)
            outputs = predict(models, np.concatenate(pairs)[ok],
                              np.asarray(raw_rows, np.float32)[ok], np.concatenate(valid)[ok])
            for name, scores in outputs.items():
                for i, (left, right), blank in zip(np.asarray(idx)[ok], scores, water, strict=True):
                    result = labels.identify(left > 0, right > 0, blank)
                    rows[i]["calls"][name] = dict(r6g=float(left), mb=float(right), result=result,
                        reason="no dye and failed water QC" if result == "Unknown" else "")
    for row in rows:
        if row["excluded"]:
            row["calls"] = {k:dict(r6g=None, mb=None, result="Unknown", reason=row["excluded"])
                            for k in a.KEYS}
    return dict(version=a.VERSION, rows=rows)


if __name__ == "__main__":
    if sys.argv[1:] != [a.VERSION]:
        raise SystemExit("Unexpected control version")
    torch.set_num_threads(3)
    json.dump(infer(json.load(sys.stdin)), sys.stdout, allow_nan=False)
