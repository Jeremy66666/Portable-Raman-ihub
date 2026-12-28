"""Train the three pure-sample classifiers on the 15 Raman grids from 27-28 December 2026."""
import argparse
import copy
import csv
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys

for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[key] = "2"

import joblib
import numpy as np
import sklearn
from sklearn.decomposition import PCA
from sklearn.metrics import confusion_matrix, f1_score
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC
import torch
from torch import nn

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2] if HERE.parent.name == "experiments" else Path("D:/Portable Raman")
sys.path.insert(0, str(ROOT / "iHub_Raman"))
from raman import machine_learning as reader, ml_v2 as v2, neural_v2_models as networks

CLASSES = ("R6G", "Methylene_Blue", "DI_Water")
PREFIX = ("R6G", "MB", "DI_Water")
NAMES = ("pca_svm", "cnn", "transformer")
VERSION = "pure-300ms-20261228-v2"
SEED = 42
BATCH, EPOCHS, PATIENCE = 64, 30, 6
LR, WEIGHT_DECAY = 7e-4, 5e-4
SPLITS = ("train", "validation", "test")
GRID = [330, 3200, 2]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)


def save_csv(path, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def preprocess(folder):
    # Use the same acquisition validator and calibrated, paired V2 preprocessing as iHub.
    frames = reader.read_frames(folder.parent, folder.name, v2=True)
    check(frames["calibrated"], f"{folder.name} needs a saved calibration")
    aligned, metadata = [], []
    for raw, dark, p in reader.paired_points(frames):
        check(p["power"] == "HIGH" and p["integration_ms"] == 300, "Expected High at 300 ms")
        a, reason = v2.correct(raw, dark)
        check(a is not None, f"{folder.name} point {p['xy_index']} failed QC: {reason}")
        aligned.append(a)
        xyz = p["position_mm"]
        metadata.append(dict(session=folder.name, point=p["xy_index"], x_mm=xyz["X"],
                             y_mm=xyz["Y"], z_mm=xyz["Z"], raw_max=max(raw),
                             source_session=p.get("source_session", folder.name),
                             source_point=p.get("source_point", p["xy_index"]),
                             counts_sha256=hashlib.sha256(np.asarray(raw, dtype="<u2").tobytes()).hexdigest()))
    x = v2.align(aligned, frames["shift_cm_1"])
    check(np.isfinite(x).all() and (np.ptp(x, axis=1) > 0).all(), "Invalid aligned spectra")
    # No session identifier, position, raw maximum or timestamp enters any classifier.
    return networks.normalize(x, "minmax", None), metadata


# This acquisition list is frozen before selection. Replicate scans are not
# independent preparations. The second water day has four scans at one Z.
SPLIT_BY_GROUP = {
    "R6G": ("validation", "train", "train", "train", "test"),
    "Methylene_Blue": ("validation", "train", "train", "train", "test"),
    "DI_Water": ("test", "train", "train", "train", "validation"),
}


def load_grids():
    spectra, truth, manifest, sources = [], [], [], {}
    source_splits, seen_points, seen_counts = {}, set(), set()
    for label, (name, prefix) in enumerate(zip(CLASSES, PREFIX, strict=True)):
        for group, split in enumerate(SPLIT_BY_GROUP[name], 1):
            day = 28 if name == "DI_Water" and group != 1 else 27
            sid = f"{prefix}_Raw_Data_High_300ms_20x20_2026_12_{day}_{group:02}"
            folder = ROOT / "Data_Base" / name / sid
            check(folder.resolve(strict=True) == folder, "Unexpected database path")
            co = json.loads((folder / "completion.json").read_bytes())
            runs = co.get("acquisitions", [co])
            primary = runs[0]
            plan = primary["plan"]
            check((primary["scan_type"], plan["nx"], plan["ny"], co["point_count"]) ==
                  ("grid_scan", 20, 20, 400), f"Expected a 20 x 20 scan in {sid}")
            darks = []
            for n, run in enumerate(runs):
                source = run["session_id"]
                check(run["status"] == "COMPLETED" and not run["simulated"] and
                      run["illumination"]["off_verified"] and run["illumination"]["frames"] == run["point_count"],
                      f"Unfinished acquisition {source}")
                dark = folder / ("dark.json" if not n else "dark_2.json")
                check(json.loads(dark.read_bytes())["laser"] == "OFF", f"Invalid dark in {sid}")
                darks.append((dark.relative_to(ROOT).as_posix(), digest(dark)))
                for key in ("run:" + source, "dark:" + darks[-1][1]):
                    check(source_splits.setdefault(key, split) == split, "Acquisition overlaps splits")
            x, meta = preprocess(folder)
            check(len(meta) == 400, "Wrong file count")
            sources[sid] = dict(label=name, split=split, started_utc=primary["started_utc"],
                                offset_cm_1=primary["calibration"]["offset_cm_1"],
                                dark_sha256=[d[1] for d in darks],
                                completion_sha256=digest(folder / "completion.json"),
                                aligned_normalized_sha256=hashlib.sha256(x.tobytes()).hexdigest())
            for slot, row in enumerate(meta, 1):
                src = co["points"][slot-1]["acquisition"] if "acquisitions" in co else 0
                origin = runs[src]
                num = row["source_point"]
                check(row["point"] == slot and origin["session_id"] == row["source_session"]
                      and 1 <= num <= origin["point_count"], "Invalid source mapping")
                key = (row["source_session"], num)
                check(key not in seen_points and row["counts_sha256"] not in seen_counts,
                      "Duplicate observation or raw counts")
                seen_points.add(key)
                seen_counts.add(row["counts_sha256"])
                # Check the coordinates of the actual acquisition, including short scans.
                p = origin["plan"]
                j, col = divmod(num-1, p["nx"])
                col = p["nx"]-1-col if j % 2 else col
                expected = [p["start_x"] + p["dx"]*col, p["start_y"] + p["dy"]*j,
                            p["reference"]["manual_z_mm"]]
                check(j < p["ny"] and np.allclose([row["x_mm"], row["y_mm"], row["z_mm"]],
                      expected, rtol=0, atol=.0011), f"Unexpected coordinates at {sid} point {slot}")
                point_path = folder / f"point_{slot:04d}.json"
                manifest.append(dict(label=name, split=split, group=group, source_row=j+1,
                                     source_col=col+1, file=point_path.relative_to(ROOT).as_posix(),
                                     sha256=digest(point_path), dark_file=darks[src][0],
                                     dark_sha256=darks[src][1], **row))
            spectra.append(x)
            truth.extend([label] * len(x))
            print(f"{sid}: {x.shape[0]} spectra, {x.shape[1]} features, {split}", flush=True)
    x, y = np.concatenate(spectra), np.array(truth, dtype=np.int64)
    check(len(np.unique(x, axis=0)) == len(x) == 6000, "Duplicate or missing spectra in input")
    parts = {s: np.array([i for i, r in enumerate(manifest) if r["split"] == s]) for s in SPLITS}
    for s, per_class in zip(SPLITS, (1200, 400, 400), strict=True):
        check(np.array_equal(np.bincount(y[parts[s]]), [per_class] * 3), "Invalid split")
    return x, y, manifest, sources, parts


def macro(y, pred):
    return float(f1_score(y, pred, labels=range(3), average="macro", zero_division=0))


def fit_svm(x, y, validation=None, params=None):
    scaler = StandardScaler().fit(x)
    pca = PCA(n_components=20, random_state=SEED).fit(scaler.transform(x))
    basis = np.stack([x[y == k].mean(0) for k in range(len(CLASSES))])
    pack = dict(version=VERSION, labels=CLASSES, grid=v2.GRID, scaler=scaler, pca=pca,
                references=v2.unit_shapes(basis))
    features, errors = v2.project(x, pack)
    pack["recon_limit"] = float(errors.max()) + 1e-4
    pack["min_similarity"] = float(v2.similarity(x, pack).min()) - 1e-6
    fs = pack["feature_scaler"] = StandardScaler().fit(features)
    tx = fs.transform(features)
    def train(config):
        return SVC(kernel="rbf", class_weight="balanced", random_state=SEED, **config).fit(tx, y)
    trials = []
    if validation is not None:
        vx, vy = validation
        vf = fs.transform(v2.project(vx, pack)[0])
        for c in (.1, 1., 10., 100.):
            for gamma in ("scale", .01, .1):
                config = {"C": c, "gamma": gamma}
                pred = train(config).predict(vf)
                trials.append(dict(params=config, macro_f1=macro(vy, pred)))
        params = max(trials, key=lambda t: t["macro_f1"])["params"]
    pack["classifier"] = train(params)
    print("PCA-SVM", params, flush=True)
    return pack, dict(selected=params, history=trials)


def new_net(name):
    # New output heads use CLASSES. The iHub mixture class order never labels these outputs.
    net = networks.build(name + "_v2")
    head = net.layers if name == "cnn" else net.head
    head[-1] = nn.Linear(head[-1].in_features, len(CLASSES))
    return net


@torch.inference_mode()
def logits(net, features):
    net.eval()
    out = torch.cat([net(block) for block in torch.from_numpy(features).split(BATCH)])
    check(out.shape == (len(features), len(CLASSES)) and torch.isfinite(out).all(), "Invalid logits")
    return out


def fit_net(name, x, y, validation=None, epochs=EPOCHS):
    torch.manual_seed(SEED)
    net = new_net(name)
    optimizer = torch.optim.AdamW(net.parameters(), lr=LR, weight_decay=WEIGHT_DECAY)
    objective = nn.CrossEntropyLoss()
    features, labels = torch.from_numpy(x), torch.from_numpy(y)
    best, best_epoch, history = (-1., -float("inf")), 0, []
    for epoch in range(1, epochs+1):
        net.train()
        total = 0.
        for idx in torch.randperm(len(labels)).split(BATCH):
            optimizer.zero_grad(set_to_none=True)
            loss = objective(net(features[idx]), labels[idx])
            check(torch.isfinite(loss), f"{name} nonfinite training loss")
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 3., error_if_nonfinite=True)
            optimizer.step()
            total += loss.item() * len(idx)
        row = dict(epoch=epoch, train_loss=total/len(labels))
        history.append(row)
        if validation is not None:
            vx, vy = validation
            scores = logits(net, vx)
            val_loss = float(objective(scores, torch.from_numpy(vy)))
            f1 = macro(vy, scores.argmax(1).numpy())
            row.update(val_loss=val_loss, val_macro_f1=f1)
            if (f1, -val_loss) > best:
                best, best_epoch = (f1, -val_loss), epoch
                state = copy.deepcopy(net.state_dict())
            if epoch-best_epoch >= PATIENCE:
                break
        if epoch == 1 or epoch % 5 == 0:
            print(name, {k: round(v, 5) for k, v in row.items()}, flush=True)
    if validation is None:
        state, best_epoch = net.state_dict(), epochs
    print(name, "selected epoch", best_epoch, flush=True)
    return state, dict(selected_epoch=best_epoch, history=history)


def save_models(folder, pack, nets, fit_count):
    folder.mkdir()
    joblib.dump(pack, folder / "pca_svm.joblib", compress=3)
    for name, weights in nets.items():
        torch.save(dict(version=VERSION, labels=list(CLASSES), state=weights), folder / f"{name}.pt")
    save_json(folder / "manifest.json", dict(
        version=VERSION, labels=CLASSES, training_points=fit_count, grid_cm_1=GRID,
        normalization="per-spectrum minmax", min_similarity=pack["min_similarity"],
        recon_limit=pack["recon_limit"],
        sha256={p.name: digest(p) for p in sorted(folder.iterdir())}))


def predict(pack, nets, x):
    feat, errors = v2.project(x, pack)
    qc = v2.quality(x, errors, pack)
    pred = {"pca_svm": pack["classifier"].predict(pack["feature_scaler"].transform(feat))}
    for name, weights in nets.items():
        net = new_net(name)
        net.load_state_dict(weights, strict=True)
        pred[name] = logits(net, x).argmax(1).numpy()
    return pred, qc


def predict_saved(folder, x):
    # Load only trusted artifacts produced in the experiment directory.
    manifest = json.loads((folder / "manifest.json").read_bytes())
    check(manifest["version"] == VERSION and tuple(manifest["labels"]) == CLASSES
          and manifest["grid_cm_1"] == GRID, "Wrong model family or class order")
    for filename in ("pca_svm.joblib", "cnn.pt", "transformer.pt"):
        check(digest(folder / filename) == manifest["sha256"][filename], f"Changed weights: {filename}")
    pack = joblib.load(folder / "pca_svm.joblib")
    check(pack["version"] == VERSION and pack["labels"] == CLASSES
          and np.array_equal(pack["grid"], v2.GRID), "Incompatible PCA-SVM")
    states = {}
    for name in NAMES[1:]:
        item = torch.load(folder / f"{name}.pt", weights_only=True, map_location="cpu")
        check(item["version"] == VERSION and tuple(item["labels"]) == CLASSES, "Incompatible head")
        states[name] = item["state"]
    return predict(pack, states, x)


def freeze_and_check(folder, pack, states, fit_count, examples):
    save_models(folder, pack, states, fit_count)
    expected, reasons = predict(pack, states, examples)
    actual, qc = predict_saved(folder, examples)
    check(qc == reasons and all(np.array_equal(actual[k], expected[k]) for k in NAMES),
          "Saved model predictions or quality flags differ")
    return actual, qc


def prediction_rows(meta, pred, qc):
    rows = []
    for i, record in enumerate(meta):
        labels = {name: CLASSES[int(pred[name][i])] for name in NAMES}
        rows.append(dict(**record, screening=qc[i] or "PASS", **labels,
                         **{n+"_screened": ("REVIEW" if qc[i] else labels[n]) for n in NAMES}))
    return rows


def metrics(y, output, qc):
    ok = np.array([not reason for reason in qc])
    hits = (output == y)
    return dict(correct=int(hits.sum()), n=len(y), accuracy=float(hits.mean()),
                macro_f1=macro(y, output), water_as_dye=int(((y == 2) & (output != 2)).sum()),
                confusion=confusion_matrix(y, output, labels=range(3)).tolist(),
                qc_review=int((~ok).sum()), qc_correct_of_all=int((hits & ok).sum()),
                qc_accepted_accuracy=float(hits[ok].mean()) if ok.any() else None)


def train(out):
    check(not out.exists(), "Use a new output directory")
    x, y, meta, sources, parts = load_grids()
    it, iv, ie = (parts[s] for s in SPLITS)
    out.mkdir(parents=True)
    save_csv(out / "split.csv", meta)
    summary = dict(version=VERSION, classes=CLASSES, seed=SEED, sources=sources,
                   split={k: len(v) for k, v in parts.items()}, software=dict(
                       python=sys.version, numpy=np.__version__, sklearn=sklearn.__version__,
                       torch=str(torch.__version__)), code_sha256={
                       Path(m).name: digest(Path(m)) for m in
                       (__file__, v2.__file__, networks.__file__, v2.ml_infer.__file__, reader.__file__)},
                   interpretation="Whole-scan holdout before refit. Water train and validation share a day and Z. No claim of independent sample preparations.",
                   optimization=dict(batch_size=BATCH, lr=LR, max_epochs=EPOCHS, patience=PATIENCE,
                                     weight_decay=WEIGHT_DECAY))
    print("Whole scans: 3600 train, 1200 validation, 1200 test.", flush=True)
    trials, states = {}, {}
    validation = (x[iv], y[iv])
    pack, trials["pca_svm"] = fit_svm(x[it], y[it], validation)
    for name in NAMES[1:]:
        states[name], trials[name] = fit_net(name, x[it], y[it], validation)
    save_json(out / "selection.json", trials)
    pred, qc = freeze_and_check(out / "evaluation", pack, states, len(it), x[ie])
    test_meta = [meta[i] for i in ie]
    save_csv(out / "predictions.csv", prediction_rows(test_meta, pred, qc))
    summary["holdout"] = {k: metrics(y[ie], v, qc) for k, v in pred.items()}
    summary["selection"] = dict(pca_svm=trials["pca_svm"]["selected"],
                                **{n: trials[n]["selected_epoch"] for n in NAMES[1:]})
    summary["review_by_class"] = {name: sum(bool(q) and k == label for k, q in zip(y[ie].tolist(), qc))
                                  for label, name in enumerate(CLASSES)}
    # Diagnostic for acquisition confounds only. Training never uses raw_max or XYZ.
    intensity = np.array([r["raw_max"] for r in meta])
    centers = np.array([np.median(intensity[it][y[it] == k]) for k in range(len(CLASSES))])
    simple = np.argmin(np.abs(intensity[ie, None] - centers[None, :]), axis=1)
    summary["raw_max_only_control"] = dict(train_medians=centers.tolist(),
                                          correct=int((simple == y[ie]).sum()),
                                          confusion=confusion_matrix(y[ie], simple).tolist())
    save_json(out / "metrics.json", summary)
    print("Whole-scan test", json.dumps(summary["holdout"]), flush=True)
    print("Refitting fresh candidates on all 6000 spectra with frozen choices", flush=True)
    final_svm, _ = fit_svm(x, y, params=summary["selection"]["pca_svm"])
    final_states, refit_history = {}, {}
    for name in NAMES[1:]:
        final_states[name], refit_history[name] = fit_net(name, x, y, epochs=summary["selection"][name])
    save_json(out / "refit_history.json", refit_history)
    replay, gate = freeze_and_check(out / "refit", final_svm, final_states, len(y), x)
    save_csv(out / "training_replay.csv", prediction_rows(meta, replay, gate))
    print("Verified all saved weights by reloading and comparing predictions.", flush=True)
    print(out, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="New training directory or prediction CSV")
    parser.add_argument("--predict", type=Path, help="A completed High 300 ms grid or line folder")
    parser.add_argument("--models", type=Path, help="Trusted evaluation or refit model directory")
    args = parser.parse_args()
    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    np.random.seed(SEED)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.predict is not None:
        if args.models is None:
            parser.error("Use --models with --predict")
        folder = args.predict.resolve(strict=True)
        x, meta = preprocess(folder)
        pred, qc = predict_saved(args.models, x)
        target = args.out or HERE / ("prediction_" + stamp + ".csv")
        save_csv(target, prediction_rows(meta, pred, qc))
        print(f"{len(meta)} spectra, {sum(bool(v) for v in qc)} for review. Results in {target}")
    else:
        if args.models is not None:
            parser.error("--models requires --predict")
        train(args.out or HERE / ("run_" + stamp))


if __name__ == "__main__":
    main()
