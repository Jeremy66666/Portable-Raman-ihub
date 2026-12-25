"""Read completed measurement points and run a local, isolated model worker."""
import json
import math
from pathlib import Path
import subprocess

from .capabilities import CAPABILITIES
from .transfer import SESSION_ID, _measurement, _regular, TransferError

PYTHON = Path(__file__).resolve().parents[2] / "Machine_Learning/.venv/Scripts/python.exe"
WORKER = Path(__file__).with_name("ml_infer.py")
TARGETS = ("R6G", "Methylene Blue", "Adenine")
THRESHOLD = 0.40  # Pointwise reporting threshold in the 2026-09-21 mixture scripts.


def read_frames(root, session_id):
    if not SESSION_ID.fullmatch(session_id):
        raise ValueError("Enter a completed session_id or connect Auto Focus or Globus Transfer.")
    folder = root / session_id

    def read_frame(name):
        path = folder / name
        _regular(path)
        frame = json.loads(path.read_bytes())
        counts = frame["counts"]
        if (frame["session_id"] != session_id or frame["simulated"] is not False
                or not isinstance(counts, list) or len(counts) != 2048
                or any(type(v) is not int or not 0 <= v <= 65535 for v in counts)):
            raise ValueError("Invalid detector frame")
        return frame

    try:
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
            frames.append([v - d for v, d in zip(point["counts"], dark["counts"], strict=True)])
        return frames
    except (OSError, KeyError, TypeError, ValueError, TransferError) as exc:
        raise ValueError("Use a completed local Auto Focus, Grid or 1D session with matching dark and point files.") from exc


def predict(model, root, session_id):
    if model not in CAPABILITIES["Machine_Learning"]:
        raise ValueError("Unknown Raman model.")
    frames = read_frames(root, session_id)
    try:
        proc = subprocess.run(
            [str(PYTHON), "-I", "-B", str(WORKER), model],
            input=json.dumps(frames).encode("ascii"), capture_output=True, timeout=120,
            check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{model} exceeded the 120 s inference limit.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Cannot run {model}. Check the Machine_Learning environment and model checksums.") from exc
    rows = json.loads(proc.stdout)
    if not isinstance(rows, list) or len(rows) != len(frames):
        raise ValueError("Model result count does not match the session.")
    messages = [f"{model} | {session_id} | candidate threshold {THRESHOLD:.2f}"]
    points = []
    for i, row in enumerate(rows, 1):
        scores, reason = row["scores"], row["reason"]
        if scores is None and reason:
            messages.append(f"Point {i}: REJECTED ({reason})")
            points.append(dict(point=i, scores=[], candidates=[], reason=reason))
            continue
        if (not isinstance(scores, list) or len(scores) != len(TARGETS)
                or not all(type(s) in (int, float) and math.isfinite(s) and 0 <= s <= 1 for s in scores)):
            raise ValueError("Invalid Raman model scores.")
        pairs = list(zip(TARGETS, scores))
        labels = [name for name, s in pairs if s >= THRESHOLD]
        detail = ", ".join(f"{name} {s:.4f}" for name, s in pairs)
        messages.append(f"Point {i}: {' + '.join(labels) or 'UNKNOWN'} | {detail}")
        points.append(dict(point=i, scores=scores, candidates=labels, reason=""))
    return dict(model=model, session_id=session_id, targets=list(TARGETS), points=points,
                message="\n".join(messages))
