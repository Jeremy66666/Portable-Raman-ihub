"""CPU-only High 300 ms inference. The process receives spectra, never database paths."""
import hashlib
import io
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from raman import ml_v2 as v2, neural_v2_models as networks
from raman.ml_pure import LABELS, MODELS, VERSION
import joblib
import numpy as np
import torch

FOLDER = v2.ml_infer.MODELS / "pure_300ms_20261227"
MANIFEST = "d950e5d1bdc48c83102ef2fd96fc6bcc26f9217517f010d14b74bcdf649eb2c1"


def verified(name, digest):
    data = (FOLDER / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Incorrect pure model checksum")
    return io.BytesIO(data)


def load_models(names):
    doc = json.load(verified("manifest.json", MANIFEST))
    if (doc["version"] != VERSION or tuple(doc["labels"]) != LABELS or
            doc["training_points"] != 1200 or doc["grid_cm_1"] != [330, 3200, 2]
            or doc["normalization"] != "per-spectrum minmax"):
        raise ValueError("Incompatible model release")
    hashes = doc["sha256"]
    # The shared review gate uses PCA even when only a neural model was requested.
    pack = joblib.load(verified("pca_svm.joblib", hashes["pca_svm.joblib"]))
    if (pack["version"] != VERSION or tuple(pack["labels"]) != LABELS
            or not np.array_equal(pack["grid"], v2.GRID)
            or not np.array_equal(pack["classifier"].classes_, np.arange(len(LABELS)))):
        raise ValueError("Incompatible PCA-SVM bundle")
    nets = {}
    for name in names:
        if name == "pca_svm":
            continue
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
    pack, nets = load_models(names)
    results, usable, indices = [], [], []
    for batch in batches:
        axis = v2.axis_array(batch["shift_cm_1"])
        for raw in batch["points"]:
            signal, reason = v2.correct(raw, batch["dark"])
            if signal is not None:
                aligned = v2.align([signal], axis)[0]
                if np.ptp(aligned) > 1e-12:
                    indices.append(len(results))
                    usable.append(aligned)
                else:
                    reason = "flat aligned spectrum"
            results.append(dict(reason=reason, labels={}))
    if usable:
        x = networks.normalize(usable, "minmax", None)
        features, errors = v2.project(x, pack)
        reasons = v2.quality(x, errors, pack)
        raw_predictions = {}
        if "pca_svm" in names:
            raw_predictions["pca_svm"] = pack["classifier"].predict(pack["feature_scaler"].transform(features))
        for name, net in nets.items():
            logits = torch.cat([net(batch) for batch in torch.from_numpy(x).split(64)])
            if logits.shape != (len(x), len(LABELS)) or not torch.isfinite(logits).all():
                raise ValueError("Invalid network output")
            raw_predictions[name] = logits.argmax(1).numpy()
        for i, j in enumerate(indices):
            labels = {k: LABELS[int(y[i])] for k, y in raw_predictions.items()}
            results[j] = dict(reason=reasons[i], labels=labels)
    return dict(version=VERSION, rows=results)


if __name__ == "__main__":
    torch.set_num_threads(2)
    json.dump(infer(sys.argv[1], json.load(sys.stdin)), sys.stdout, allow_nan=False)
