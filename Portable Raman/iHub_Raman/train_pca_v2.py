"""Rebuild the opt-in Raman V2.1 candidate offline using the archived Figure 4 split."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import warnings

import joblib
import numpy as np
import sklearn
from sklearn.decomposition import PCA
from sklearn.metrics import f1_score, average_precision_score, precision_recall_fscore_support
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC
from threadpoolctl import threadpool_limits

from raman import ml_v2 as v2
from raman import ml_infer as legacy

SEED = 42
CLASSES = v2.TARGETS + ("di_water",)


def check(test, message):
    if not test:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def detector_log(path):
    """Backend can split an image across multiple timestamped lines."""
    frames, tokens = [], None
    for line in path.read_text(errors="replace").splitlines():
        value = line.partition("[Backend] ")[2].strip()
        if value.startswith("Image Data "):
            check(not tokens, "Truncated detector image")
            tokens = []
            value = value[11:]
        if tokens is not None and re.fullmatch("[0-9A-F ]+", value):
            tokens += value.split()
            if len(tokens) == 2048:
                frames.append([int(t, 16) for t in tokens])
                tokens = None
    check(not tokens, "Incomplete final frame")
    return frames


def paired(log, dark_path):
    axis, dark = np.loadtxt(dark_path, skiprows=4, usecols=(1, 2)).T
    rows = []
    for raw in detector_log(log):
        row, reason = v2.correct(raw, dark)
        check(row is not None, f"{log.name}: {reason}")
        rows.append(row)
    return v2.axis_array(axis), np.asarray(rows)


def dataset(ref, report):
    inputs = ref / "Analysis/Training/data_base_code_part"
    raw = ref / "Measurements/Portable_Raman_database"
    benchmark = ref / "Analysis/figure4_benchmark/outputs"
    manifest = json.loads((benchmark / "run_manifest.json").read_bytes())
    hashes = report["sha256"] = {}
    for name in ("split_manifest.csv", "benchmark_dataset.npz", "test_predictions.csv"):
        hashes[name] = digest(benchmark / name)
    check(hashes["benchmark_dataset.npz"] == manifest["dataset_sha256"]
          and hashes["split_manifest.csv"] == manifest["split_manifest_sha256"], "Wrong Figure 4 split")
    sources = {}
    axis = None
    for name in CLASSES:
        datafile = inputs / f"training_spectra_{name}_baseline_raw.npy"
        hashes[datafile.name] = digest(datafile)
        check(hashes[datafile.name] == manifest["data_files"][datafile.name], "Wrong source data")
        spectra = np.load(datafile)
        stem = name.replace("methylene", "mythylene")  # spelling in archived filenames
        log, dark = raw / f"Database_{stem}.txt", raw / f"dark_{stem}.txt"
        hashes[log.name], hashes[dark.name] = digest(log), digest(dark)
        a, processed = paired(log, dark)
        with datafile.with_suffix(".csv").open(encoding="utf-8-sig") as stream:
            header = np.fromstring(stream.readline().strip(), sep=",")
        # Export headers differ from the instrument table above 2916 cm^-1.
        # Use the original dark file coordinates verified against the live factory table.
        factory = json.loads(Path(__file__).with_name("raman").joinpath("axis.json").read_bytes())
        check(np.array_equal(a, factory), "Unexpected instrument axis")
        delta = float(np.abs(a[90:] - header).max())
        report.setdefault("csv_header_max_delta_cm_1", {})[name] = delta
        check(delta < .1, "CSV does not match detector axis within 0.1 cm^-1")
        check(axis is None or np.array_equal(axis, a), "Source axes differ")
        axis = a
        check(np.allclose(processed, spectra, atol=0.001, rtol=0), "Detector preprocessing mismatch")
        sources.update({f"{name}:{i}": row for i, row in enumerate(spectra)})
    with np.load(benchmark / "benchmark_dataset.npz") as archive:
        x, labels = archive["x_raw"], archive["y_all"]
    rows = read_csv(benchmark / "split_manifest.csv")
    check(x.shape == (2356, 1958) and labels.shape == (2356, 4)
          and len(set(r["sample_id"] for r in rows)) == len(rows) == len(x), "Unexpected archive")
    owners, pure = {}, set()
    for i, row in enumerate(rows):
        ids = row["source_ids"].split(";")
        for key in ids:
            check(key in sources and owners.setdefault(key, row["split"]) == row["split"],
                  "Unknown or overlapping sources")
        check([int(row["label_" + name]) for name in CLASSES] == labels[i].tolist()
              == [int(name in {k.split(":")[0] for k in ids}) for name in CLASSES], "Class mismatch")
        if row["kind"] == "pure":
            check(len(ids) == 1 and np.array_equal(sources[ids[0]], x[i]), "Pure spectrum mismatch")
            pure.add(ids[0])
    check(pure == set(sources) and len(pure) == 456, "Incomplete sources")
    splits = [np.flatnonzero([r["split"] == part for r in rows]) for part in ("train", "val", "test")]
    check(list(map(len, splits)) == [1649, 235, 472], "Unexpected partition sizes")
    report["sources"] = len(pure)
    report["split"] = dict(zip(("train", "validation", "test"), map(len, splits)))
    return x, labels[:, :3], rows, axis, splits


def old_peaks(x):
    return np.stack([legacy.peak_features(r) for r in x])


def fit(x, y, train, val, peaks, basis=None):
    # The two refits share selection, PCA size, scaling, C/gamma grid and random seed.
    scaler = StandardScaler().fit(x[train])
    pca = PCA(n_components=20, random_state=SEED).fit(scaler.transform(x[train]))
    bundle = dict(scaler=scaler, pca=pca, models=[])
    if basis is not None:
        bundle["projection"] = np.linalg.pinv(basis)
    features, errors = v2.project(x[train], bundle, peaks)
    bundle["recon_limit"] = float(np.max(errors))  # flag extrapolation beyond training residuals
    fs = bundle["feature_scaler"] = StandardScaler().fit(features)
    tx = fs.transform(features)
    vx = fs.transform(v2.project(x[val], bundle, peaks)[0])
    selection = {}
    for j, target in enumerate(v2.TARGETS):
        best = -1
        for c in (0.1, 1., 10., 100.):
            for gamma in ("scale", .01, .1):
                params = dict(kernel="rbf", C=c, gamma=gamma, class_weight="balanced", random_state=SEED)
                model = SVC(**params).fit(tx, y[train, j])
                f1 = f1_score(y[val, j], model.predict(vx), zero_division=0)
                if f1 > best:
                    best, chosen = f1, params
        # Match the existing benchmark's libsvm score convention under pinned sklearn 1.8.
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="The .*probability.* parameter was deprecated", category=FutureWarning)
            model = SVC(**chosen, probability=True).fit(tx, y[train, j])
        selection[target] = dict(**chosen, validation_margin_f1=best)
        bundle["models"].append(model)
    return bundle, selection


def benchmark_predictions(ref, rows, labels):
    saved = read_csv(ref / "Analysis/figure4_benchmark/outputs/test_predictions.csv")
    index = {row["sample_id"]: row for row in saved if row["model"] == "PCA-SVM"}
    result = []
    for row, label in zip(rows, labels, strict=True):
        record = index[row["sample_id"]]
        check([int(record["true_" + t]) for t in v2.TARGETS] == label.tolist(), "Baseline label mismatch")
        result.append([float(record["prob_" + t]) for t in v2.TARGETS])
    return np.array(result)


def deployed_v1(x):
    # Live legacy weights may share training sources with Figure 4. Descriptive comparison only.
    predict = legacy.svm_predictor(legacy.verified_files("pca_svm"))
    return np.array([s if s is not None else [np.nan]*3 for s, _ in map(predict, x)])


def metrics(y, scores, threshold, rows):
    valid = np.isfinite(scores).all(1)
    pred = scores >= threshold
    exact = (y == pred).all(1) & valid
    multi = y.sum(1) >= 2
    weak = np.array([r["kind"] == "low_r6g_mb" for r in rows])
    pure = np.array([r["kind"] == "pure" for r in rows])
    blank = ~y.any(1)
    out = dict(n=len(y), rejected=int((~valid).sum()), correct=int(exact.sum()), threshold=threshold,
               per_target={}, exact_rate=float(exact.mean()))
    if valid.all() and len(np.unique(y, axis=0)) > 1:
        out["macro_average_precision"] = float(average_precision_score(y, scores, average="macro"))
    if multi.any():
        out.update(multi_correct=int(exact[multi].sum()), multi_n=int(multi.sum()),
                   multi_exact=float(exact[multi].mean()))
    if weak.any():
        out.update(weak_r6g_hits=int(pred[weak, 0].sum()), weak_n=int(weak.sum()),
                   weak_recall=float(pred[weak, 0].mean()))
    if blank.any():
        out.update(water_fp=int(pred[blank].any(1).sum()), water_n=int(blank.sum()))
    if pure.any():
        out["pure_correct"] = int(exact[pure].sum())
    if valid.any():
        p, r, f, _ = precision_recall_fscore_support(y[valid], pred[valid], average=None, zero_division=0)
        out["accepted_macro_f1"] = float(f.mean())
        for j, name in enumerate(v2.TARGETS):
            out["per_target"][name] = dict(precision=float(p[j]), recall=float(r[j]), f1=float(f[j]))
    return out


def evaluate(out, ref, title, x, axis, y, rows, model, control, report, plain=None):
    aligned = v2.align(x, axis)
    scores, errors = v2.score(aligned, model)
    reasons = v2.quality(aligned, errors, model)
    valid = np.array([not reason for reason in reasons])
    results = {}
    if title == "figure4":
        results["figure4_archived"] = (benchmark_predictions(ref, rows, y), 0.5)
        results["legacy_refit"] = (v2.score(x, control, old_peaks)[0], 0.5)
        results["axis_only"] = (v2.score(aligned, plain)[0], 0.5)
    results["v2_matched"] = (scores, 0.5)
    results["installed_v1"] = (deployed_v1(x), 0.4)
    results["candidate_v2"] = (np.where(valid[:, None], scores, np.nan), v2.THRESHOLD)
    report[title] = {}
    with (out / (title + "_predictions.csv")).open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["model", "sample_id", "kind", "sources", "ratios", *v2.TARGETS,
                         "score_r6g", "score_mb", "score_adenine", "threshold", "rejected", "reason"])
        for name, (pred, threshold) in results.items():
            res = report[title][name] = metrics(y, pred, threshold, rows)
            print(title, name, {k:v for k,v in res.items() if k != "per_target"}, flush=True)
            for row, truth, probs, reason in zip(rows, y, pred, reasons, strict=True):
                writer.writerow([name, row["sample_id"], row["kind"], row["source_ids"], row["ratios"],
                                 *truth, *[s if np.isfinite(s) else "" for s in probs],
                                 threshold, int(not np.isfinite(probs).all()),
                                 reason if name == "candidate_v2" else ""])


def external(ref, report):
    # Separate acquisition sessions, not independent preparations or measured mixtures.
    folder = ref / "Analysis/Training/pure_only_20260923/data_r6g_20260922"
    record = json.loads((folder / "r6g_quality_report.json").read_bytes())
    darkfile = ref / "Measurements/dark_measurements/dark_20260922_165331_762.txt"
    check(digest(darkfile) == record["dark_sha256"], "Holdout dark mismatch")
    a, dark = np.loadtxt(darkfile, skiprows=4, usecols=(1, 2)).T
    scan = ref / "Measurements/scan_sessions/2d_scan_20260922_164646_611"
    ids, points = [], []
    for p in record["points"]:
        if p["phase"] == "XY" and p["accepted"]:
            name = f"point_{p['point_id']:04d}"
            data = json.loads((scan / (name + ".json")).read_bytes())
            row, reason = v2.correct(data["intensity"], dark)
            check(row is not None, reason)
            ids.append(name)
            points.append(row)
    report["r6g_xy_excluded"] = len(record["points"]) - len(points)
    yield "r6g_xy", np.array(points), a, 0, ids
    base = ref / "Measurements/portable_raman_test_data"
    a, dark = np.loadtxt(base / "dark_20260513_150739.txt", skiprows=4, usecols=(1, 2)).T
    saved = np.load(ref / "Analysis/Training/Training_data/training_spectra_adenine_baseline_raw.npy")
    valid, ids, excluded = [], [], {}
    frames = detector_log(base / "laser_log_20260513_150549.txt")
    for i, (raw, expected) in enumerate(zip(frames, saved, strict=True)):
        row, reason = v2.correct(raw, dark)
        if reason:
            excluded[str(i)] = reason
            continue
        check(np.allclose(row, expected, atol=.001, rtol=0), "Holdout adenine mismatch")
        valid.append(row)
        ids.append(f"row_{i}")
    report["adenine_excluded"] = excluded
    report["adenine_note"] = "File label only. Confirm sample identity before interpreting any result."
    yield "adenine_archive_label", np.array(valid), a, 2, ids


@threadpool_limits.wrap(limits=2)
def train(root, out):
    ref = root / "Portable_Raman_Reference_Data/Research_20261027"
    legacy.MODELS = root / "Machine_Learning/models"
    report = dict(version=v2.VERSION, sklearn=sklearn.__version__, numpy=np.__version__,
                  seed=SEED, grid=[330, 3200, 2], centers=v2.CENTERS, targets=v2.TARGETS)
    x, y, rows, axis, (tx, vx, test) = dataset(ref, report)
    print("Verified 456 paired spectra and source-disjoint partitions.", flush=True)
    control, report["control_selection"] = fit(x, y, tx, vx, old_peaks)
    aligned = v2.align(x, axis)
    plain, report["axis_selection"] = fit(aligned, y, tx, vx, v2.peak_features)
    basis = np.stack([aligned[[i for i in tx if rows[i]["kind"] == "pure"
                              and rows[i]["classes"] == name]].mean(0) for name in CLASSES])
    augmented, report["reference_selection"] = fit(aligned, y, tx, vx, v2.peak_features, basis)
    candidates = {"axis_only": plain, "axis_plus_references": augmented}
    validation = {name: float(f1_score(y[vx], v2.score(aligned[vx], model)[0] >= v2.THRESHOLD,
                                       average="macro")) for name, model in candidates.items()}
    report["validation_macro_f1"] = validation
    report["selected"] = max(validation, key=validation.get)
    bundle = candidates[report["selected"]]
    # Single-class or mixed rows must match at least one training reference as
    # well as the least similar training row. Round outwards for float32 BLAS.
    bundle["references"] = v2.unit_shapes(basis)
    limit = float(v2.similarity(aligned[tx], bundle).min()) - 1e-6
    report["min_similarity"] = bundle["min_similarity"] = limit
    report["validation_shape_rejections"] = int((v2.similarity(aligned[vx], bundle) < limit).sum())
    print("Validation:", validation, "selected", report["selected"], flush=True)
    bundle.update(version=v2.VERSION, grid=v2.GRID, targets=v2.TARGETS, threshold=v2.THRESHOLD)
    out.mkdir(parents=True, exist_ok=False)
    path = out / "model.joblib"
    joblib.dump(bundle, path, compress=3)
    report["sha256"]["model.joblib"] = digest(path)
    report["recon_limit"] = bundle["recon_limit"]
    print("Frozen:", digest(path), flush=True)
    evaluate(out, ref, "figure4", x[test], axis, y[test], [rows[i] for i in test], bundle, control, report, plain)
    for kind, data, a, j, ids in external(ref, report):
        check(not set(map(bytes, data)) & set(map(bytes, x)), "Repeated spectra in external session")
        labels = np.zeros((len(data), 3), dtype=int)
        labels[:, j] = 1
        info = [dict(sample_id=i, kind="pure", source_ids=kind, ratios=1) for i in ids]
        evaluate(out, ref, kind, data, a, labels, info, bundle, control, report)
    (out / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Portable Raman data root")
    parser.add_argument("--out", type=Path, required=True, help="A new output directory")
    args = parser.parse_args()
    train(args.root, args.out)
