"""Isolated inference for the Liu raw-count pilot. Never fits a model."""
import hashlib
import io
import json
from pathlib import Path
import sys

import numpy as np
import torch

HERE = Path(__file__).resolve().parent
EXP = HERE.parents[1] / "Machine_Learning" / "experiments" / "paper_trial_20261231"
INFO_SHA = "a15ab05f954dfe629fe45da1323489404c85dc78462ff83647a31890eedcdc8d"
VERSION = "liu-raw-2017-run1"
sys.path.insert(0, str(HERE.parent))
from raman import ml_v2
from raman.ml_pure import LABELS


def checked(path, expected):
    if path.resolve(strict=True) != path:
        raise ValueError("Unexpected pilot file location.")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Pilot checksum mismatch.")
    return data


def load_model():
    folder = EXP / "liu_full"
    meta = json.loads(checked(folder / "liu.json", INFO_SHA))
    if (meta["train_count"] != 5997 or meta["paper"] != "10.1039/C7AN01371J"
            or tuple(LABELS) != ("R6G","Methylene_Blue","DI_Water")):
        raise ValueError("Mismatch in training recipe or label order.")
    checked(EXP / "paper_liu.py", meta["implementation_sha256"])
    weights = checked(folder / "liu.pt", meta["weights_sha256"])
    sys.path.insert(0, str(EXP))
    from paper_liu import Liu, raw_input
    model = Liu()
    model.load_state_dict(torch.load(io.BytesIO(weights), weights_only=True, map_location="cpu"))
    return model.eval(), raw_input


@torch.inference_mode()
def infer(batches):
    model, raw_input = load_model()
    rows, valid, indices = [], [], []
    for batch in batches:
        axis = ml_v2.axis_array(batch["shift_cm_1"])
        for raw in batch["points"]:
            # Same admission checks as 05. Never feed the corrected curve to this raw model.
            cleaned, reason = ml_v2.correct(raw, batch["dark"])
            if cleaned is not None:
                if np.ptp(ml_v2.align([cleaned], axis)[0]) > 1e-12:
                    indices.append(len(rows))
                    valid.append(raw)
                else:
                    reason = "flat aligned spectrum"
            rows.append(dict(reason=reason or "", label="", scores=[]))
    if len(rows) != 100:
        raise ValueError("One complete 100-point grid is required.")
    if valid:
        x = torch.from_numpy(raw_input(valid))[:,None,:]
        logits = torch.cat([model(chunk) for chunk in x.split(32)])
        if not torch.isfinite(logits).all():
            raise ValueError("Nonfinite pilot logits.")
        for i, scores in zip(indices, logits.softmax(1).tolist(), strict=True):
            rows[i].update(label=LABELS[scores.index(max(scores))], scores=scores)
    return dict(version=VERSION, labels=LABELS, rows=rows)


if __name__ == "__main__":
    if sys.argv[1:] != [VERSION]:
        raise ValueError("Unrecognized trial.")
    torch.set_num_threads(3)
    json.dump(infer(json.load(sys.stdin)), sys.stdout, allow_nan=False)

