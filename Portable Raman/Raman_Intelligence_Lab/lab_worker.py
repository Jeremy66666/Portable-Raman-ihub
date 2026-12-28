"""One local Raman ML job per process. JSON in, progress and result JSON lines out.

Only the installed analysis modules are used. No broker, acquisition entry point,
device, transfer client, browser-supplied path, or arbitrary Python is invoked.
"""
from collections import Counter
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(os.environ.get("RAMAN_ROOT", Path(__file__).resolve().parents[1])).resolve(strict=True)
APP = ROOT / "iHub_Raman"
SESSIONS = ROOT / "sessions"
ML = ROOT / "Machine_Learning"
EXPERIMENT = ML / "experiments" / "pure_300ms_v2_2_20261228"
sys.path.insert(0, str(APP))

from raman import ml_flow, ml_pure
from raman.capabilities import PURE_COMPARE, WORKFLOW
from raman.ml_advanced import parse_settings
from raman.ml_benchmark import ratio
from raman.ml_training import TrainingRun
from raman.session_names import valid_session


def emit(**fields):
    print(json.dumps(fields, allow_nan=False, separators=(",", ":")), flush=True)


class ObservedRun(TrainingRun):
    """Expose Campaign 07's existing eight steps without changing its algorithms."""

    def advance(self, step, **kwargs):
        response = super().advance(step, **kwargs)
        emit(step=step, progress=response["message"])
        return response


def training(action, settings):
    mode = "Review" if action == "review" else "Retrain"
    advanced = json.dumps(settings, allow_nan=False, separators=(",", ":"))
    parse_settings(advanced)
    if EXPERIMENT.resolve(strict=True) != EXPERIMENT:
        raise ValueError("The Raman experiment must be a local directory without links.")
    runner = ObservedRun()
    workflow = ml_flow.Workflow(SESSIONS, runner)
    request = SimpleNamespace(session_id="", session_id_2="", session_id_3="",
                              truth="Unknown", truth_2="Unknown", truth_3="Unknown")
    source = workflow.inputs(request)
    emit(step="input_data", progress=source["message"])
    try:
        train = workflow.train(source["data_id"], mode, advanced)
    finally:
        # Also release the child if the caller goes away between training steps.
        if runner.process is not None:
            runner._finish()

    _, report, _ = workflow._lookup(train["data_id"])
    path = ML / report["folder"] / "selection.json"
    if (path.resolve(strict=True) != path or path.parent.parent != EXPERIMENT
            or (mode == "Review" and path.parent.name != "run_01")
            or (mode == "Retrain" and not path.parent.name.startswith("candidate_"))):
        raise ValueError("Unexpected training report location.")
    history = json.loads(path.read_bytes())

    # Each independent branch starts at the training node. Use the installed
    # evaluators so accuracy, QC and rounding match both original Text outputs.
    def lane(operations):
        current = train
        for op in operations:
            current = workflow.evaluate(current["data_id"], op)
        return current["message"]

    return dict(action=action, mode=mode, report=report, message=train["message"],
                history=history, analysis_text=lane(WORKFLOW[2:5]),
                baseline_text=lane(WORKFLOW[5:8]))


def selections(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 3:
        raise ValueError("Choose one to three completed scans.")
    pairs = []
    for item in items:
        if not isinstance(item, dict) or item.keys() - {"session_id", "truth"}:
            raise ValueError("Each selection needs a local scan name and optional ground truth.")
        sid, truth = item.get("session_id"), item.get("truth", "Unknown")
        if not valid_session(sid) or truth not in ("Unknown", *ml_pure.LABELS):
            raise ValueError("Select a local scan and a supported label or Unknown.")
        folder = ml_pure.select(SESSIONS, sid)
        if folder.resolve(strict=True).name != sid:
            raise ValueError("Use the saved spelling and case of the scan name.")
        pairs.append((sid, truth))
    return ml_pure.selection(SESSIONS, pairs)


def metrics(part, truth, model):
    counts = Counter(r[model] for r in part)
    classes = {label: counts[label] for label in ml_pure.LABELS}
    invalid = len(part) - sum(classes.values())
    scored = len(part) - invalid if truth else 0
    correct = classes.get(truth, 0)
    return dict(counts=classes, invalid=invalid, scored=scored, correct=correct,
                accuracy=correct / scored if scored else None)


def prediction_text(scans, controls):
    """Match the two Campaign summaries using one pass of the joint classifier."""
    summaries = {}
    for op, (key, title) in ml_flow.MODELS.items():
        if op.startswith("baseline_") != controls:
            continue
        lines = [title]
        for scan in scans:
            stats = scan["models"][op if controls else key]
            counts = " / ".join(f"{ml_pure.TITLES[k]} {n}" for k, n in stats["counts"].items())
            raw = ratio(stats["correct"], stats["scored"])
            flag = f"Invalid {stats['invalid']}" if controls else f"Joint review {scan['review']}"
            lines.extend([f"{scan['source']} | {scan['session']}",
                          f"{counts} | Raw accuracy {raw} | {flag}/{scan['total']}"])
        summaries[op] = "\n".join(lines)
    return ml_flow.format_result(summaries, None, controls)


def predict(items):
    pairs = selections(items)
    emit(step="input_data", progress="Validating matched dark frames and calibrated High 300 ms data.")
    # PURE_COMPARE uses the same model and shared QC as the separate analysis
    # nodes, returning all three votes in one read without writing comparisons.
    rows, _ = ml_pure._analyze(SESSIONS, pairs[0][0], PURE_COMPARE, selected=pairs)
    emit(step="analysis", progress=f"V2.2 predictions and joint QC complete for {len(rows):,} spectra.")
    for op in WORKFLOW[5:8]:
        key, title = ml_flow.MODELS[op]
        predictions = ml_flow.control_rows(SESSIONS, pairs, key)
        for row, baseline in zip(rows, predictions, strict=True):
            if row["session"] != baseline["session"]:
                raise ValueError("The baseline and V2.2 scan order differs.")
            row[op] = baseline[key]
            row[op + "_qc"] = baseline["screening"]
        emit(step=op, progress=f"Baseline {title} complete.")
    scans = []
    for sid, truth in pairs:
        part = [r for r in rows if r["session"] == sid]
        source = "Training replay" if sid in ml_pure.TRAINING_GRIDS else "Other scan"
        scores = {key: metrics(part, truth, key) for key in (*ml_pure.MODELS, *WORKFLOW[5:8])}
        scans.append(dict(session=sid, truth=truth or "Unknown", source=source, total=len(part),
                          review=sum(r["screening"] != "PASS" for r in part), models=scores))
    return dict(action="predict", mode="Predict", scans=scans, rows=rows,
                analysis_text=prediction_text(scans, False), baseline_text=prediction_text(scans, True))


def run(request):
    if not isinstance(request, dict) or request.keys() - {"action", "settings", "selections"}:
        raise ValueError("Expected a Raman job with action, settings and selections.")
    action = request.get("action")
    settings, items = request.get("settings", {}), request.get("selections", [])
    if not isinstance(settings, dict) or not isinstance(items, list):
        raise ValueError("Invalid settings or scan list.")
    if action in ("review", "retrain"):
        if items:
            raise ValueError("Review and Retrain use the frozen training grids only.")
        return training(action, settings)
    if action == "predict":
        if settings:
            raise ValueError("Prediction uses deployed models and accepts no overrides.")
        return predict(items)
    raise ValueError("Choose review, retrain or predict.")


if __name__ == "__main__":
    try:
        body = sys.stdin.buffer.read(16385)
        if len(body) > 16384:
            raise ValueError("Raman job request too large.")
        emit(result=run(json.loads(body)))
    except Exception as exc:
        emit(error=str(exc)[:450] if isinstance(exc, ValueError) else
             f"Raman job failed ({type(exc).__name__}). Check the local data and Python installation.")
        sys.exit(1)
