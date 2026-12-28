"""Read completed measurement points and run a local, isolated model worker."""
import csv
import json
from uuid import uuid4
import math
from pathlib import Path
import subprocess

from .capabilities import BASELINES, COMPARE, NEURAL_V2
from .transfer import SESSION_ID, _measurement, _regular, TransferError

PYTHON = Path(__file__).resolve().parents[2] / "Machine_Learning/.venv/Scripts/python.exe"
WORKER = Path(__file__).with_name("ml_infer.py")
TARGETS = ("R6G", "Methylene Blue", "Adenine")
THRESHOLD = 0.40  # Pointwise reporting threshold in the 2026-09-21 mixture scripts.
V2_THRESHOLD = 0.50


def read_frames(root, session_id, *, v2=False):
    if not SESSION_ID.fullmatch(session_id):
        raise ValueError("Enter a completed session_id or connect Auto Focus or Globus Transfer.")
    folder = root / session_id

    def read_frame(name, expected_session=session_id):
        path = folder / name
        _regular(path)
        frame = json.loads(path.read_bytes())
        counts = frame["counts"]
        if (frame["session_id"] != expected_session or frame["simulated"] is not False
                or not isinstance(counts, list) or len(counts) != 2048
                or any(type(v) is not int or not 0 <= v <= 65535 for v in counts)):
            raise ValueError("Invalid detector frame")
        return frame

    try:
        if root.parent.name == "Data_Base" and (folder / "dark_2.json").is_file():
            return _curated_frames(folder, read_frame, v2)
        _, _, _, record = _measurement(folder)
        count = record["point_count"]
        if type(count) is not int or not 1 <= count <= 400:
            raise ValueError("Invalid point count")
        dark = read_frame("dark.json")
        # Grid and 1D use a fixed integration and omit this field on both frames.
        if "zero_search" in record and type(dark.get("integration_ms")) is not int:
            raise ValueError("Missing Auto Focus integration")
        frames = []
        for i in range(1, count + 1):
            point = read_frame(f"point_{i:04d}.json")
            if (point["phase"] != "point" or point["xy_index"] != i
                    or point.get("integration_ms") != dark.get("integration_ms")):
                raise ValueError("Inconsistent measurement point")
            if v2:
                frames.append(point)
            else:
                frames.append([v - d for v, d in zip(point["counts"], dark["counts"], strict=True)])
    except (OSError, KeyError, TypeError, ValueError, TransferError) as exc:
        raise ValueError("Use a completed local Auto Focus, Grid or 1D session with matching dark and point files.") from exc
    if not v2:
        return frames
    return _v2_session(record, dark, frames)


def _curated_frames(folder, read_frame, v2):
    """Read an offline collection. File numbers are training slots, not acquisition coordinates."""
    import hashlib
    from .transfer import _link

    def checked(ok):
        if not ok:
            raise ValueError("Inconsistent paired R6G measurement")

    def local_json(name):
        path = folder / name
        _regular(path)
        return json.loads(path.read_bytes())

    checked(not _link(folder) and not _link(folder.parent))
    data = local_json("completion.json")
    checked(data["status"] == "DATASET" and data["dataset_type"] == "paired_raman_v1"
            and data["session_id"] == folder.name and data["point_count"] == 400
            and data["simulated"] is False and len(data["points"]) == 400)
    runs = data["acquisitions"]
    checked(len(runs) == 2 and runs[0]["session_id"] == folder.name
            and runs[1]["session_id"] != folder.name)
    darks = []
    for i, (info, filename) in enumerate(zip(runs, ("dark.json", "dark_2.json"), strict=True)):
        checked(info["status"] == "COMPLETED" and info["simulated"] is False
                and info["illumination"]["off_verified"] is True
                and info["illumination"]["session_id"] == info["session_id"]
                and info["plan"]["power"] == "HIGH" and info["plan"]["integration_ms"] == 300)
        dark = read_frame(filename, info["session_id"])
        checked(dark["integration_ms"] == 300 and dark["laser"] == "OFF"
                and dark["calibration"] == info["calibration"] == runs[0]["calibration"]
                and hashlib.sha256((folder / filename).read_bytes()).hexdigest() == data["dark_sha256"][i])
        darks.append(dark)
    checked(darks[0]["shift_cm_1"] == darks[1]["shift_cm_1"])
    points, refs, seen = [], [], set()
    for slot, source in enumerate(data["points"], 1):
        which = source["acquisition"]
        checked(type(which) is int and which in (0, 1))
        run = runs[which]
        number = source["point"]
        filename = f"point_{slot:04d}.json"
        point = read_frame(filename, run["session_id"])
        checked(hashlib.sha256((folder / filename).read_bytes()).hexdigest() == source["sha256"]
                and type(number) is int and 1 <= number <= run["point_count"]
                and (which, number) not in seen and point["phase"] == "point"
                and point["xy_index"] == point["stream_frame"] == number
                and point["integration_ms"] == 300 and point["power"] == "HIGH"
                and (which == 1) == (slot in runs[0]["saturated_points"])
                and (which == 1 or slot == number) and max(point["counts"]) < 65535)
        seen.add((which, number))
        points.append(point)
        refs.append(which)
    if not v2:
        return [[v - d for v, d in zip(p["counts"], darks[r]["counts"], strict=True)]
                for p, r in zip(points, refs, strict=True)]
    result = _v2_session(runs[0], darks[0], points)
    # Never silently hand a single dark to a legacy caller on a multi-run collection.
    result.update(dark=None, darks=[d["counts"] for d in darks], dark_indices=refs)
    for slot, (meta, point) in enumerate(zip(result["metadata"], points, strict=True), 1):
        meta.update(xy_index=slot, source_point=point["xy_index"], source_session=point["session_id"])
    return result


def paired_points(frames):
    """Yield each raw frame with the dark from its actual acquisition, in slot order."""
    indices = frames.get("dark_indices")
    for i, raw in enumerate(frames["points"]):
        dark = frames["dark"] if indices is None else frames["darks"][indices[i]]
        yield raw, dark, frames["metadata"][i]


def inference_batches(frames):
    """Keep the existing worker protocol, splitting at changes of dark reference."""
    batch = None
    for raw, dark, _ in paired_points(frames):
        if batch is None or dark is not batch["dark"]:
            if batch is not None:
                yield batch
            batch = dict(shift_cm_1=frames["shift_cm_1"], dark=dark, points=[])
        batch["points"].append(raw)
    if batch is not None:
        yield batch


def _v2_session(record, dark, frames):
    from . import calibration

    # The saved axis already includes the session's correction. Never load today's profile.
    axis = dark.get("shift_cm_1")
    profile = dark.get("calibration")
    if not isinstance(axis, list) or record.get("calibration") != profile:
        raise ValueError("V2 needs a saved shift_cm_1 axis with the session's calibration.")
    expected = calibration.apply_axis(calibration._BASE, profile)
    offset = calibration._axis_offset(axis)
    if abs(axis[0] - expected[0]) > 1e-5:
        raise ValueError("V2 axis and saved calibration disagree.")
    metadata = []
    exposure = (dark.get("instrument") or {}).get("exposure_us")
    exposure_ms = exposure / 1000 if calibration._number(exposure) else None
    for point in frames:
        shift = point.get("shift_offset_cm_1")
        if not calibration._number(shift) or abs(shift - offset) > 1e-5:
            raise ValueError("V2 point and dark reference have different Raman offsets.")
        metadata.append(dict(xy_index=point["xy_index"], position_mm=point.get("position_mm"),
                             power=point.get("power", record.get("laser")),
                             integration_ms=point.get("integration_ms", exposure_ms)))
    return dict(shift_cm_1=axis, calibration_offset=offset, calibrated=profile is not None,
                points=[f["counts"] for f in frames], dark=dark["counts"], metadata=metadata,
                started_utc=record.get("started_utc"), session_id=record["session_id"])


def _run_worker(model, frames, worker):
    try:
        proc = subprocess.run(
            [str(PYTHON), "-I", "-B", str(worker), model],
            input=json.dumps(frames).encode("ascii"), capture_output=True, timeout=120,
            check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{model} exceeded the 120 s inference limit.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Cannot run {model}. Check the Machine_Learning environment and model checksums.") from exc
    return json.loads(proc.stdout)


def _valid(scores):
    return (isinstance(scores, list) and len(scores) == len(TARGETS)
            and all(type(s) in (int, float) and math.isfinite(s) and 0 <= s <= 1 for s in scores))


def _literature(model, frames):
    data = _run_worker(model, frames, WORKER.with_name("ml_baselines.py"))
    if (not isinstance(data, dict) or data.get("version") != "literature_v1"
            or data.get("threshold") != V2_THRESHOLD or not isinstance(data.get("rows"), list)
            or len(data["rows"]) != len(frames["points"])):
        raise ValueError("Inconsistent baseline results.")
    return data["rows"]


def compare(root, session_id):
    """One read, ordered predictions and a new, local audit file outside the measurement."""
    frames = read_frames(root, session_id, v2=True)
    rows = _literature(COMPARE, frames)
    names = ("pca_svm_v2", *BASELINES)
    display = ("V2.1", "PCA-SVM", "DeepCNN", "RamanFormer")
    totals = {name: [0, 0, 0] for name in names}
    data, preview = [], []
    rejected = 0
    for i, (row, meta) in enumerate(zip(rows, frames["metadata"], strict=True), 1):
        reason, scores = row["reason"], row["scores"]
        if (not isinstance(reason, str) or not isinstance(scores, dict)
                or (not (reason and not scores) and set(scores) != set(names))
                or not all(_valid(s) for s in scores.values())):
            raise ValueError("Invalid baseline comparison row.")
        rejected += bool(reason)
        labels = []
        for name in names:
            raw = scores.get(name)
            hits = []
            if not reason:
                for j, value in enumerate(raw):
                    if value >= V2_THRESHOLD:
                        hits.append(("R6G", "MB", "Ade")[j])
                        totals[name][j] += 1
            label = "REJECTED" if reason else "+".join(hits) or "UNKNOWN"
            labels.append(label)
            pos = meta["position_mm"] or {}
            data.append([session_id, frames["started_utc"], i, *(pos.get(a) for a in "XYZ"),
                         meta["power"], meta["integration_ms"], frames["calibration_offset"],
                         name, V2_THRESHOLD, *(raw or [None]*3), label, reason])
        if i <= 10:
            preview.append(f"{i}  " + ("REJECTED " + reason if reason else " | ".join(labels)))
    folder = root.parent / "Machine_Learning" / "comparisons"
    filename = f"{session_id}_baseline_{uuid4().hex[:10]}.csv"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / filename).open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["session_id", "started_utc", "point", "x_mm", "y_mm", "z_mm", "power",
                             "integration_ms", "offset_cm_1", "model", "threshold", "raw_R6G", "raw_MB",
                             "raw_adenine", "prediction", "shared_qc_rejection"])
            for fields in data:
                writer.writerow(["'"+v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                                  else v for v in fields])
    except OSError as exc:
        raise ValueError("Could not save comparison CSV. Check Machine_Learning/comparisons.") from exc
    csv_path = "Machine_Learning/comparisons/" + filename
    message = [f"{session_id} | {len(rows)-rejected}/{len(rows)} passed shared QC | threshold 0.50",
               "Candidate counts (R6G / MB / Adenine)"]
    message.extend(f"{title}  " + " / ".join(map(str, totals[name])) for title, name in zip(display, names))
    message.extend(["Point  " + " | ".join(display), *preview])
    if len(rows) > 10:
        message.append("First 10 points shown. All points in CSV.")
    message.extend(["Raw scores on rejected spectra are for audit only.", csv_path])
    return dict(message="\n".join(message), session_id=session_id, point_count=len(rows),
                rejected=rejected, report_file=csv_path)


def predict(model, root, session_id):
    # Retained for historical offline comparisons and literature controls only.
    if model not in ("pca_svm", "cnn", "transformer", "pca_svm_v2", *NEURAL_V2, *BASELINES):
        raise ValueError("Unknown Raman model.")
    v2 = model == "pca_svm_v2" or model in NEURAL_V2
    frames = read_frames(root, session_id, v2=v2 or model in BASELINES)
    threshold, count, note = THRESHOLD, len(frames), ""
    if model in BASELINES:
        rows = _literature(model, frames)
        threshold, count = V2_THRESHOLD, len(frames["points"])
        note = " | literature adaptation | shared V2 QC"
    elif v2:
        worker = "ml_neural_v2.py" if model in NEURAL_V2 else "ml_v2.py"
        rows = _run_worker(model, frames, WORKER.with_name(worker))
        if (not isinstance(rows, dict) or rows.get("version") != f"{model}.1"
                or rows.get("threshold") != V2_THRESHOLD):
            raise ValueError(f"Incompatible {model} result.")
        threshold, rows = rows["threshold"], rows.get("rows")
        count = len(frames["points"])
        source = "calibrated" if frames["calibrated"] else "factory"
        note = f" | V2.1 experimental | {source} axis {frames['calibration_offset']:+.3f} cm^-1"
    else:
        rows = _run_worker(model, frames, WORKER)
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError("Model result count does not match the session.")
    messages = [f"{model} | {session_id} | candidate threshold {threshold:.2f}{note}"]
    points = []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or "scores" not in row or not isinstance(row.get("reason"), str):
            raise ValueError("Invalid Raman model row.")
        scores, reason = row["scores"], row["reason"]
        if scores is None and reason:
            message = f"Point {i}: REJECTED ({reason})"
            if model in NEURAL_V2 and row.get("raw_scores") is not None:
                raw = row["raw_scores"]
                if not _valid(raw):
                    raise ValueError("Invalid Raman audit scores.")
                message += " | audit only, raw R6G/MB/Ade " + "/".join(f"{s:.4f}" for s in raw)
            messages.append(message)
            points.append(dict(point=i, scores=[], candidates=[], reason=reason))
            continue
        if reason or not _valid(scores):
            raise ValueError("Invalid Raman model scores.")
        pairs = list(zip(TARGETS, scores))
        labels = [name for name, s in pairs if s >= threshold]
        detail = ", ".join(f"{name} {s:.4f}" for name, s in pairs)
        messages.append(f"Point {i}: {' + '.join(labels) or 'UNKNOWN'} | {detail}")
        points.append(dict(point=i, scores=scores, candidates=labels, reason=""))
    if model in NEURAL_V2:
        rejected = sum(bool(p["reason"]) for p in points)
        messages.insert(1, f"Shared V2 QC | {count - rejected}/{count} accepted | {rejected} rejected")
    return dict(model=model, session_id=session_id, targets=list(TARGETS), points=points,
                message="\n".join(messages))
