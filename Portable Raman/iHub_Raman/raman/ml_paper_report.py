"""Read-only paper trial. Only the third held-out mixture grid can be selected."""
from math import isfinite
from pathlib import Path

from . import ml_pure as pure
from .ml_scan_report import MIX_SCANS, ScanReport, counts

TRIAL = "liu-raw-2017-run1"
GRID = MIX_SCANS[2]


def select_grid(root, request):
    if (request.session_id != "@paper03" or request.session_id_2 or request.session_id_3 or
            any(v != "Unknown" for v in (request.truth, request.truth_2, request.truth_3))):
        raise ValueError("Use @paper03 alone with Unknown labels.")
    if pure.select(root, GRID).parent != root.parent / "Test_Data" / "R6G_MB":
        raise ValueError("Expected mixed test grid 03 in Test_Data/R6G_MB.")
    return ((GRID, ""),)


def trial_rows(batches, controls):
    reply = pure.ml._run_worker(TRIAL, batches, Path(__file__).with_name("ml_liu_worker.py"))
    if (reply.get("version") != TRIAL or len(reply.get("rows", [])) != 100 or
            len(controls) != 100 or tuple(reply.get("labels", ())) != pure.LABELS):
        raise ValueError("Invalid Liu trial result or class order.")
    rows = []
    for control, prediction in zip(controls, reply["rows"], strict=True):
        valid = bool(control["deepcnn"])
        label, scores = prediction["label"], prediction["scores"]
        if (control["session"] != GRID or bool(label) != valid or
                (valid and (label not in pure.LABELS or len(scores) != 3 or
                            any(not isfinite(n) or not 0 <= n <= 1 for n in scores) or
                            abs(sum(scores)-1) > 1e-5 or scores.index(max(scores)) != pure.LABELS.index(label)))
                or (not valid and (scores or prediction["reason"] != control["screening"]))):
            raise ValueError("Invalid trial scores or inconsistent quality control.")
        rows.append(dict(session=GRID, point=control["point"], source=control["source"],
                         screening=control["screening"], liu_raw=label, version=TRIAL,
                         **dict(zip(pure.LABELS, scores or ("", "", ""), strict=True))))
    if len(set(r["point"] for r in rows)) != 100:
        raise ValueError("Duplicate grid position identifier.")
    return rows


class PaperReport(ScanReport):
    """Use the same batches for frozen controls and for the paper CNN."""
    def check(self, batches):
        if self.pairs != ((GRID, ""),) or sum(len(b["points"]) for b in batches) != 100:
            raise ValueError("Paper trial requires the complete 100-point mixed grid 03.")
        super().check(batches)

    def _compute(self):
        super()._compute()
        self.header = "Test 03 | No single-label accuracy\n" + self.header
        self.models = {k: v.splitlines()[0] for k, v in self.models.items()}

    def baseline(self, fn, key, title):
        with self.lock:
            def capture(batches):
                self.check(batches)
                inputs.extend(batches)

            inputs = []
            rows = fn(self.root, self.pairs, key, on_batches=capture)
            if len(rows) != 100:
                raise ValueError("Expected 100 control predictions.")
            self.save("_baseline_" + key, rows)
            base = f"Existing {title}   {counts(rows, key)} | Invalid {sum(not r[key] for r in rows)}"
            if key == "pca_svm":
                return base + "\nLi | Unavailable. Insufficient independent triplicate means for 20 PCs."
            if key == "ramanformer":
                return base + "\nKoyun | Unavailable. No ratio-labeled mixture training set."
            if key != "deepcnn":
                raise ValueError("Unknown trial branch.")
            trials = trial_rows(inputs, rows)
            path = self.save("_liu_raw", trials)
            n = sum(not row["liu_raw"] for row in trials)
            return (base + f"\nLiu raw CNN pilot   {counts(trials, 'liu_raw')} | Invalid {n}\n" + path)

