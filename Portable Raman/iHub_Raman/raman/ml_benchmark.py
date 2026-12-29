"""Campaign 06 reports. Truth is supplied after classification and never sent to a model."""
from collections import Counter
from itertools import groupby


def percent(n, d):
    return round(100.0 * n / d, 4) if d else None


def ratio(n, d):
    return f"{n}/{d} ({percent(n, d):.2f}%)" if d else "N/A"


def benchmark(rows, display, titles):
    """Report point-weighted counts, keeping replays and new scans separate."""
    sessions = [(sid, list(group)) for sid, group in groupby(rows, lambda r: r["session"])]
    totals = {}
    for _, group in sessions:
        totals.setdefault(group[0]["source"], []).extend(group)
    summary, text = [], []
    blocks = [(True, key, group) for key, group in totals.items()]
    blocks.extend((False, sid, group) for sid, group in sessions)
    for pooled, sid, points in blocks:
        n = len(points)
        truth = [r for r in points if r["ground_truth"]]
        passed = [r for r in points if r["screening"] == "PASS"]
        passed_known = [r for r in passed if r["ground_truth"]]
        # Joint acceptance requires three matching labels.
        qc_version = points[0].get("qc_version", "V2.2")
        joint_correct = sum(r["pca_svm"] == r["ground_truth"] for r in passed_known)
        if pooled:
            text.append(f"{sid} | {n:,} spectra | {len(truth):,} labeled")
        else:
            name = titles.get(points[0]["ground_truth"], "Unknown")
            text.append(f"\n{sid} | Truth: {name} | {n} points")
        show = pooled or len(sessions) > 1
        for m, title in display.items():
            scored = [r for r in truth if r[m]]
            correct = sum(r[m] == r["ground_truth"] for r in scored)
            rejected = sum(r[m + "_qc"] != "PASS" for r in points)
            qc_scored = [r for r in scored if r[m + "_qc"] == "PASS"]
            qc_correct = sum(r[m] == r["ground_truth"] for r in qc_scored)
            summary.append(dict(
                scope="pooled" if pooled else "scan", source=points[0]["source"],
                session="" if pooled else sid, ground_truth="" if pooled else points[0]["ground_truth"],
                version=points[0]["version"], qc_version=qc_version, model=title, total=n, labeled=len(truth),
                no_prediction=sum(not r[m] for r in points), scored=len(scored), correct=correct,
                raw_accuracy_pct=percent(correct, len(scored)), model_qc_rejected=rejected,
                model_qc_rejection_pct=percent(rejected, n), model_qc_scored=len(qc_scored),
                model_qc_correct=qc_correct, model_qc_accuracy_pct=percent(qc_correct, len(qc_scored)),
                joint_rejected=n-len(passed), joint_rejection_pct=percent(n-len(passed), n),
                joint_scored=len(passed_known), joint_correct=joint_correct,
                joint_accuracy_pct=percent(joint_correct, len(passed_known))))
            if show:
                text.append(f"{title}   Accuracy {ratio(correct, len(scored))}   "
                            f"QC rejection {ratio(rejected, n)}")
        if show:
            text.append(f"{qc_version} joint rejection {ratio(n-len(passed), n)}   "
                        f"Accepted accuracy {ratio(joint_correct, len(passed_known))}")
        if not pooled:
            counts = Counter(r["pca_svm"] for r in passed)
            text.append("Joint accepted: " + " / ".join(f"{t} {counts[k]}" for k, t in titles.items())
                        + f" | Review {n-len(passed)}")
            if len(truth) < n:
                for m, title in display.items():
                    raw = Counter(r[m] for r in points)
                    text.append(f"{title} raw: " + " / ".join(f"{t} {raw[k]}" for k, t in titles.items())
                                + f" | No prediction {raw['']}")
    text.extend(["", "Accuracy uses labeled raw predictions, including flagged predictions.",
                 "Model QC applies the same checks to each prediction alone. Joint QC also requires agreement.",
                 "Rejection uses all points. Unknown truth or no predictions gives N/A accuracy."])
    return summary, text
