"""Run the frozen literature controls in the isolated ML environment."""
import hashlib
import io
import json
from pathlib import Path
import sys

import numpy as np

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raman import baseline_models as b
from raman import ml_v2 as v2

WEIGHTS = {
    "pca_svm.joblib": "2aa1c51220d5c688ccc2e1d1ff6015609115c3b505f9932c0d6539facebcccad",
    "deepcnn.pt": "e989cb0b3988c049800e4131a63a4d15eecfce1b378c38ddc63853cb1a2c81c3",
    "ramanformer.pt": "64cdc95f238683db21b156086f74c38e2bd3e94188555ff24b57efb40094db22",
}


def checkpoint(name):
    filename = b.FILES[name]
    data = (v2.ml_infer.MODELS / "literature_v1" / filename).read_bytes()
    if hashlib.sha256(data).hexdigest() != WEIGHTS[filename]:
        raise ValueError("Baseline model checksum mismatch")
    return io.BytesIO(data)


def infer(method, payload):
    if method == "baseline_compare":
        names = ("pca_svm_v2", *b.NAMES)
    elif method in b.NAMES:
        names = (method,)
    else:
        raise ValueError("Unsupported model")
    model = v2.load_model()
    axis = v2.axis_array(payload["shift_cm_1"])
    rows, indices, result = [], [], []
    for raw in payload["points"]:
        row, reason = v2.correct(raw, payload["dark"])
        if row is not None:
            indices.append(len(result))
            rows.append(row)
        result.append(dict(reason=reason, scores={}))
    if rows:
        aligned = v2.align(rows, axis)
        proposed, errors = v2.score(aligned, model)
        # One shared quality flag. Retain raw outputs only for the labelled audit CSV.
        reasons = v2.quality(aligned, errors, model)
        for name in names:
            scores = proposed if name == "pca_svm_v2" else b.predict(name, checkpoint(name), aligned)
            if scores.shape != (len(rows), 3) or not np.isfinite(scores).all():
                raise ValueError("Invalid prediction matrix")
            for i, probs, reason in zip(indices, scores, reasons, strict=True):
                result[i]["reason"] = reason
                result[i]["scores"][name] = probs.tolist()
    if method != "baseline_compare":
        result = [dict(scores=None if r["reason"] else r["scores"][method], reason=r["reason"])
                  for r in result]
    return dict(version="literature_v1", threshold=v2.THRESHOLD, rows=result)


if __name__ == "__main__":
    print(json.dumps(infer(sys.argv[1], json.load(sys.stdin)), allow_nan=False))
