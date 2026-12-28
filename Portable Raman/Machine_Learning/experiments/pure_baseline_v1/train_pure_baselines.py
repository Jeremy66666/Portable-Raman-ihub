"""Offline three-class controls on the frozen V2.2 grids. No controller or deployment calls."""
import argparse
import copy
import csv
import json
import sys
import time
from pathlib import Path

ROOT = Path("D:/Portable Raman")
EXP = ROOT / "Machine_Learning/experiments/pure_300ms_v2_2_20261228"
sys.path.insert(0, str(EXP))
import train_v22 as t
from train_v22 import np, torch, joblib, SEED, CLASSES, check, digest, save_csv, save_json
from raman import baseline_models as b
from sklearn.decomposition import PCA
from sklearn.pipeline import Pipeline
from sklearn.svm import SVC
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import confusion_matrix, f1_score

VERSION = "pure-300ms-baseline-v1"
NAMES = {"deepcnn": "baseline_cnn", "ramanformer": "baseline_ramanformer"}
FILES = {"pca_svm": "pca_svm.joblib", "deepcnn": "deepcnn.pt", "ramanformer": "ramanformer.pt"}
BATCH, EPOCHS, PATIENCE = 128, 30, 7
LR, DECAY = 0.0003, 0.01


def scores(y, pred):
    return dict(points=len(y), correct=int((y == pred).sum()), accuracy=float((y == pred).mean()),
                macro_f1=float(f1_score(y, pred, average="macro")),
                confusion_matrix=confusion_matrix(y, pred, labels=[0, 1, 2]).tolist())


def fit_svm(x, y, validation, selected):
    # Fit all transforms only on the current training partition.
    transform = Pipeline([("scale", StandardScaler()), ("pca", PCA(20, random_state=SEED)),
                          ("pc_scale", StandardScaler())])
    z = transform.fit_transform(x)
    trials = []
    def fit(params):
        return SVC(kernel="rbf", class_weight="balanced", random_state=SEED, **params).fit(z, y)
    if validation is not None:
        xv, yv = validation
        zv = transform.transform(xv)
        for c in (0.1, 1., 10., 100.):
            for gamma in ("scale", .01, .1):
                params = dict(C=c, gamma=gamma)
                trials.append(dict(params=params, **scores(yv, fit(params).predict(zv))))
        selected = max(trials, key=lambda a: a["macro_f1"])["params"]
    model = Pipeline(transform.steps + [("svc", fit(selected))])
    print("PCA-SVM", selected, flush=True)
    return model, dict(selected=selected, history=trials)


@torch.inference_mode()
def classify(net, data):
    net.eval()
    logits = torch.cat([net(batch) for batch in data.split(BATCH)])
    check(logits.shape == (len(data), 3) and torch.isfinite(logits).all(), "Invalid logits")
    return logits.argmax(1).numpy()


def fit_neural(key, x, y, validation, epochs):
    name = NAMES[key]
    torch.manual_seed(SEED)
    net = b.network(name)
    scaler = StandardScaler().fit(x)
    mean, scale = (v.astype("float32") for v in (scaler.mean_, scaler.scale_))
    data = b.inputs(name, x, mean, scale)
    labels = torch.from_numpy(y)
    if validation is not None:
        val_data = b.inputs(name, validation[0], mean, scale)
    opt = torch.optim.AdamW(net.parameters(), lr=LR, weight_decay=DECAY)
    loss_fn = torch.nn.CrossEntropyLoss()
    best, chosen, history = -1., 0, []
    for epoch in range(1, epochs + 1):
        net.train()
        total = 0.
        tick = time.monotonic()
        for idx in torch.randperm(len(labels)).split(BATCH):
            opt.zero_grad(set_to_none=True)
            loss = loss_fn(net(data[idx]), labels[idx])
            check(torch.isfinite(loss), "Nonfinite loss")
            loss.backward()
            opt.step()
            total += loss.item() * len(idx)
        row = dict(epoch=epoch, train_loss=total / len(labels))
        if validation is not None:
            result = scores(validation[1], classify(net, val_data))
            row.update(val_macro_f1=result["macro_f1"], val_accuracy=result["accuracy"])
            if result["macro_f1"] > best:
                best, chosen = result["macro_f1"], epoch
                state = copy.deepcopy(net.state_dict())
        history.append(row)
        print(key, row, "seconds", round(time.monotonic()-tick, 2), flush=True)
        if validation is not None and epoch - chosen >= PATIENCE:
            break
    if validation is None:
        state, chosen = net.state_dict(), epochs
    return dict(model=state, mean=torch.from_numpy(mean), scale=torch.from_numpy(scale)), dict(
        selected=chosen, history=history, parameters=sum(p.numel() for p in net.parameters()))


def neural_predict(key, ck, data):
    net = b.network(NAMES[key])
    net.load_state_dict(ck["model"], strict=True)
    return classify(net, b.inputs(NAMES[key], data, ck["mean"].numpy(), ck["scale"].numpy()))


def stage(out, x, y, meta, train, hold, val=None, choices=None):
    refit = choices is not None
    folder = out / ("refit" if refit else "evaluation")
    folder.mkdir()
    validation = None if refit else (x[val], y[val])
    print(folder.name, len(train), "training points", flush=True)
    xt, yt = x[train], y[train]
    logs = {}
    svm, logs["pca_svm"] = fit_svm(xt, yt, validation, choices["pca_svm"] if refit else None)
    joblib.dump(svm, folder / FILES["pca_svm"], compress=3)
    for key in NAMES:
        ck, logs[key] = fit_neural(key, xt, yt, validation, choices[key] if refit else EPOCHS)
        torch.save(ck, folder / FILES[key])
        restored = torch.load(folder / FILES[key], weights_only=True, map_location="cpu")
        check(all(torch.equal(restored[k], ck[k]) for k in ("mean", "scale")) and
              all(torch.equal(v, restored["model"][k]) for k, v in ck["model"].items()),
              "Weights changed during reload")
        check(np.array_equal(neural_predict(key, ck, xt[:16]), neural_predict(key, restored, xt[:16])),
              "Reloaded predictions differ")
        del ck, restored
    selection = {key: record["selected"] for key, record in logs.items()}
    check(not refit or selection == choices, "Refit settings changed")
    save_json(out / ("refit_history.json" if refit else "selection.json"), logs)
    manifest = dict(version=VERSION, labels=CLASSES, training_points=len(train), grid_cm_1=t.GRID,
                    normalization="per-spectrum minmax", selection=selection,
                    sha256={name: digest(folder / name) for name in FILES.values()})
    save_json(folder / "manifest.json", manifest)
    loaded = joblib.load(folder / FILES["pca_svm"])
    def evaluate(idx, filename):
        data = x[idx]
        predictions = {"pca_svm": loaded.predict(data)}
        check(np.array_equal(svm.predict(data), predictions["pca_svm"]), "SVM reload mismatch")
        for key in NAMES:
            ck = torch.load(folder / FILES[key], weights_only=True, map_location="cpu")
            predictions[key] = neural_predict(key, ck, data)
        rows = [dict(**meta[i], **{key: CLASSES[p[j]] for key,p in predictions.items()})
                for j,i in enumerate(idx)]
        save_csv(out / filename, rows)
        summary = {key: scores(y[idx], p) for key, p in predictions.items()}
        print(filename, summary, flush=True)
        return summary
    if not refit:
        save_json(out / "validation.json", evaluate(val, "validation.csv"))
    return selection, evaluate(hold, "training_replay.csv" if refit else "predictions.csv")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New experiment folder")
    args = parser.parse_args()
    out = args.out.resolve()
    check(not out.exists(), "Choose a fresh experiment folder")
    torch.set_num_threads(6)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    np.random.seed(SEED)
    reference = EXP / "run_01"
    recorded = json.loads((reference / "metrics.json").read_bytes())
    print("Checking frozen V2.2 data", flush=True)
    x, _, y, _, meta, sources, parts = t.load()
    check(sources == recorded["sources"], "V2.2 source hashes differ")
    check(x.shape == (6000, 1436) and x.dtype == np.float32, "Invalid feature matrix")
    out.mkdir(parents=True)
    save_csv(out / "split.csv", meta)
    check(digest(out / "split.csv") == digest(reference / "split.csv"), "V2.2 split differs")
    it, iv, ie = (parts[k] for k in t.base.SPLITS)
    selected, test = stage(out, x, y, meta, it, ie, val=iv)
    report = dict(version=VERSION, sources=sources, classes=CLASSES, seed=SEED,
                  split={k: len(v) for k,v in parts.items()}, selection=selected, holdout=test,
                  reference_version=recorded["version"], split_sha256=digest(out / "split.csv"),
                  upstream_revision=b.REVISION, batch=BATCH, max_epochs=EPOCHS, patience=PATIENCE,
                  learning_rate=LR, weight_decay=DECAY, loss="cross-entropy", selection_metric="validation macro F1",
                  software=dict(python=sys.version, numpy=np.__version__, sklearn=t.base.sklearn.__version__,
                                torch=str(torch.__version__)),
                  code_sha256={Path(f).name: digest(Path(f)) for f in (
                      __file__, t.__file__, t.qc.__file__, t.base.__file__, t.v2.__file__, t.reader.__file__,
                      t.networks.__file__, t.v2.ml_infer.__file__, b.__file__,
                      Path(b.__file__).parent / "benchmark_raman/DeepCNN.py",
                      Path(b.__file__).parent / "benchmark_raman/RamanFormer.py")},
                  interpretation="Retrospective whole-scan comparison of adapted three-class controls. "
                  "No abstention. Refit includes all scans, including the holdout. Replay is in-sample.")
    save_json(out / "metrics.json", report)
    ids = np.arange(len(meta))
    _, replay = stage(out, x, y, meta, ids, ids, choices=selected)
    save_json(out / "replay_metrics.json", replay)
    print("Training and reload checks completed", flush=True)


if __name__ == "__main__":
    main()
