"""Three-class literature controls. The old mixture checkpoints never enter this worker."""
import hashlib
import io
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import joblib
import numpy as np
import torch
from raman import baseline_models, ml_v2, neural_v2_models
from raman.ml_pure import LABELS
from raman.ml_control_release import MODEL_FOLDER, RELEASE_HASH, VERSION

FILES = {"pca_svm": "pca_svm.joblib", "deepcnn": "deepcnn.pt", "ramanformer": "ramanformer.pt"}


def verified(path, expected):
    data = path.read_bytes()
    if path.resolve() != path or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Unexpected pure baseline model file.")
    return io.BytesIO(data)


@torch.inference_mode()
def classify(name, x, folder=MODEL_FOLDER, expected=RELEASE_HASH, n=6000):
    spec = json.load(verified(folder / "manifest.json", expected))
    if (spec["version"] != VERSION or tuple(spec["labels"]) != LABELS or spec["training_points"] != n
            or spec["grid_cm_1"] != [330, 3200, 2] or spec["normalization"] != "per-spectrum minmax"):
        raise ValueError("Incompatible pure baseline checkpoint.")
    file = FILES[name]
    stream = verified(folder / file, spec["sha256"][file])
    if name == "pca_svm":
        clf = joblib.load(stream)
        if not np.array_equal(clf.classes_, np.arange(3)):
            raise ValueError("Unexpected SVM class order.")
        return clf.predict(x)
    kind = {"deepcnn": "baseline_cnn", "ramanformer": "baseline_ramanformer"}[name]
    ck = torch.load(stream, weights_only=True, map_location="cpu")
    net = baseline_models.network(kind)
    net.load_state_dict(ck["model"], strict=True)
    net.eval()
    data = baseline_models.inputs(kind, x, ck["mean"].numpy(), ck["scale"].numpy())
    logits = torch.cat([net(batch) for batch in data.split(128)])
    if logits.shape != (len(x), len(LABELS)) or not torch.isfinite(logits).all():
        raise ValueError("Invalid control logits.")
    return logits.argmax(1).numpy()


def infer(name, batches):
    rows, valid, indices = [], [], []
    for batch in batches:
        axis = ml_v2.axis_array(batch["shift_cm_1"])
        for raw in batch["points"]:
            a, reason = ml_v2.correct(raw, batch["dark"])
            if a is not None:
                z = ml_v2.align([a], axis)[0]
                if np.ptp(z) > 1e-12:
                    indices.append(len(rows))
                    valid.append(z)
                else:
                    reason = "flat aligned spectrum"
            rows.append(dict(reason=reason or "", label=""))
    if valid:
        x = neural_v2_models.normalize(np.asarray(valid), "minmax", None)
        predictions = classify(name, x)
        for i, label in zip(indices, predictions, strict=True):
            rows[i]["label"] = LABELS[int(label)]
    return dict(version=VERSION, rows=rows)


if __name__ == "__main__":
    torch.set_num_threads(3)
    json.dump(infer(sys.argv[1], json.load(sys.stdin)), sys.stdout, allow_nan=False)
