"""Isolated 07 CPU worker. One request per step and no access to the instrument."""
import contextlib
import csv
import hashlib
import io
import json
from pathlib import Path
import sys

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
ML = ROOT / "Machine_Learning"
RELEASE = "pure_300ms_v2_2_20261228"
EXP = ML / "experiments" / RELEASE
ARCHIVE = EXP / "run_01"
LIVE = ML / "models" / RELEASE
METRICS_HASH = "9293fc820b999e7ce0295a2c8d1cde1f8046c505a9c3cdb8a0212f1c71462b0f"
EVAL_HASH = "0a7f1f04b9dcf23698f55e14ee27923cc59d24bd9cd49acd23f5c1a835ce26e0"
FINAL_HASH = "89a87cc8a3ea0a23204f2621797ccc88c91e89a084889fc6190e039bab6ba482"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    check(path.resolve(strict=True) == path and path.is_file(), f"Check {path.name}.")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_bundle(folder, expected_hash, count):
    manifest = folder / "manifest.json"
    check(digest(manifest) == expected_hash, f"Unexpected {folder.name} manifest.")
    spec = json.loads(manifest.read_bytes())
    files = {"pca_svm.joblib", "cnn.pt", "transformer.pt"}
    check(spec["training_points"] == count and set(spec["sha256"]) == files
          and all(digest(folder / f) == spec["sha256"][f] for f in files),
          f"Check the three {folder.name} models.")
    return spec


def training_data():
    file = ARCHIVE / "metrics.json"
    check(digest(file) == METRICS_HASH, "V2.2 training record changed.")
    recorded = json.loads(file.read_bytes())
    for name, expected in recorded["code_sha256"].items():
        if name in ("train_v22.py", "reject_v22.py"):
            parent = EXP
        elif name == "train_pure_300ms.py":
            parent = EXP.parent / "pure_300ms_20261228"
        else:
            parent = APP / "raman"
        check(digest(parent / name) == expected, f"V2.2 protocol changed in {name}.")
    sources = recorded["sources"]
    check(len(sources) == 15, "Expected the 15 V2.2 scans.")
    for sid, src in sources.items():
        folder = ROOT / "Data_Base" / src["label"] / sid
        check(digest(folder / "completion.json") == src["completion_sha256"],
              f"Scan has changed: {sid}")
    return recorded


def prepare_spectra(recorded):
    sys.path[:0] = [str(EXP), str(APP)]
    import train_v22 as trainer
    trainer.torch.set_num_threads(4)
    trainer.torch.set_num_interop_threads(1)
    trainer.torch.use_deterministic_algorithms(True)
    trainer.np.random.seed(trainer.SEED)
    x, features, y, groups, meta, sources, parts = trainer.load()
    check(x.shape == (6000, 1436) and sources == recorded["sources"],
          "The processed spectra differ from the V2.2 inputs.")
    return trainer, x, features, y, groups, meta, parts


def split_grids(meta, parts, recorded):
    check({key: len(values) for key, values in parts.items()} == recorded["split"],
          "Unexpected train/validation/test sizes.")
    with (ARCHIVE / "split.csv").open(encoding="utf-8-sig", newline="") as f:
        for row, saved in zip(meta, csv.DictReader(f), strict=True):
            check({k: str(v) for k, v in row.items()} == saved,
                  f"Input mismatch at {row['session']} point {row['point']}.")
    return tuple(parts[name] for name in ("train", "validation", "test"))


def score(t, weights, x, features, y, meta, ids, csv_file, *, original=None):
    pred, audit = t.predict(*weights, x[ids], features[ids])
    rows = t.export([meta[i] for i in ids], pred, audit)
    if original is None:
        # Compare each spectrum, each vote and the joint decision, not just accuracy.
        with csv_file.open(encoding="utf-8-sig", newline="") as f:
            for row, saved in zip(rows, csv.DictReader(f), strict=True):
                check(all(row[k] == saved[k] for k in ("sha256", "label", *t.NAMES, "screening")),
                      f"Replay differs at {row['session']} point {row['point']}.")
    else:
        before, gates = t.predict(*original, x[ids], features[ids])
        check(all(t.np.array_equal(before[m], pred[m]) for m in t.NAMES) and gates == audit,
              "The evaluation models did not survive reload.")
        t.save_csv(csv_file, list(rows))
    return t.summarize(y[ids], pred, audit)


def summary(result):
    stats = result["by_class"].values()
    n = sum(r["points"] for r in stats)
    passed = sum(r["accepted"] for r in stats)
    return f"{passed:,}/{n:,} passed, {n - passed:,} for review"


def pipeline(mode, report=None):
    """Pause at every yield. Only the next linked iHub operation can advance the run."""
    from datetime import datetime
    from uuid import uuid4

    check(mode in ("Review", "Retrain"), "Use Review or Retrain.")
    fit = mode == "Retrain"
    recorded = training_data()
    heading = "V2.2 | New candidate" if fit else "V2.2 | Training review | No training"
    yield f"{heading}\n15 grids, High 300 ms. R6G, MB and DI water, 5 grids of 400 each."

    t, x, features, y, groups, meta, parts = prepare_spectra(recorded)
    yield (f"{heading}\nPaired dark subtraction, detector checks, baseline removal, "
           "calibrated interpolation and per-spectrum min-max scaling.\n"
           "6,000 x 1,436 values, 330 to 3,200 cm^-1 in 2 cm^-1 steps. All 15 input hashes match.")

    train, val, test = split_grids(meta, parts, recorded)
    out = ARCHIVE
    if fit:
        out = EXP / ("candidate_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex)
        out.mkdir()
        t.save_csv(out / "split.csv", meta)
    yield (f"{heading}\nWhole grids, no shared source measurements or darks between splits.\n"
           "Train 3,600 (02-04 each). Validate 1,200 (R6G/MB 01, water 05). "
           "Test 1,200 (R6G/MB 05, water 01).")

    logs, states, choice = {}, {}, {}
    if not fit:
        verify_bundle(out / "evaluation", EVAL_HASH, len(train))
        logs = json.loads((out / "selection.json").read_bytes())
    validation = (x[val], y[val])
    if fit:
        pack, logs["pca_svm"] = t.base.fit_svm(x[train], y[train], validation=validation)
        pack.update(version=t.qc.VERSION, water_qc=t.qc.fit_blank(features[train], y[train], groups[train]))
    svm = logs["pca_svm"]
    params = choice["pca_svm"] = svm["selected"]
    check(params == max(svm["history"], key=lambda r: r["macro_f1"])["params"], "SVM selection differs.")
    yield (f"{heading}\nPCA-SVM | 20 components and spectral features, RBF kernel. "
           f"{len(svm['history'])} validation trials. C={params['C']}, gamma={params['gamma']}.\n"
           "Water QC uses the training grids only.")

    for name in ("cnn", "transformer"):
        if fit:
            states[name], logs[name] = t.base.fit_net(name, x[train], y[train], validation=validation)
        row = logs[name]
        best = max(row["history"], key=lambda r: (r["val_macro_f1"], -r["val_loss"]))
        epoch = choice[name] = row["selected_epoch"]
        check(epoch == best["epoch"], f"Check {name} validation history.")
        yield (f"{heading}\n{'CNN' if name == 'cnn' else 'Transformer'} | Same 3,600 training spectra. "
               f"Epoch {epoch} of {len(row['history'])} selected. "
               f"Validation macro F1 {best['val_macro_f1']:.4f}.")

    original = None
    if fit:
        original = (pack, states)
        t.save_json(out / "selection.json", logs)
        t.save(out / "evaluation", pack, states, len(train))
    else:
        check(choice == recorded["selection"], "Selection differs from the training record.")
        verify_bundle(out / "evaluation", EVAL_HASH, len(train))
    weights = t.restore(out / "evaluation")
    valid = score(t, weights, x, features, y, meta, val, out / "validation.csv", original=original)
    hold = score(t, weights, x, features, y, meta, test, out / "predictions.csv", original=original)
    if fit:
        t.save_json(out / "validation.json", valid)
        t.save_json(out / "metrics.json", dict(
            version=t.qc.VERSION, classes=t.CLASSES, seed=t.SEED, selection=choice,
            sources=recorded["sources"], split=recorded["split"], holdout=hold,
            code_sha256={**recorded["code_sha256"], Path(__file__).name: digest(Path(__file__))},
            software=dict(python=sys.version, numpy=t.np.__version__, sklearn=t.base.sklearn.__version__,
                          torch=str(t.torch.__version__)),
            interpretation="Retrospective whole-grid split. Refit includes all scans. Candidate only."))
    else:
        check(valid == json.loads((out / "validation.json").read_bytes())
              and hold == recorded["holdout"], "V2.2 evaluation metrics changed.")
    votes = " | ".join(f"{title} {hold['classifiers'][m]['accuracy']:.2%}"
                       for m, title in zip(t.NAMES, ("SVM", "CNN", "Transformer"), strict=True))
    yield (f"{heading}\nValidation: {summary(valid)}.\nRetrospective holdout: {summary(hold)}.\n"
           f"Raw accuracy: {votes}. No external test samples.")

    ids = t.np.arange(len(meta))
    if fit:
        _, replay = t.fit_and_check(out, x, features, y, groups, meta, ids, ids, choice=choice)
        t.save_json(out / "replay_metrics.json", replay)
        verify_bundle(out / "refit", digest(out / "refit" / "manifest.json"), len(ids))
        result = f"Candidate only. Live models unchanged.\n{out}"
    else:
        verify_bundle(out / "refit", FINAL_HASH, len(ids))
        verify_bundle(LIVE, FINAL_HASH, len(ids))
        replay = score(t, t.restore(LIVE), x, features, y, meta, ids, out / "training_replay.csv")
        check(replay == json.loads((out / "replay_metrics.json").read_bytes()),
              "Training replay metrics changed.")
        result = "All three live model files match the full refit."
    if report is not None:
        report.update(mode=mode, selection=choice, validation=valid, holdout=hold, replay=replay,
                      folder=out.relative_to(ML).as_posix())
    yield (f"{heading}\n15 grids | 6,000 spectra | 2,000 per class\n"
           f"Train 3,600 | Validate 1,200 | Test 1,200\n"
           f"Retrospective holdout: {summary(hold)}\n{votes}\n"
           f"Full refit | In-sample replay: {summary(replay)}\n{result}")


def main():
    sys.path.insert(0, str(APP))
    from raman.capabilities import TRAINING_STEPS
    report = {}
    if len(sys.argv) == 3:
        from raman.ml_advanced import parse_settings
        from raman.ml_advanced_fit import pipeline as custom_pipeline
        check(sys.argv[1] == "Retrain", "Advanced settings require Retrain.")
        steps = custom_pipeline(sys.modules[__name__], parse_settings(sys.argv[2]), report)
    else:
        steps = pipeline(sys.argv[1], report)
    for expected in TRAINING_STEPS:
        op = sys.stdin.readline()
        if not op:
            return
        try:
            check(op.strip() == expected, "Incorrect training step.")
            with contextlib.redirect_stdout(io.StringIO()):
                message = next(steps)
            print(json.dumps(dict(step=expected, message=message, report=report), allow_nan=False), flush=True)
        except Exception as exc:
            print(json.dumps(dict(error=f"{expected}: {type(exc).__name__}: {str(exc)[:180]}")), flush=True)
            return


if __name__ == "__main__":
    main()
