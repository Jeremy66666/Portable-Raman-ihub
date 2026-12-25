"""Fit three literature controls locally and evaluate frozen weights on the Figure 4 split."""
import argparse
import csv
import json
from pathlib import Path
import time

import joblib
import numpy as np
import sklearn
from sklearn.metrics import f1_score
from sklearn.preprocessing import StandardScaler
import torch

from raman import baseline_models as b
from raman import ml_v2 as v2
import train_pca_v2 as experiment

SEED = experiment.SEED
EPOCHS = 30
PATIENCE = 7
BATCH = 128
LR = 0.0003


def train_network(name, path, x, y, train, val):
    torch.manual_seed(SEED)
    net = b.network(name)
    scaler = StandardScaler().fit(x[train])
    mean, scale = scaler.mean_.astype("float32"), scaler.scale_.astype("float32")
    features = b.inputs(name, x, mean, scale)
    target = torch.as_tensor(y, dtype=torch.float32)
    opt = torch.optim.AdamW(net.parameters(), lr=LR, weight_decay=.01)
    objective = torch.nn.BCEWithLogitsLoss()
    train_idx = torch.as_tensor(train)
    best, best_epoch, history = -1, 0, []
    start = time.monotonic()
    for epoch in range(1, EPOCHS+1):
        net.train()
        total = 0.
        for batch in train_idx[torch.randperm(len(train))].split(BATCH):
            opt.zero_grad(set_to_none=True)
            loss = objective(net(features[batch]), target[batch])
            if not torch.isfinite(loss):
                raise ValueError("Non-finite training loss")
            loss.backward()
            opt.step()
            total += loss.item() * len(batch)
        scores = b.neural_scores(net, features[val])
        f1 = float(f1_score(y[val], scores >= v2.THRESHOLD, average="macro"))
        history.append(dict(epoch=epoch, loss=total/len(train), validation_macro_f1=f1))
        print(f"{name} {epoch} loss={total/len(train):.4f} val={f1:.4f} {time.monotonic()-start:.1f}s", flush=True)
        if f1 > best:
            best, best_epoch = f1, epoch
            torch.save(dict(model=net.state_dict(), mean=torch.from_numpy(mean), scale=torch.from_numpy(scale)), path)
        if epoch-best_epoch >= PATIENCE:
            break
    return dict(best_epoch=best_epoch, val_macro_f1=best, history=history,
                parameters=sum(p.numel() for p in net.parameters()))


def evaluate(out, label, x, y, rows, proposed, report):
    # Report the ungated classification task AND the identical session-level QC policy.
    v2_scores, errors = v2.score(x, proposed)
    reasons = v2.quality(x, errors, proposed)
    valid = np.array([not r for r in reasons])
    results = report[label] = {}
    with (out / f"{label}.csv").open("x", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["model", "sample_id", "kind", "source_ids", "ratios", *v2.TARGETS,
                         "raw_r6g", "raw_mb", "raw_adenine", "shared_qc_rejection"])
        for name in (*b.NAMES, "pca_svm_v2"):
            if name == "pca_svm_v2":
                probs = v2_scores
            else:
                with (out / b.FILES[name]).open("rb") as f:
                    probs = b.predict(name, f, x)
            if probs.shape != y.shape or not np.isfinite(probs).all():
                raise ValueError("Invalid prediction matrix")
            plain = experiment.metrics(y, probs, v2.THRESHOLD, rows)
            shared = experiment.metrics(y, np.where(valid[:, None], probs, np.nan), v2.THRESHOLD, rows)
            results[name] = dict(ungated=plain, shared_QC=shared)
            print(label, name, "raw", plain["correct"], "shared QC", shared["correct"],
                  "rejected", shared["rejected"], "of", len(y), flush=True)
            for row, truth, scores, reason in zip(rows, y, probs, reasons, strict=True):
                writer.writerow([name, row["sample_id"], row["kind"], row["source_ids"], row["ratios"],
                                 *truth, *scores, reason])


def run(root, out):
    torch.set_num_threads(6)
    torch.use_deterministic_algorithms(True)
    ref = root / "Portable_Raman_Reference_Data/Research_20261027"
    v2.ml_infer.MODELS = root / "Machine_Learning/models"
    proposed = v2.load_model()
    report = dict(source_commit=b.REVISION, v2_sha256=v2.MODEL_SHA256, seed=SEED,
                  epochs=EPOCHS, patience=PATIENCE, batch=BATCH, lr=LR, torch=str(torch.__version__),
                  sklearn=sklearn.__version__, numpy=np.__version__, targets=v2.TARGETS, threshold=v2.THRESHOLD)
    raw, y, rows, axis, (train, val, test) = experiment.dataset(ref, report)
    previous = json.loads((v2.ml_infer.MODELS / "pca_svm_v2_1/metrics.json").read_bytes())
    for key in ("benchmark_dataset.npz", "split_manifest.csv"):
        experiment.check(previous["sha256"][key] == report["sha256"][key], "V2 partition mismatch")
    x = v2.align(raw, axis)
    out.mkdir(parents=True, exist_ok=False)
    print("Aligned", x.shape, report["split"], flush=True)
    classical, report["pca_selection"] = experiment.fit(x, y, train, val, b.no_peaks)
    joblib.dump(classical, out / b.FILES[b.NAMES[0]], compress=3)
    for name in b.NAMES[1:]:
        report[name] = train_network(name, out / b.FILES[name], x, y, train, val)
    report["weights"] = {f: experiment.digest(out / f) for f in b.FILES.values()}
    print("Frozen", report["weights"], flush=True)
    evaluate(out, "figure4", x[test], y[test], [rows[i] for i in test], proposed, report)
    for label, data, a, j, ids in experiment.external(ref, report):
        experiment.check(not set(map(bytes, data)) & set(map(bytes, raw)), "Repeated external spectra")
        labels = np.zeros((len(data), 3), dtype=int)
        labels[:, j] = 1
        info = [dict(sample_id=i, kind="pure", source_ids=label, ratios=1) for i in ids]
        evaluate(out, label, v2.align(data, a), labels, info, proposed, report)
    (out / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New private output folder")
    args = parser.parse_args()
    run(args.root, args.out)
