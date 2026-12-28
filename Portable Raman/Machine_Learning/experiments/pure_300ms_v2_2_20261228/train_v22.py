"""Offline V2.2 experiment. Fit on 3,600, validate on 1,200, test on 1,200, then refit."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from datetime import datetime

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2] if HERE.parent.name == "experiments" else Path("D:/Portable Raman")
BASE = ROOT / "Machine_Learning/experiments/pure_300ms_20261228"
sys.path[:0] = [str(HERE), str(BASE), str(ROOT / "iHub_Raman")]
if hashlib.sha256((BASE / "train_pure_300ms.py").read_bytes()).hexdigest() != (
        "b96a46c4e1fec605cb2125501a0e29abbc708dd73355da4f689d1dec9986932f"):
    raise RuntimeError("The original training protocol has changed. Review it before comparison.")

import train_pure_300ms as base
import reject_v22 as qc
from train_pure_300ms import (reader, v2, networks, np, torch, joblib, check, save_csv, save_json,
                             digest, NAMES, CLASSES, SEED, GRID)

check(NAMES == qc.MODELS and CLASSES == qc.LABELS, "Class order differs")


def preprocess(folder):
    frames = reader.read_frames(folder.parent, folder.name, v2=True)
    check(frames["calibrated"], "Missing saved calibration")
    corrected, paired = [], []
    for raw, dark, p in reader.paired_points(frames):
        check(p["power"] == "HIGH" and p["integration_ms"] == 300, "Expected High 300 ms")
        a, reason = v2.correct(raw, dark)
        check(a is not None, f"{folder.name} point {p['xy_index']} failed detector QC: {reason}")
        corrected.append(a)
        paired.append((np.asarray(raw, dtype=float) - np.asarray(dark))[90:])
    aligned = v2.align(corrected, frames["shift_cm_1"])
    counts = v2.align(paired, frames["shift_cm_1"])
    return networks.normalize(aligned, "minmax", None), qc.observations(aligned, counts), frames["metadata"]


def load():
    # Reuse exact original data checks, model inputs, group IDs and split.
    x, y, meta, sources, parts = base.load_grids()
    observations = []
    groups = np.array([r["session"] for r in meta])
    for start in range(0, len(meta), 400):
        record = meta[start]
        folder = ROOT / "Data_Base" / record["label"] / record["session"]
        inputs, features, rows = preprocess(folder)
        check(len(rows) == 400 and np.array_equal(x[start:start+400], inputs),
              "The classifier and quality inputs differ")
        observations.append(features)
    return x, np.concatenate(observations), y, groups, meta, sources, parts


def save(folder, pack, states, n):
    folder.mkdir()
    joblib.dump(pack, folder / "pca_svm.joblib", compress=3)
    for name, weights in states.items():
        torch.save(dict(version=qc.VERSION, labels=list(CLASSES), state=weights), folder / (name + ".pt"))
    save_json(folder / "manifest.json", dict(
        version=qc.VERSION, labels=CLASSES, training_points=n, grid_cm_1=GRID,
        normalization="per-spectrum minmax", min_similarity=pack["min_similarity"],
        recon_limit=pack["recon_limit"], water_qc=pack["water_qc"],
        sha256={p.name: digest(p) for p in sorted(folder.iterdir())}))


def restore(folder):
    # Only use a trusted, locally trained release.
    doc = json.loads((folder / "manifest.json").read_bytes())
    check(doc["version"] == qc.VERSION and tuple(doc["labels"]) == CLASSES and
          doc["grid_cm_1"] == GRID, "Incompatible release")
    for name in ("pca_svm.joblib", "cnn.pt", "transformer.pt"):
        check(digest(folder / name) == doc["sha256"][name], f"Changed weights: {name}")
    pack = joblib.load(folder / "pca_svm.joblib")
    check(pack["water_qc"] == doc["water_qc"] and np.array_equal(pack["grid"], v2.GRID)
          and pack["version"] == qc.VERSION and pack["labels"] == CLASSES,
          "Invalid model metadata")
    states = {}
    for name in NAMES[1:]:
        item = torch.load(folder / (name + ".pt"), map_location="cpu", weights_only=True)
        check(item["version"] == qc.VERSION and tuple(item["labels"]) == CLASSES, "Invalid head")
        states[name] = item["state"]
    return pack, states


def predict(pack, states, x, features):
    vectors, errors = v2.project(x, pack)
    pred = {"pca_svm": pack["classifier"].predict(pack["feature_scaler"].transform(vectors))}
    for name, state in states.items():
        net = base.new_net(name)
        net.load_state_dict(state, strict=True)
        pred[name] = base.logits(net, x).argmax(1).numpy()
    return pred, qc.screen(x, features, pack, pred, errors)


def export(meta, pred, audit):
    for i, (info, gate) in enumerate(zip(meta, audit, strict=True)):
        names = {name: CLASSES[int(pred[name][i])] for name in NAMES}
        yield dict(**info, **gate, **names,
                   **{m+"_screened": val if gate["screening"] == "PASS" else "REVIEW"
                      for m, val in names.items()})


def summarize(y, pred, audit):
    reasons = [r["screening"] if r["screening"] != "PASS" else "" for r in audit]
    per_label = {}
    for k, name in enumerate(CLASSES):
        ids = np.flatnonzero(y == k)
        passed = [i for i in ids if not reasons[i]]
        per_label[name] = dict(
            points=len(ids), old_review=sum(audit[i]["old_screening"] != "PASS" for i in ids),
            review=len(ids)-len(passed), accepted=len(passed),
            accepted_correct=sum(int(pred["pca_svm"][i] == k) for i in passed),
            accepted_incorrect=sum(int(pred["pca_svm"][i] != k) for i in passed))
    return dict(by_class=per_label, classifiers={m: base.metrics(y, a, reasons) for m, a in pred.items()})


def fit_and_check(out, x, features, y, groups, meta, train, hold, choice=None, validation=None):
    refit = choice is not None
    folder = out / ("refit" if refit else "evaluation")
    params = choice["pca_svm"] if refit else None
    pack, svm_log = base.fit_svm(x[train], y[train], validation=validation, params=params)
    pack["version"] = qc.VERSION
    pack["water_qc"] = qc.fit_blank(features[train], y[train], groups[train])
    print(folder.name, "water criterion", pack["water_qc"]["limit"], flush=True)
    states, log = {}, {"pca_svm": svm_log}
    for name in NAMES[1:]:
        states[name], log[name] = base.fit_net(name, x[train], y[train], validation=validation,
                                              epochs=choice[name] if refit else base.EPOCHS)
    save_json(out / ("refit_history.json" if refit else "selection.json"), log)
    save(folder, pack, states, len(train))
    fitted = restore(folder)
    selected = dict(pca_svm=svm_log["selected"], **{m: log[m]["selected_epoch"] for m in NAMES[1:]})
    if refit:
        check(selected == choice, "Training parameters changed")
    if not refit:
        idx = np.flatnonzero([r["split"] == "validation" for r in meta])
        pv, av = predict(*fitted, x[idx], features[idx])
        save_json(out / "validation.json", summarize(y[idx], pv, av))
        save_csv(out / "validation.csv", list(export([meta[i] for i in idx], pv, av)))
    pred, audit = predict(*fitted, x[hold], features[hold])
    p0, a0 = predict(pack, states, x[hold], features[hold])
    check(all(np.array_equal(p0[m], pred[m]) for m in NAMES) and a0 == audit,
          "Reloaded weights differ")
    rows = list(export([meta[i] for i in hold], pred, audit))
    save_csv(out / ("training_replay.csv" if refit else "predictions.csv"), rows)
    result = summarize(y[hold], pred, audit)
    print(folder.name, result["by_class"], flush=True)
    return selected, result


def train(out):
    check(not out.exists(), "Select an unused run folder")
    x, features, y, groups, meta, sources, parts = load()
    it, iv, ie = (parts[key] for key in base.SPLITS)
    out.mkdir(parents=True)
    save_csv(out / "split.csv", meta)
    print("3,600 training / 1,200 validation / 1,200 test. Test folds fixed.", flush=True)
    choice, test = fit_and_check(out, x, features, y, groups, meta, it, ie, validation=(x[iv], y[iv]))
    summary = dict(version=qc.VERSION, sources=sources, classes=CLASSES, seed=SEED,
                   split={k:len(v) for k,v in parts.items()}, selection=choice, holdout=test,
                   code_sha256={Path(f).name:digest(Path(f)) for f in
                                (__file__,qc.__file__,base.__file__,v2.__file__,reader.__file__,
                                 networks.__file__,v2.ml_infer.__file__)},
                   software=dict(python=sys.version,numpy=np.__version__,sklearn=base.sklearn.__version__,
                                 torch=str(torch.__version__)),
                   interpretation="Retrospective whole-scan comparison. No external unknowns. "
                   "Water validation and training share a day and Z. Final refit includes all scans.")
    save_json(out / "metrics.json", summary)
    ids = np.arange(len(meta))
    _, replay = fit_and_check(out, x, features, y, groups, meta, ids, ids, choice=choice)
    save_json(out / "replay_metrics.json", replay)
    print("Full refit and reload verified.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--predict", type=Path, help="Completed High 300 ms grid or line")
    parser.add_argument("--models", type=Path, help="Trusted local evaluation or refit directory")
    args = parser.parse_args()
    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    np.random.seed(SEED)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.predict is None:
        if args.models:
            parser.error("--models requires --predict")
        train(args.out or HERE / ("run_" + stamp))
        return
    if args.models is None:
        parser.error("--predict requires --models")
    folder = args.predict.resolve(strict=True)
    x, obs, metadata = preprocess(folder)
    pred, audit = predict(*restore(args.models), x, obs)
    meta = [dict(session=folder.name, point=p["xy_index"]) for p in metadata]
    save_csv(args.out or HERE / ("predictions_" + stamp + ".csv"), list(export(meta, pred, audit)))
    print(len(meta), "points,", sum(r["screening"] != "PASS" for r in audit), "review")


if __name__ == "__main__":
    main()
