"""CPU-only High 300 ms inference. The process receives spectra, never database paths."""
import hashlib
import io
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raman import ml_v2 as v2, neural_v2_models as networks, ml_pure_qc as qc
from raman.ml_pure import LABELS, MODELS, TRAINING_POINTS, VERSION
import joblib
import numpy as np
import torch

FOLDER = v2.ml_infer.MODELS / "pure_300ms_v2_2_20261228"
MANIFEST = "89a87cc8a3ea0a23204f2621797ccc88c91e89a084889fc6190e039bab6ba482"


def verified(name, digest):
    data = (FOLDER / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Incorrect pure model checksum")
    return io.BytesIO(data)


def load_models():
    doc = json.load(verified("manifest.json", MANIFEST))
    if (VERSION != qc.VERSION or LABELS != qc.LABELS or MODELS != qc.MODELS
            or doc["version"] != VERSION or tuple(doc["labels"]) != LABELS or
            doc["training_points"] != TRAINING_POINTS or doc["grid_cm_1"] != [330, 3200, 2]
            or doc["normalization"] != "per-spectrum minmax"):
        raise ValueError("Incompatible model release")
    hashes = doc["sha256"]
    # A single-model endpoint still needs all three votes for joint screening.
    pack = joblib.load(verified("pca_svm.joblib", hashes["pca_svm.joblib"]))
    if (pack["version"] != VERSION or tuple(pack["labels"]) != LABELS
            or pack["water_qc"] != doc["water_qc"]
            or pack["min_similarity"] != doc["min_similarity"]
            or pack["recon_limit"] != doc["recon_limit"]
            or not np.array_equal(pack["grid"], v2.GRID)
            or not np.array_equal(pack["classifier"].classes_, np.arange(len(LABELS)))):
        raise ValueError("Incompatible PCA-SVM bundle")
    nets = {}
    for name in MODELS[1:]:
        file = name + ".pt"
        item = torch.load(verified(file, hashes[file]), weights_only=True, map_location="cpu")
        if item["version"] != VERSION or tuple(item["labels"]) != LABELS:
            raise ValueError("Incompatible neural labels")
        net = networks.build(name + "_v2")
        net.load_state_dict(item["state"], strict=True)
        nets[name] = net.eval()
    return pack, nets


@torch.inference_mode()
def infer(model, batches):
    if model not in (*MODELS, "pure_compare"):
        raise ValueError("Unknown classifier")
    names = MODELS if model == "pure_compare" else (model,)
    pack, nets = load_models()
    results, usable, continuum, indices, edges = [], [], [], [], []
    for batch in batches:
        axis = v2.axis_array(batch["shift_cm_1"])
        for raw in batch["points"]:
            signal, reason = v2.correct(raw, batch["dark"])
            if signal is not None:
                aligned = v2.align([signal], axis)[0]
                if np.ptp(aligned) > 1e-12:
                    # Preserve the paired count signal for QC before baseline removal.
                    paired = np.asarray(raw, dtype=float) - np.asarray(batch["dark"])
                    edges.append(qc.edge_contrast(paired, axis))
                    continuum.append(v2.align([paired[90:]], axis)[0])
                    indices.append(len(results))
                    usable.append(aligned)
                else:
                    reason = "flat aligned spectrum"
            results.append(dict(reason=reason, labels={}))
    if usable:
        obs = qc.observations(usable, continuum)
        x = networks.normalize(usable, "minmax", None)
        features, errors = v2.project(x, pack)
        vectors = pack["feature_scaler"].transform(features)
        raw_predictions = {"pca_svm": pack["classifier"].predict(vectors)}
        for name, net in nets.items():
            logits = torch.cat([net(batch) for batch in torch.from_numpy(x).split(64)])
            if logits.shape != (len(x), len(LABELS)) or not torch.isfinite(logits).all():
                raise ValueError("Invalid network output")
            raw_predictions[name] = logits.argmax(1).numpy()
        audit = qc.screen(x, obs, pack, raw_predictions, errors, edge_counts=edges,
                          report_individual=model == "pure_compare")
        for i, (j, decision) in enumerate(zip(indices, audit, strict=True)):
            labels = {k: LABELS[int(raw_predictions[k][i])] for k in names}
            review = decision["screening"]
            results[j] = dict(reason="" if review == "PASS" else review, labels=labels,
                              edge_contrast_counts=decision["edge_contrast_counts"],
                              broad_snr=decision["broad_snr"])
            if model == "pure_compare":
                results[j]["individual"] = decision["individual"]
    return dict(version=VERSION, qc_version=qc.QC_VERSION,
                edge_min_counts=qc.MIN_EDGE_COUNTS, rows=results)


if __name__ == "__main__":
    torch.set_num_threads(2)
    json.dump(infer(sys.argv[1], json.load(sys.stdin)), sys.stdout, allow_nan=False)
