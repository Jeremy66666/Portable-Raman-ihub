"""Local, read-only Raman measurements and saved V2.2 evaluation records."""
from __future__ import annotations

import csv
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from threading import Lock


ROOT = Path(os.environ.get("RAMAN_ROOT", Path(__file__).resolve().parents[1])).resolve()
APP = ROOT / "iHub_Raman"
SESSIONS = ROOT / "sessions"
DATABASE = ROOT / "Data_Base"
EXPERIMENTS = ROOT / "Machine_Learning" / "experiments"
RELEASE = EXPERIMENTS / "pure_300ms_v2_2_20261228" / "run_01"
BASELINE = EXPERIMENTS / "pure_baseline_v1" / "run_01"

# Only the installed, local preprocessing and saved measurement readers are used.
# Never import station.py, instantiate a controller or open an instrument.
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
from raman import machine_learning as ml, ml_pure as pure, ml_v2 as v2
from raman.session_names import valid_session
from raman.transfer import TransferError, _link, _regular

import numpy as np


def _plain(path):
    if not path.is_relative_to(ROOT) or path.resolve() != path:
        raise ValueError("Expected an ordinary local Raman file.")
    return _regular(path)


def _load(path):
    _plain(path)
    return json.loads(path.read_bytes())


@lru_cache(maxsize=1)
def _sources():
    return _load(RELEASE / "metrics.json")["sources"]


def _description(folder, label):
    marker = folder / "completion.json"
    if not valid_session(folder.name) or not folder.is_dir() or _link(folder):
        raise ValueError("Select a valid local scan.")
    if os.path.lexists(folder / "incomplete.json"):
        raise ValueError("This scan has not finished.")
    doc = _load(marker)
    if doc["session_id"] != folder.name or doc["simulated"] is not False:
        raise ValueError("A real completed acquisition is required.")
    n = doc["point_count"]
    if type(n) is not int or not 1 <= n <= 400:
        raise ValueError("Unexpected scan size.")
    replacements = 0
    if doc["status"] == "DATASET":
        if (label != "R6G" or doc.get("dataset_type") != "paired_raman_v1"
                or len(doc["acquisitions"]) != 2 or len(doc["points"]) != n):
            raise ValueError("Invalid paired acquisition.")
        _plain(folder / "dark_2.json")
        record = doc["acquisitions"][0]
        replacements = sum(p["acquisition"] == 1 for p in doc["points"])
    else:
        record = doc
    if record["status"] != "COMPLETED" or record.get("simulated") is not False:
        raise ValueError("Incomplete scan.")
    _plain(folder / "dark.json")
    _plain(folder / "point_0001.json")
    _plain(folder / f"point_{n:04d}.json")
    plan = record.get("plan") or {}
    kind = record.get("scan_type", plan.get("operation", "auto_focus"))
    axis = plan.get("axis", "Z" if kind == "auto_focus" else "XY")
    nx = plan.get("nx", 10 if kind == "grid_scan" else n if axis == "X" else 1)
    ny = plan.get("ny", 10 if kind == "grid_scan" else n if axis == "Y" else 1)
    light = record.get("illumination") or {}
    power = plan.get("power") or light.get("power") or record.get("laser")
    ms = plan.get("integration_ms") or light.get("integration_ms")
    profile = record.get("calibration")
    trained = _sources().get(folder.name)
    if trained and (trained["label"] != label or
                    hashlib.sha256(marker.read_bytes()).hexdigest() != trained["completion_sha256"]):
        raise ValueError("The saved training scan has changed.")
    return dict(id=folder.name, label=label, source="Sessions" if label == "Unknown" else "Database",
                points=n, scan_type=kind, axis=axis, nx=nx, ny=ny, power=power,
                integration_ms=ms, started_utc=record["started_utc"],
                calibrated=bool(profile), offset_cm_1=(profile or {}).get("offset_cm_1"),
                eligible=bool(profile) and power == "HIGH" and ms == 300,
                training=bool(trained), split=trained["split"] if trained else None,
                irregular=bool(replacements), replacements=replacements)


def catalog():
    """List completed acquisitions only. A session's name never implies a true label."""
    folders = [(DATABASE / label, label) for label in pure.LABELS] + [(SESSIONS, "Unknown")]
    output, seen = [], set()
    for parent, label in folders:
        if not parent.is_dir() or parent.resolve() != parent or _link(parent):
            continue
        for folder in sorted(parent.iterdir(), key=lambda x: x.name.casefold()):
            if not valid_session(folder.name):
                continue
            key = folder.name.casefold()
            if key in seen:
                # Match iHub's refusal of ambiguous names across directories.
                output = [s for s in output if s["id"].casefold() != key]
                continue
            seen.add(key)
            try:
                output.append(_description(folder, label))
            except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, TransferError):
                # Ignore partial scans or unrelated folders without blocking archived work.
                continue
    return output


_FRAME_LOCK = Lock()


@lru_cache(maxsize=2)
def _frames(folder, stamp):
    """Cache only completed readings. A changed marker or folder invalidates the cache."""
    frames = ml.read_frames(folder.parent, folder.name, v2=True)
    return frames, tuple(ml.paired_points(frames))


def _scan(session_id):
    if not valid_session(session_id):
        raise ValueError("Invalid scan name.")
    folder = pure.select(SESSIONS, session_id)
    label = "Unknown" if folder.parent == SESSIONS else folder.parent.name
    info = _description(folder, label)
    stamp = (_plain(folder / "completion.json"), folder.stat().st_mtime_ns,
             _plain(folder / "dark.json"))
    with _FRAME_LOCK:
        frames, pairs = _frames(folder, stamp)
    return folder, info, frames, pairs


def _position(meta, raw):
    pos = meta.get("position_mm") or {}
    return dict(point=meta["xy_index"], x=pos.get("X"), y=pos.get("Y"), z=pos.get("Z"),
                maximum=max(raw))


def mapping(session_id):
    """Actual stage coordinates only, including off-grid and repeated positions."""
    _, info, _, pairs = _scan(session_id)
    points = [dict(**_position(meta, raw), replacement=meta.get("source_session", session_id) != session_id)
              for raw, _, meta in pairs]
    return dict(session=session_id, points=points, nx=info["nx"], ny=info["ny"],
                irregular=info["irregular"], replacements=info["replacements"])


def _transform(raw, dark, axis):
    signal, reason = v2.correct(raw, dark)
    if reason:
        return None, None, reason
    aligned = v2.align([signal], axis)[0]
    # The worker's per-spectrum float32 min-max transform, without a Torch import.
    span = np.ptp(aligned)
    if span <= 1e-12:
        return None, None, "flat aligned spectrum"
    return aligned, (aligned - aligned.min()) / span, ""


def spectrum(session_id, point):
    """Return detector and model axes separately. The saved axis already includes calibration."""
    if type(point) is not int or not 1 <= point <= 400:
        raise ValueError("Invalid point index.")
    folder, info, frames, pairs = _scan(session_id)
    if point > len(pairs):
        raise ValueError("Point is outside the scan.")
    raw, dark, meta = pairs[point - 1]
    rec = _load(folder / f"point_{point:04d}.json")
    if rec["counts"] != raw or rec["xy_index"] != meta.get("source_point", point):
        _frames.cache_clear()
        raise ValueError("Measurement changed. Reopen this scan.")
    axis = frames["shift_cm_1"]
    aligned, normalized, reason = _transform(raw, dark, axis)
    metadata = dict(**_position(meta, raw), session=session_id, utc=rec["utc"],
                    power=meta["power"], integration_ms=meta["integration_ms"],
                    shift_offset_cm_1=frames["calibration_offset"], calibrated=frames["calibrated"],
                    replacement=rec["session_id"] != session_id, eligible=info["eligible"] and not reason,
                    peaks=rec.get("peaks") or [], snr=(rec.get("focus_metrics") or {}).get("snr"),
                    reason=reason)
    return dict(x=axis, raw=raw, dark=dark, corrected=[v - d for v, d in zip(raw, dark, strict=True)],
                grid=[] if reason else v2.GRID.tolist(),
                baseline_corrected=[] if reason else aligned.tolist(),
                normalized=[] if reason else normalized.tolist(), metadata=metadata)


def _review_rows(path):
    _plain(path)
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["screening"] == "PASS":
                continue
            item = {k: row[k] for k in ("session", "label", "screening", *pure.MODELS)}
            item["point"] = int(row["point"])
            for k in ("water_score", "water_limit", "similarity", "broad_snr"):
                v = float(row[k]) if row.get(k) else None
                item[k] = v if v is not None and math.isfinite(v) else None
            yield item


def _controls(metrics):
    return {model: dict(row, n=row["points"], confusion=row["confusion_matrix"])
            for model, row in metrics.items()}


@lru_cache(maxsize=1)
def history():
    """Saved V2.2 and fixed controls. Holdout and all-data replay have separate results."""
    main = _load(RELEASE / "metrics.json")
    base = _load(BASELINE / "metrics.json")
    if (base["reference_version"] != main["version"] or base["sources"] != main["sources"]
            or base["split"] != main["split"] or base["classes"] != main["classes"]):
        raise ValueError("Saved model families have different data or splits.")
    baseline = dict(version=base["version"], selection=_load(BASELINE / "selection.json"),
                    holdout=_controls(base["holdout"]), validation=_controls(_load(BASELINE / "validation.json")),
                    replay=_controls(_load(BASELINE / "replay_metrics.json")))
    output = dict(version=main["version"], classes=main["classes"], split=main["split"],
                  selection=_load(RELEASE / "selection.json"), holdout=main["holdout"],
                  validation=_load(RELEASE / "validation.json"),
                  replay=_load(RELEASE / "replay_metrics.json"), baseline=baseline,
                  reviews=list(_review_rows(RELEASE / "holdout_review.csv")),
                  replay_reviews=list(_review_rows(RELEASE / "training_replay.csv")))
    for source, flags in (("holdout", "reviews"), ("replay", "replay_reviews")):
        expected = sum(v["review"] for v in output[source]["by_class"].values())
        if len(output[flags]) != expected:
            raise ValueError("Saved review counts differ from the recorded metrics.")
    return output
