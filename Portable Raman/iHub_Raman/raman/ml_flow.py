"""Small typed hand-offs for the Raman editor. No paths or model blobs on the broker."""
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from . import ml_pure as pure
from .ml_benchmark import ratio
from .ml_control_release import controls
from .ml_scan_report import MIX_SET, ScanReport, mixture_selection
from .ml_advanced import DEFAULTS, parse_settings, summary

MODELS = {
    "analysis_pca_svm": ("pca_svm", "PCA-SVM"),
    "analysis_cnn": ("cnn", "CNN"),
    "analysis_transformer": ("transformer", "Transformer"),
    "baseline_svm": ("pca_svm", "PCA-SVM"),
    "baseline_deepcnn": ("deepcnn", "DeepCNN"),
    "baseline_transformer": ("ramanformer", "RamanFormer"),
}


def define_inputs(root, request):
    entries = [(request.session_id, request.truth), (request.session_id_2, request.truth_2),
               (request.session_id_3, request.truth_3)]
    if request.session_id == MIX_SET:
        return mixture_selection(root, entries)
    if all(not name and label == "Unknown" for name, label in entries):
        for name in pure.TRAINING_GRIDS:
            folder = pure.select(root, name)
            cls = pure.LABELS[pure.TRAINING_GRIDS.index(name) % len(pure.LABELS)]
            if folder.parent != root.parent / "Data_Base" / cls:
                raise ValueError(f"Check Data_Base for {name}.")
        return ()
    if request.session_id == pure.REFERENCE:
        if request.session_id_2 or request.session_id_3 or any(v != "Unknown" for _, v in entries):
            raise ValueError("Use @reference alone.")
        entries = list(zip(pure.GRIDS, pure.LABELS))
    return tuple(pure.selection(root, entries))


def control_rows(root, pairs, model, *, on_batches=None):
    from . import machine_learning as ml
    from .ml_control_release import VERSION
    batches, sessions = [], []
    for sid, _ in pairs:
        folder = pure.select(root, sid)
        frames = ml.read_frames(folder.parent, sid, v2=True)
        if not frames["calibrated"] or any(m["power"] != "HIGH" or m["integration_ms"] != 300
                                           for m in frames["metadata"]):
            raise ValueError(f"{sid} requires calibrated High 300 ms data.")
        batches.extend(ml.inference_batches(frames))
        sessions.extend((sid, pure.scan_source(folder), m.get("xy_index", i))
                        for i, m in enumerate(frames["metadata"], 1))
    if on_batches is not None:
        on_batches(batches)
    reply = ml._run_worker(model, batches, Path(__file__).with_name("ml_pure_controls.py"))
    if reply.get("version") != VERSION or len(reply["rows"]) != len(sessions):
        raise ValueError("Invalid pure baseline result.")
    rows = []
    for (sid, source, point), row in zip(sessions, reply["rows"], strict=True):
        if (row["label"] not in pure.LABELS and not row["reason"]) or (row["label"] and row["reason"]):
            raise ValueError("Inconsistent control prediction.")
        rows.append(dict(session=sid, point=point, source=source, screening=row["reason"] or "PASS", **{model: row["label"]}))
    return rows


def analyze_scans(root, pairs, controls, model, title):
    if controls:
        rows = control_rows(root, pairs, model)
    else:
        rows, _ = pure._analyze(root, pairs[0][0], model, selected=list(pairs))
        title += f" | QC {rows[0]['qc_version']}"
    lines = [title]
    for sid, label in pairs:
        part = [r for r in rows if r["session"] == sid]
        scored = [r for r in part if label and r[model]]
        acc = ratio(sum(r[model] == label for r in scored), len(scored))
        counts = " / ".join(f"{pure.TITLES[k]} {sum(r[model] == k for r in part)}" for k in pure.LABELS)
        source = part[0]["source"]
        review = sum(r["screening"] != "PASS" for r in part)
        flag = "Invalid" if controls else "Joint review"
        lines.extend([f"{source} | {sid}", f"{counts} | Raw accuracy {acc} | {flag} {review}/{len(part)}"])
    return "\n".join(lines)


def format_result(history, report, is_control):
    family = "Pure baselines" if is_control else "V2.2"
    lines = [family]
    if report:
        lines.append("Retrospective holdout | 1,200 spectra")
        lines.append("Raw accuracy | Macro F1")
    lines.extend(history.values())
    if report:
        if not is_control:
            review = sum(r["review"] for r in report["holdout"]["by_class"].values())
            lines.append(f"Joint QC review {review}/1,200")
        else:
            lines.append("Three-class controls without rejection")
        candidate = report["mode"] == "Retrain"
        changed = report.get("overrides", "")
        lines.append("6,000 refit spectra | " + ("Fixed baseline" if is_control else
                     "Saved candidate" if candidate else "Review"))
        if candidate and not is_control:
            lines.extend(["V2.2 settings | " + (changed or "Defaults"), report["folder"]])
        elif changed and not is_control:
            lines.insert(1, "Preview only. Scores use saved settings.")
            lines.append("Retrain to apply " + changed)
        if candidate and report.get("config", {}).get("split", "original") != "original":
            lines.insert(1, "Different test grids. Scores cannot be compared directly.")
    return "\n".join(lines)


class Workflow:
    """One bounded station-local registry. Reuse a selection on both branches."""
    def __init__(self, sessions, training):
        self.root = sessions
        self.training = training
        self.items = OrderedDict()
        self.lock = Lock()
        self.fitting = Lock()

    def _remember(self, message, pairs, report=None, history=None, scans=None):
        key = uuid4().hex
        if pairs and scans is None:
            scans = ScanReport(self.root, pairs)
        with self.lock:
            self.items[key] = monotonic() + 3600, pairs, report, history or {}, scans
            while len(self.items) > 128:
                self.items.popitem(last=False)
        return dict(data_id=key, message=message)

    def _lookup(self, key):
        with self.lock:
            item = self.items.get(key)
        if not item or monotonic() >= item[0]:
            raise ValueError("Connect data_id from input_data or train_models and run again.")
        return item[1:]

    def inputs(self, request):
        if getattr(request, "analysis_mode", None) == "Multi-label":
            from .ml_multilabel_report import MultiReport
            if request.session_id == "@paper03" or not any((
                    request.session_id, request.session_id_2, request.session_id_3)):
                raise ValueError("Choose one to three scans, @reference or @mix5 for multi-label analysis.")
            pairs = define_inputs(self.root, request)
            return self._remember("Multi-label V3.0 | " + ", ".join(s for s, _ in pairs),
                                  pairs, scans=MultiReport(self.root, pairs))
        if request.session_id == "@paper03":
            from .ml_paper_report import PaperReport, select_grid
            pairs = select_grid(self.root, request)
            return self._remember("Paper trial | " + pairs[0][0], pairs, scans=PaperReport(self.root, pairs))
        pairs = define_inputs(self.root, request)
        msg = ("\n".join(f"{sid} | {pure.TITLES.get(truth, 'Unknown')}" for sid, truth in pairs)
               if pairs else "V2.2 training set | R6G, MB and DI water | 15 grids of 400 spectra")
        return self._remember(msg, pairs)

    def train(self, data_id, mode, advanced=""):
        pairs, report, history, scans = self._lookup(data_id)
        cfg = parse_settings(advanced)
        changes = summary(cfg)
        if report or history:
            raise ValueError("Connect train_models directly to input_data.")
        if pairs:
            if mode != "Review":
                raise ValueError("Training uses the 15 frozen grids. Clear all folder rows before Retrain.")
            return self._remember("Selected scans | Live weights only. No training or overrides.", pairs, scans=scans)
        if not self.fitting.acquire(blocking=False):
            raise ValueError("A combined run is already active.")
        try:
            # Validate the unchanged reference before spending time on a candidate.
            baseline = controls("Review")
            if mode == "Retrain" and cfg != DEFAULTS:
                message, report = self.training.run_all(mode, settings=cfg)
            else:
                message, report = self.training.run_all(mode)
            report.update(baseline=baseline, overrides=changes)
            if changes:
                message += ("\nCandidate settings | " if mode == "Retrain" else "\nPreview only | ") + changes
            message += "\nFixed baselines | Machine_Learning/" + baseline["folder"]
        finally:
            self.fitting.release()
        return self._remember(message, (), report)

    def evaluate(self, data_id, operation):
        pairs, report, prior, scans = self._lookup(data_id)
        key, title = MODELS[operation]
        baseline = operation.startswith("baseline_")
        # A branch can start with any model. Its predecessors supply display text only.
        history = {k: v for k, v in prior.items() if k.startswith("baseline_") == baseline}
        if report:
            scores = report["baseline"]["holdout"] if baseline else report["holdout"]["classifiers"]
            row = scores[key]
            history[operation] = f"{title}   {row['accuracy']:.2%}   |   {row['macro_f1']:.4f}"
        elif pairs:
            if baseline and getattr(scans, "multilabel", False) is True:
                history[operation] = scans.adapted(key, title)
                head = "Adapted multi-label baselines"
                if scans.adapted_replay:
                    head += " | Includes training data replay."
                message = "\n\n".join([head, *history.values(), scans.adapted_filename])
            elif baseline:
                history[operation] = scans.baseline(control_rows, key, title)
                header = "Pure baselines | No mixture class\nRaw votes | R6G / MB / DI Water"
                message = "\n".join([header, *history.values()])
            else:
                history[operation] = scans.analyze(key)
                if getattr(scans, "multilabel", False) is True:
                    message = history[operation] + "\n" + scans.filename
                else:
                    message = "\n".join([scans.header, *history.values(), scans.filename])
            return self._remember(message, pairs, None, history, scans)
        else:
            raise ValueError("Connect train_models for the full database or select 1-3 scans in input_data.")
        return self._remember(format_result(history, report, baseline), pairs, report, history)
