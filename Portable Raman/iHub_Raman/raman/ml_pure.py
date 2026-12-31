"""Read-only scan selection and pure-sample results for the Raman iHub service."""
import csv
from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4

from . import machine_learning as ml
from .ml_benchmark import benchmark
from .capabilities import PURE_COMPARE
from .session_names import valid_session
from .transfer import _link

VERSION = "pure-300ms-20261228-v2.2"
LABELS = ("R6G", "Methylene_Blue", "DI_Water")
MODELS = ("pca_svm", "cnn", "transformer")
DISPLAY = dict(zip(MODELS, ("PCA-SVM", "CNN", "Transformer")))
ALIASES = {k + suffix: k for k in MODELS for suffix in ("", "_v2")}
REFERENCE = "@reference"
TITLES = dict(zip(LABELS, ("R6G", "MB", "DI Water")))
TRUTHS = {**{k: k for k in LABELS}, **{v: k for k, v in TITLES.items()}, "Unknown": "", "": ""}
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


def scan_parents(root):
    """The picker and typed names must search the same fixed, local folders."""
    if os.path.lexists(root):
        _safe_dir(root)
        yield "sessions", root
    for source in ("Data_Base", "Test_Data"):
        base = root.parent / source
        if not os.path.lexists(base):
            continue
        if source == "Test_Data" and (not base.is_dir() or _link(base)):
            continue
        _safe_dir(base)
        for label in (LABELS + ("R6G_MB",) if source == "Test_Data" else LABELS):
            parent = base / label
            if source == "Test_Data" and (not parent.is_dir() or _link(parent)):
                continue
            if os.path.lexists(parent):
                _safe_dir(parent)
                yield source, parent


def select(root, sid):
    if not valid_session(sid):
        raise ValueError("Enter an exact completed High 300 ms scan name.")
    matches = []
    for _, parent in scan_parents(root):
        if os.path.lexists(parent / sid):
            _safe_dir(parent / sid)
            matches.append(parent / sid)
    if len(matches) != 1:
        raise ValueError("Choose a unique scan name in sessions, Test_Data or Data_Base.")
    return matches[0]


def scan_source(folder):
    if folder.parent.parent.name == "Test_Data":
        return "Test_Data"
    return "Training replay" if folder.name in TRAINING_GRIDS else "Other scans"


def selection(root, entries):
    """Validate one to three unique local session names. Never infer test labels from names."""
    if not isinstance(entries, (tuple, list)) or not 1 <= len(entries) <= 3:
        raise ValueError("Choose one to three scan folders.")
    pairs, seen = [], set()
    for pair in entries:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError("Expected a scan name and ground truth.")
        sid, truth = pair
        if not isinstance(sid, str) or not isinstance(truth, str) or truth not in TRUTHS:
            raise ValueError("Choose R6G, MB, DI Water or Unknown for each scan.")
        label = TRUTHS[truth]
        if not sid:
            if label:
                raise ValueError("A labeled row needs a folder.")
            continue
        if sid.casefold() in seen:
            raise ValueError("Choose each scan only once.")
        seen.add(sid.casefold())
        try:
            folder = select(root, sid)
        except OSError as exc:
            raise ValueError("Cannot read the scan folder.") from exc
        if sid in TRAINING_GRIDS and label and label != LABELS[TRAINING_GRIDS.index(sid) % len(LABELS)]:
            raise ValueError(f"{sid} has a different training label. Check ground truth.")
        pairs.append((folder.name, label))
    if not pairs:
        raise ValueError("Select at least one completed scan.")
    return pairs


def _analyze(root, sid, model, *, selected=None, on_batches=None):
    names = MODELS if model == PURE_COMPARE else (model,)
    reference = model == PURE_COMPARE and sid == REFERENCE
    batches, groups = [], []
    entries = list(zip(GRIDS, LABELS)) if reference else (selected or [(sid, "")])
    for index, (scan, truth) in enumerate(entries):
        folder = select(root, scan)
        try:
            frames = ml.read_frames(folder.parent, scan, v2=True)
        except ValueError as exc:
            raise ValueError(f"{scan}: {exc}") from exc
        if reference and (folder.parent != root.parent / "Data_Base" / LABELS[index]
                          or len(frames["points"]) != 400):
            raise ValueError("The three original 400-point reference grids are required.")
        if not frames["calibrated"] or any(p["power"] != "HIGH" or p["integration_ms"] != 300
                                           for p in frames["metadata"]):
            raise ValueError(f"{scan}: Requires a calibrated High 300 ms scan with a matching dark.")
        # Keep IDs, labels and positions out of the classifier input.
        batches.extend(ml.inference_batches(frames))
        groups.append((scan, frames, truth, scan_source(folder)))
    if on_batches is not None:
        on_batches(batches)
    data = ml._run_worker(model, batches, WORKER)
    if (not isinstance(data, dict) or data.get("version") != VERSION
            or not isinstance(data.get("rows"), list)
            or len(data["rows"]) != sum(len(f["points"]) for _, f, _, _ in groups)):
        raise ValueError("Incorrect model version or point count.")
    results = iter(data["rows"])
    rows, lines = [], [f"{VERSION} | High 300 ms | pure samples only | trained on {TRAINING_POINTS:,} spectra"]
    qc_version = data.get("qc_version", "V2.2")
    lines.append(f"{qc_version} screening requires all three models to agree and the sample to pass spectral checks.")
    replay_count = sum(len(f["points"]) for _, f, _, source in groups if source == "Training replay")
    if replay_count:
        lines.append(f"Training data replay ({replay_count:,} spectra). No independent accuracy estimate.")
    for scan, frames, truth, source in groups:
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
            record.update(source=source, qc_version=qc_version,
                          edge_contrast_counts=row.get("edge_contrast_counts"),
                          edge_min_counts=data.get("edge_min_counts"), broad_snr=row.get("broad_snr"))
            if model == PURE_COMPARE:
                record["ground_truth"] = truth
                individual = row.get("individual")
                if not labels or len(set(labels.values())) == 1:
                    individual = {m: reason or "PASS" for m in names}
                if (not isinstance(individual, dict) or set(individual) != set(names)
                        or not all(isinstance(v, str) and v for v in individual.values())
                        or (len(set(labels.values())) > 1 and not reason)):
                    raise ValueError("Invalid per-model screening results.")
            for n in names:
                if not reason:
                    counts[n][LABELS.index(labels[n])] += 1
                record[n] = labels.get(n, "")
                record[n + "_screened"] = "REVIEW" if reason else labels[n]
                if model == PURE_COMPARE:
                    record[n + "_qc"] = individual[n]
                    record[n + "_correct"] = int(labels[n] == truth) if truth and labels else ""
            rows.append(record)
        if model != PURE_COMPARE:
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


def compare(root, sid, *, entries=None):
    if sid == REFERENCE and entries is None:
        selected = None
    else:
        selected = selection(root, [(sid, "")] if entries is None else entries)
        sid = selected[0][0] if len(selected) == 1 else "@batch"
    rows, lines = _analyze(root, sid, PURE_COMPARE, selected=selected)
    summary, report = benchmark(rows, DISPLAY, TITLES)
    lines.extend(report)
    folder = root.parent / "Machine_Learning" / "comparisons"
    filename = "pure_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8] + ".csv"
    path = folder / filename
    metrics = path.with_name(path.stem + "_summary.csv")
    try:
        _safe_dir(folder.parent)
        folder.mkdir(exist_ok=True)
        _safe_dir(folder)
        for target, records in ((path, rows), (metrics, summary)):
            with target.open("x", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(records[0]))
                writer.writeheader()
                writer.writerows(records)
    except OSError as exc:
        raise ValueError("Could not save the local comparison CSV.") from exc
    lines.extend([f"Summary CSV: {metrics}", f"CSV on the Raman PC: {path}"])
    return dict(session_id=sid, point_count=len(rows), rejected=sum(r["screening"] != "PASS" for r in rows),
                report_file=path.relative_to(root.parent).as_posix(), message="\n".join(lines))
