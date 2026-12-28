"""Fixed three-class control release. A retraining run cannot publish a model."""
import csv
import hashlib
import json
from pathlib import Path
import subprocess
from uuid import uuid4

from .machine_learning import PYTHON
from .ml_pure import LABELS, VERSION as REFERENCE_VERSION

ML = Path(__file__).resolve().parents[2] / "Machine_Learning"
EXP = ML / "experiments" / "pure_baseline_v1"
MODEL_FOLDER = ML / "models" / "pure_baseline_v1"
VERSION = "pure-300ms-baseline-v1"
RELEASE_HASH = "269611ee426370f27523d759d11568ece8c2a397f57f18fa2cf9994b52a61ede"
METRICS_HASH = "7ee7f76eefa713873663995c0815f8a11c17b5c359a45834389037482199e52e"
TRAINER_HASH = "c103ca827aa5ec9f5d2c7ad191985415d9a06c8b102d24b5d0274f2aafb16e37"
SPLIT_HASH = "799034c0331067ada76de8dafbc5465cc49bc04821eb398d70d1a9ea650bdfe8"
KEYS = ("pca_svm", "deepcnn", "ramanformer")


def digest(path):
    if not path.is_file() or path.resolve() != path:
        raise ValueError(f"Check the baseline file {path.name}.")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_run(folder, live):
    metrics = folder / "metrics.json"
    reference = ML / "experiments" / "pure_300ms_v2_2_20261228" / "run_01"
    if ((live and digest(metrics) != METRICS_HASH) or digest(folder / "split.csv") != SPLIT_HASH
            or digest(reference / "split.csv") != SPLIT_HASH):
        raise ValueError("Check the baseline metrics and V2.2 split.")
    run = json.loads(metrics.read_bytes())
    if (run["version"] != VERSION or tuple(run["classes"]) != LABELS or run["reference_version"] != REFERENCE_VERSION
            or run["sources"] != json.loads((reference / "metrics.json").read_bytes())["sources"]
            or run["split_sha256"] != SPLIT_HASH or run["split"] != dict(train=3600, validation=1200, test=1200)):
        raise ValueError("The two model families require identical inputs and grid splits.")
    for path, count in ((folder / "evaluation", 3600), (folder / "refit", 6000)):
        file = path / "manifest.json"
        if live and count == 6000:
            if digest(file) != RELEASE_HASH or digest(MODEL_FOLDER / "manifest.json") != RELEASE_HASH:
                raise ValueError("The live controls differ from the refit.")
            path = MODEL_FOLDER
        spec = json.loads(file.read_bytes())
        if (spec["version"] != VERSION or spec["training_points"] != count or tuple(spec["labels"]) != LABELS
                or spec["selection"] != run["selection"]
                or any(digest(path / name) != spec["sha256"][name]
                       for name in ("pca_svm.joblib", "deepcnn.pt", "ramanformer.pt"))):
            raise ValueError("Check the three pure baseline weights.")
    # Ensure the saved holdout predictions correspond to the exact V2.2 measurements.
    with (folder / "predictions.csv").open(encoding="utf-8-sig", newline="") as f, (
            reference / "predictions.csv").open(encoding="utf-8-sig", newline="") as g:
        rows = list(csv.DictReader(f))
        for a, b in zip(rows, csv.DictReader(g), strict=True):
            if (any(a[k] != b[k] for k in ("sha256", "label", "dark_sha256", "session", "point"))
                    or any(a[k] not in LABELS for k in KEYS)):
                raise ValueError("Baseline and V2.2 holdout rows differ.")
    if len(rows) != 1200 or any(run["holdout"][k]["correct"] != sum(r[k] == r["label"] for r in rows)
                                for k in KEYS):
        raise ValueError("Invalid control accuracy counts.")
    return dict(holdout=run["holdout"], selection=run["selection"], folder=folder.relative_to(ML).as_posix())


def controls(mode):
    if mode == "Review":
        return check_run(EXP / "run_01", True)
    trainer = EXP / "train_pure_baselines.py"
    if mode != "Retrain" or digest(trainer) != TRAINER_HASH:
        raise ValueError("Check the baseline training protocol.")
    folder = EXP / ("candidate_" + uuid4().hex)
    try:
        subprocess.run([str(PYTHON), "-I", "-B", "-X", "utf8", str(trainer), "--out", str(folder)],
                       check=True, timeout=5400, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (subprocess.SubprocessError, OSError) as exc:
        raise ValueError("Baseline fit failed. Live models unchanged. Check " + str(folder)) from exc
    return check_run(folder, False)
