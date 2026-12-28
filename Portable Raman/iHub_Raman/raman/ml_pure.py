"""Read-only scan selection and pure-sample results for the Raman iHub service."""
import csv
from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4

from . import machine_learning as ml
from .capabilities import PURE_COMPARE
from .session_names import valid_session
from .transfer import _link

VERSION = "pure-300ms-20261228-v2.2"
LABELS = ("R6G", "Methylene_Blue", "DI_Water")
MODELS = ("pca_svm", "cnn", "transformer")
DISPLAY = dict(zip(MODELS, ("PCA-SVM", "CNN", "Transformer")))
ALIASES = {k + suffix: k for k in MODELS for suffix in ("", "_v2")}
REFERENCE = "@reference"
# Keep Campaign 06's quick, three-grid reference option. All 15 scans were used in the refit.
PREFIXES = ("R6G", "MB", "DI_Water")
TRAINING_GRIDS = tuple(
    f"{prefix}_Raw_Data_High_300ms_20x20_2026_12_{28 if prefix == 'DI_Water' and i > 1 else 27}_{i:02}"
    for i in range(1, 6) for prefix in PREFIXES
)
GRIDS = TRAINING_GRIDS[:len(LABELS)]
TRAINING_POINTS = 400 * len(TRAINING_GRIDS)
WORKER = Path(__file__).with_name("ml_pure_worker.py")


def _safe_dir(folder):
    if not folder.is_dir() or _link(folder):
        raise ValueError("Raman analysis requires plain local folders without links.")


def select(root, sid):
    if not valid_session(sid):
        raise ValueError("Enter an exact completed High 300 ms scan name.")
    db = root.parent / "Data_Base"
    parents = [root]
    if os.path.lexists(db):
        _safe_dir(db)
        parents.extend(db / label for label in LABELS)
    matches = []
    for parent in parents:
        if os.path.lexists(parent):
            _safe_dir(parent)
            if os.path.lexists(parent / sid):
                _safe_dir(parent / sid)
                matches.append(parent / sid)
    if len(matches) != 1:
        raise ValueError("Need one unique folder name in sessions or the three Data_Base sample folders.")
    return matches[0]


def _analyze(root, sid, model):
    names = MODELS if model == PURE_COMPARE else (model,)
    reference = model == PURE_COMPARE and sid == REFERENCE
    batches, groups = [], []
    for index, scan in enumerate(GRIDS if reference else (sid,)):
        folder = select(root, scan)
        frames = ml.read_frames(folder.parent, scan, v2=True)
        if reference and (folder.parent != root.parent / "Data_Base" / LABELS[index]
                          or len(frames["points"]) != 400):
            raise ValueError("The three original 400-point reference grids are required.")
        if not frames["calibrated"] or any(p["power"] != "HIGH" or p["integration_ms"] != 300
                                           for p in frames["metadata"]):
            raise ValueError("This release requires a calibrated High 300 ms scan with a matching dark.")
        # Keep IDs, labels and positions out of the classifier input.
        batches.extend(ml.inference_batches(frames))
        groups.append((scan, frames))
    data = ml._run_worker(model, batches, WORKER)
    if (not isinstance(data, dict) or data.get("version") != VERSION
            or not isinstance(data.get("rows"), list)
            or len(data["rows"]) != sum(len(f["points"]) for _, f in groups)):
        raise ValueError("Incorrect model version or point count.")
    results = iter(data["rows"])
    rows, lines = [], [f"{VERSION} | High 300 ms | pure samples only | trained on {TRAINING_POINTS:,} spectra"]
    lines.append("V2.2 screening requires all three models to agree and the sample to pass spectral checks.")
    if reference or sid in TRAINING_GRIDS:
        replay_count = sum(len(f["points"]) for _, f in groups)
        lines.append(f"Training data replay ({replay_count:,} spectra). No independent accuracy estimate.")
    for scan, frames in groups:
        counts = {n: [0, 0, 0] for n in names}
        review = 0
        for meta in frames["metadata"]:
            row = next(results)
            if not isinstance(row, dict) or not isinstance(row.get("reason"), str):
                raise ValueError("Invalid model response.")
            reason, labels = row["reason"], row.get("labels")
            if (not isinstance(labels, dict) or (not (reason and not labels) and set(labels) != set(names))
                    or any(y not in LABELS for y in labels.values())):
                raise ValueError("Invalid pure model labels.")
            review += bool(reason)
            pos = meta["position_mm"] or {}
            record = dict(session=scan, point=meta["xy_index"], x_mm=pos.get("X"), y_mm=pos.get("Y"),
                          z_mm=pos.get("Z"), version=VERSION, power=meta["power"],
                          integration_ms=meta["integration_ms"], offset_cm_1=frames["calibration_offset"],
                          screening=reason or "PASS")
            for n in names:
                if not reason:
                    counts[n][LABELS.index(labels[n])] += 1
                record[n] = labels.get(n, "")
                record[n + "_screened"] = "REVIEW" if reason else labels[n]
            rows.append(record)
        lines.append(f"{scan}\n{len(frames['points'])} points | {review} review | counts R6G / MB / DI Water")
        for n in names:
            lines.append(f"{DISPLAY[n]}  " + " / ".join(map(str, counts[n])))
    return rows, lines


def predict(model, root, sid):
    name = ALIASES[model]
    rows, lines = _analyze(root, sid, name)
    points = []
    for row in rows:
        passed = row["screening"] == "PASS"
        points.append(dict(point=row["point"], scores=[], candidates=[row[name]] if passed else [],
                           reason="" if passed else row["screening"]))
    return dict(model=model, session_id=sid, targets=list(LABELS), points=points, message="\n".join(lines))


def compare(root, sid):
    rows, lines = _analyze(root, sid, PURE_COMPARE)
    folder = root.parent / "Machine_Learning" / "comparisons"
    filename = "pure_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8] + ".csv"
    path = folder / filename
    try:
        _safe_dir(folder.parent)
        folder.mkdir(exist_ok=True)
        _safe_dir(folder)
        with path.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    except OSError as exc:
        raise ValueError("Could not save the local comparison CSV.") from exc
    lines.append(f"CSV on the Raman PC: {path}")
    return dict(session_id=sid, point_count=len(rows), rejected=sum(r["screening"] != "PASS" for r in rows),
                report_file=path.relative_to(root.parent).as_posix(), message="\n".join(lines))
