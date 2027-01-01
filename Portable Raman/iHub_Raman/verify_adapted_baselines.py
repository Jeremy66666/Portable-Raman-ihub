"""CPU release checks for Campaign 05. Uses a small training replay and no test grids."""
from pathlib import Path
from collections import Counter
import json
import sys
import numpy as np
import torch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from raman import ml_pure as pure, ml_adapted as a, ml_adapted_worker as worker
from raman import ml_multilabel_report as report


def main():
    torch.set_num_threads(3)
    models, water = worker.load_controls()
    spec = json.loads((worker.FOLDER/"manifest.json").read_bytes())
    assert set(spec["source_grids"]) == set(pure.TRAINING_GRIDS)
    for trigger in ((worker.FOLDER, "0"*64),):
        try:
            worker.load_controls(*trigger)
        except ValueError:
            pass
        else:
            raise AssertionError("A bad release digest was accepted")
    batches, classes = [], []
    for i, name in enumerate(pure.TRAINING_GRIDS):
        label = pure.LABELS[i % 3]
        path = HERE.parent / "Data_Base" / label
        parts = pure.ml.read_frames(path, name, v2=True)
        raw, dark, _ = next(pure.ml.paired_points(parts))
        points = [raw]
        classes.append(label)
        if i == 0:
            bad = list(raw)
            bad[300] = 65535
            points.extend([bad, dark])
            classes.extend(["clipped", "dark"])
        batches.append(dict(shift_cm_1=parts["shift_cm_1"], dark=dark, points=points))
    payload = worker.infer(batches, (models, water))
    meta = [dict(point=i+1) for i in range(len(classes))]
    rows = report.convert(payload, meta, version=report.ADAPTED_VERSION, models=report.ADAPTED_MODELS)
    assert len(rows) == len(classes)
    for name in a.KEYS:
        assert rows[1][name+"_reason"] == "ADC saturation"
        assert rows[1][name+"_result"] == rows[2][name+"_result"] == "Unknown"
        print("Training replay only", name, Counter((s, r[name+"_result"]) for s, r in zip(classes,rows)))
        assert all(r[name+"_result"] in report.CATEGORIES for r in rows)
    try:
        worker.infer([dict(batches[0], truth="R6G")], (models, water))
    except ValueError as exc:
        assert "Detector data only" in str(exc)
    else:
        raise AssertionError("Unexpected label in worker protocol")
    # A spectrum must give the same decisions when processed on its own.
    single = worker.infer([dict(batches[0], points=batches[0]["points"][:1])], (models,water))
    for name in a.KEYS:
        first, alone = (r["rows"][0]["calls"][name] for r in (payload, single))
        assert first["result"] == alone["result"]
        np.testing.assert_allclose([first["r6g"],first["mb"]], [alone["r6g"],alone["mb"]],
                                   atol=.001, rtol=.001)
    print("CPU release verification passed")


if __name__ == "__main__":
    main()
