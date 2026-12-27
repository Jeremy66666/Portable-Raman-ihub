"""Read-only V2.1 preprocessing for the 08 Campaign, without chemical prediction.

detector.csv preserves every zero-based pixel. Blank baseline/corrected cells
mark cropped pixels or a failed frame. aligned.csv retains domain rejections
for inspection and omits frames that could not be processed. qc.csv includes
every point. peak_cm_1 is a measured bin maximum, not a fitted peak position.
"""
import csv
from pathlib import Path

import numpy as np

from . import ml_v2 as v2
from .neural_v2_models import normalize


def _detector(writer, point, axis, raw, dark, corrected):
    # Reconstruct the baseline from the exact float32 signal consumed by V2.
    first = len(axis) if corrected is None else len(axis) - len(corrected)
    for i, (shift, light, ref) in enumerate(zip(axis, raw, dark, strict=True)):
        difference = int(light) - int(ref)
        signal = float(corrected[i - first]) if i >= first else None
        baseline = difference - signal if signal is not None else None
        writer.writerow((point, i, shift, light, ref, difference, baseline, signal))


def _aligned(writer, rows, records, model, curves):
    x = v2.align([row for row, _ in rows], records["shift_cm_1"])
    _, residual = v2.project(x, model)
    similarities = v2.similarity(x, model)
    reasons = v2.quality(x, residual, model)
    standardized = normalize(x, "standard", model["scaler"])
    axis = np.asarray(records["shift_cm_1"])[90:]
    band = (axis >= v2.GRID[0]) & (axis <= v2.GRID[-1])
    for i, (corrected, qc) in enumerate(rows):
        reason = reasons[i]
        if np.ptp(x[i]) <= 1e-12:
            qc["reason"] = reason or "Flat aligned spectrum"
            continue
        normalized = normalize(x[i:i + 1], "minmax", model["scaler"])[0]
        curves[qc["point"] - 1] = dict(corrected=corrected.tolist(), aligned=x[i].tolist(),
                                      normalized=normalized.tolist())
        peak = float(axis[band][np.argmax(corrected[band])])
        qc.update(status="REJECTED" if reason else "PASS", reason=reason,
                  similarity=float(similarities[i]), residual=float(residual[i]), peak_cm_1=peak)
        writer.writerows((qc["point"], shift, value, scaled, z, qc["status"])
                         for shift, value, scaled, z in zip(v2.GRID.tolist(), x[i].tolist(),
                                                          normalized.tolist(), standardized[i].tolist(),
                                                          strict=True))


def process(payload, output: Path):
    """Export a validated machine_learning.read_frames(..., v2=True) payload."""
    axis = v2.axis_array(payload["shift_cm_1"]).tolist()
    model = v2.load_model()
    dark = payload["dark"]
    if not payload["points"]:
        raise ValueError("No saved measurement points")
    records, rows = [], []
    curves = [None] * len(payload["points"])
    with (output / "detector.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("point", "pixel", "shift_cm_1", "raw", "dark", "subtracted",
                         "baseline", "corrected"))
        for point, (raw, meta) in enumerate(zip(payload["points"], payload["metadata"], strict=True), 1):
            if meta["xy_index"] != point:
                raise ValueError("Measurement index mismatch")
            position = meta.get("position_mm") or {}
            corrected, reason = v2.correct(raw, dark)
            _detector(writer, point, axis, raw, dark, corrected)
            qc = dict(point=point, status="REJECTED", reason=reason, similarity=None,
                      residual=None, peak_cm_1=None, x_mm=position.get("X"), y_mm=position.get("Y"),
                      z_mm=position.get("Z"), power=meta.get("power"), integration_ms=meta.get("integration_ms"),
                      min_similarity=float(model["min_similarity"]), recon_limit=float(model["recon_limit"]),
                      offset_cm_1=payload["calibration_offset"], calibrated=payload["calibrated"],
                      session_id=payload["session_id"], dark_source_session_id=payload.get("dark_source_session_id"),
                      dark_integration_ms=payload.get("dark_integration_ms"))
            records.append(qc)
            if corrected is not None:
                rows.append((corrected, qc))
    with (output / "aligned.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("point", "shift_cm_1", "aligned", "minmax", "z_score", "status"))
        if rows:
            _aligned(writer, rows, payload, model, curves)
    with (output / "qc.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(records[0].keys())
        for row in records:
            writer.writerow("'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                            else v for v in row.values())
    return records, curves
