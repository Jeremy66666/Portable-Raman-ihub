"""Train the in-house Raman V2.1 CNN and ViT offline on the verified Figure 4 split."""
import argparse
import copy
import csv
import json
from pathlib import Path
import time

import numpy as np
import sklearn
from sklearn.metrics import f1_score
import torch

import train_pca_v2 as experiment
from raman import ml_v2 as v2
from raman import neural_v2_models as networks


NAMES = ("cnn_v2", "transformer_v2")
EPOCHS = 30
PATIENCE = 7
BATCH = 64
LR = 0.0007


@torch.inference_mode()
def scores(net, inputs):
    net.eval()
    logits = torch.cat([net(batch) for batch in inputs.split(BATCH)])
    if logits.shape != (len(inputs), len(v2.TARGETS)) or not torch.isfinite(logits).all():
        raise ValueError("Invalid neural network output")
    return logits.sigmoid().numpy()


def fit(name, method, scaler, x, y, train, val):
    torch.manual_seed(experiment.SEED)
    net = networks.build(name)
    features = torch.from_numpy(networks.normalize(x[train], method, scaler))
    targets = torch.as_tensor(y[train], dtype=torch.float32)
    validation = torch.from_numpy(networks.normalize(x[val], method, scaler))
    optimizer = torch.optim.AdamW(net.parameters(), lr=LR, weight_decay=0.0005)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, mode="max", patience=3, factor=0.5)
    objective = torch.nn.BCEWithLogitsLoss()
    best, best_epoch, history = -1.0, 0, []
    start = time.monotonic()
    for epoch in range(1, EPOCHS + 1):
        net.train()
        total = 0.0
        for batch in torch.randperm(len(train)).split(BATCH):
            optimizer.zero_grad(set_to_none=True)
            loss = objective(net(features[batch]), targets[batch])
            if not torch.isfinite(loss):
                raise ValueError(f"{name} training loss is non-finite")
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 3.0, error_if_nonfinite=True)
            optimizer.step()
            total += loss.item() * len(batch)
        pred = scores(net, validation) >= v2.THRESHOLD
        f1 = float(f1_score(y[val], pred, average="macro", zero_division=0))
        history.append(dict(epoch=epoch, train_loss=total / len(train), validation_macro_f1=f1,
                            lr=optimizer.param_groups[0]["lr"]))
        print(f"{name} {method} epoch {epoch} loss={total/len(train):.4f} validation F1={f1:.4f} "
              f"elapsed={time.monotonic()-start:.1f}s", flush=True)
        if f1 > best:
            best, best_epoch = f1, epoch
            selected = copy.deepcopy(net.state_dict())
        scheduler.step(f1)
        if epoch - best_epoch >= PATIENCE:
            break
    return selected, dict(best_epoch=best_epoch, val_macro_f1=best, history=history,
                          parameters=sum(p.numel() for p in net.parameters()))


def evaluate(out, label, x, y, rows, frozen, report):
    # Apply identical training-domain checks to the three frozen classifiers.
    pca_scores, errors = v2.score(x, frozen)
    reasons = v2.quality(x, errors, frozen)
    accepted = np.array([not reason for reason in reasons])
    predictions = {"pca_svm_v2": pca_scores}
    for name in NAMES:
        net = networks.build(name)
        checkpoint = torch.load(out / f"{name}.pt", map_location="cpu", weights_only=True)
        net.load_state_dict(checkpoint["model"])
        inputs = torch.from_numpy(networks.normalize(x, checkpoint["method"], frozen["scaler"]))
        predictions[name] = scores(net, inputs)
    report[label] = {}
    with (out / f"{label}.csv").open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["model", "sample_id", "kind", "source_ids", "ratios", *v2.TARGETS,
                         "raw_r6g", "raw_mb", "raw_adenine", "shared_qc_rejection"])
        for name, probs in predictions.items():
            plain = experiment.metrics(y, probs, v2.THRESHOLD, rows)
            gated = experiment.metrics(y, np.where(accepted[:, None], probs, np.nan),
                                       v2.THRESHOLD, rows)
            report[label][name] = dict(ungated=plain, shared_QC=gated)
            print(label, name, "raw correct", plain["correct"], "QC correct", gated["correct"],
                  "rejected", gated["rejected"], "of", len(rows), flush=True)
            for row, truth, values, reason in zip(rows, y, probs, reasons, strict=True):
                writer.writerow([name, row["sample_id"], row["kind"], row["source_ids"],
                                 row["ratios"], *truth, *values, reason])


def run(root, out):
    torch.set_num_threads(6)
    torch.use_deterministic_algorithms(True)
    np.random.seed(experiment.SEED)
    ref = root / "Portable_Raman_Reference_Data/Research_20261027"
    v2.ml_infer.MODELS = root / "Machine_Learning/models"
    frozen = v2.load_model()
    report = dict(version="neural_v2.1", seed=experiment.SEED, epochs=EPOCHS, batch=BATCH,
                  patience=PATIENCE, lr=LR, torch=str(torch.__version__), numpy=np.__version__,
                  sklearn=sklearn.__version__, targets=v2.TARGETS, threshold=v2.THRESHOLD,
                  grid_cm_1=[330, 3200, 2], v2_sha256=v2.MODEL_SHA256,
                  min_similarity=frozen["min_similarity"], recon_limit=frozen["recon_limit"])
    raw, y, rows, axis, (train, val, test) = experiment.dataset(ref, report)
    previous = json.loads((v2.ml_infer.MODELS / "pca_svm_v2_1/metrics.json").read_bytes())
    for key in ("benchmark_dataset.npz", "split_manifest.csv"):
        experiment.check(report["sha256"][key] == previous["sha256"][key], "V2 partition mismatch")
    x = v2.align(raw, axis)
    from sklearn.preprocessing import StandardScaler
    scaler = StandardScaler().fit(x[train])
    for field in ("mean_", "scale_"):
        np.testing.assert_allclose(getattr(frozen["scaler"], field), getattr(scaler, field))
    out.mkdir(parents=True, exist_ok=False)
    print("Verified parent spectra and aligned inputs", x.shape, report["split"], flush=True)
    for name in NAMES:
        candidates = {m: fit(name, m, scaler, x, y, train, val) for m in ("minmax", "standard")}
        method = max(candidates, key=lambda m: candidates[m][1]["val_macro_f1"])
        report[name] = dict(selected=method, trials={m: v[1] for m, v in candidates.items()})
        torch.save(dict(model=candidates[method][0], method=method), out / f"{name}.pt")
        print("Selected", name, method, candidates[method][1]["val_macro_f1"], flush=True)
    report["weights"] = {f"{n}.pt": experiment.digest(out / f"{n}.pt") for n in NAMES}
    print("Frozen", report["weights"], flush=True)
    evaluate(out, "figure4", x[test], y[test], [rows[i] for i in test], frozen, report)
    for label, data, a, j, ids in experiment.external(ref, report):
        experiment.check(not set(map(bytes, data)) & set(map(bytes, raw)), "Repeated external spectra")
        truth = np.zeros((len(data), len(v2.TARGETS)), dtype=int)
        truth[:, j] = 1
        info = [dict(sample_id=i, kind="pure", source_ids=label, ratios=1) for i in ids]
        evaluate(out, label, v2.align(data, a), truth, info, frozen, report)
    (out / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Portable Raman directory")
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    args = parser.parse_args()
    run(args.root, args.out)
