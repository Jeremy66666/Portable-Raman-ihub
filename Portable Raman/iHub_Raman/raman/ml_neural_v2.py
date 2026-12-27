"""V2.1 CNN and ViT offline workers. Shared, frozen V2 input and rejection rules."""
import hashlib
import io
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raman import ml_v2 as v2
from raman import neural_v2_models as networks

import numpy as np
import torch

WEIGHTS = {
    "cnn_v2": "cfc6b98817fcc9f53fdf1f7192f75de6567b7219666ec375d8aeacbcc8d3bbf4",
    "transformer_v2": "c66675bb5af13d1976439e985626a69c67551cc4f63332ab4d946740337ec7f4",
}


def load_network(name):
    expected = WEIGHTS[name]
    path = v2.ml_infer.MODELS / "neural_v2_1" / f"{name}.pt"
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Incorrect V2.1 checkpoint for {name}")
    net = networks.build(name)
    state = torch.load(io.BytesIO(data), map_location="cpu", weights_only=True)
    net.load_state_dict(state["model"])
    return net.eval(), state["method"]


@torch.inference_mode()
def infer(name, payload):
    axis = v2.axis_array(payload["shift_cm_1"])
    network, method = load_network(name)
    frozen = v2.load_model()
    results, rows, indices = [], [], []
    for raw in payload["points"]:
        row, reason = v2.correct(raw, payload["dark"])
        if row is not None:
            indices.append(len(results))
            rows.append(row)
        results.append(dict(scores=None, raw_scores=None, reason=reason))

    if rows:
        x = v2.align(rows, axis)
        # Derive the shared residual without asking the SVM for any class labels.
        _, residual = v2.project(x, frozen)
        reasons = v2.quality(x, residual, frozen)
        flat = np.ptp(x, axis=1) <= 1e-12
        usable = np.flatnonzero(~flat)
        for k in np.flatnonzero(flat):
            results[indices[k]]["reason"] = reasons[k] or "Flat aligned spectrum"
        if len(usable):
            signal = torch.from_numpy(networks.normalize(x[usable], method, frozen["scaler"]))
            raw = torch.cat([network(batch) for batch in signal.split(64)])
            if raw.shape != (len(usable), len(v2.TARGETS)) or not torch.isfinite(raw).all():
                raise ValueError("Invalid neural network output")
            for k, values in zip(usable, raw.sigmoid().tolist(), strict=True):
                reason = reasons[k]
                results[indices[k]] = dict(scores=None if reason else values,
                                           raw_scores=values, reason=reason)
    return dict(version=name + ".1", threshold=v2.THRESHOLD, rows=results)


if __name__ == "__main__":
    torch.set_num_threads(1)
    print(json.dumps(infer(sys.argv[1], json.load(sys.stdin)), allow_nan=False))
