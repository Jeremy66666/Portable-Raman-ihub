"""Per-spectrum QC for the three pure High 300 ms models. No acquisition code."""
import numpy as np
from scipy.ndimage import uniform_filter1d
from raman import ml_v2

VERSION = "pure-300ms-20261228-v2.2"
QC_VERSION = "V2.3"
LABELS = ("R6G", "Methylene_Blue", "DI_Water")
MODELS = ("pca_svm", "cnn", "transformer")
BLANK = LABELS.index("DI_Water")
FEATURES = ("span_counts", "roughness", "band_contrast", "spike_contrast")
TAIL = .99
# Stored in the frozen V2.2 training bundle. Retain for fitting compatibility only.
MIN_BROAD_SNR = 1.0
# C15471, High 300 ms. Twice the largest signed contrast (26 counts)
# across 17 unique training OFF captures in both orders, excluding Test_Data.
MIN_EDGE_COUNTS = 52.0


def edge_contrast(paired, axis):
    """Station-specific dark check, not a water peak or proof of emission.

    Use raw minus its own dark *before* cropping, baseline removal or scaling.
    A constant detector offset cancels. The edge never enters model features.
    """
    low = (axis >= 120) & (axis < 230)
    ref = (axis >= 330) & (axis < 620)
    if low.sum() < 30 or ref.sum() < 80:
        return None
    return float(np.median(paired[low]) - np.median(paired[ref]))


def observations(aligned, continuum):
    """Use count-scale rows before minmax. Continuum is paired raw-minus-dark."""
    a = np.asarray(aligned, dtype=np.float64)
    b = np.asarray(continuum, dtype=np.float64)
    if (a.ndim != 2 or a.shape[1] != len(ml_v2.GRID) or b.shape != a.shape
            or not np.isfinite(a).all() or not np.isfinite(b).all()):
        raise ValueError("Expected finite spectra on the calibrated grid")
    mid = np.median(a, axis=1, keepdims=True)
    dev = a - mid
    sigma = 1.4826 * np.median(abs(dev), axis=1)
    safe = np.maximum(sigma, 1.e-9)
    span = np.ptp(np.percentile(a, (5, 95), axis=1), axis=0)
    rough = np.std(np.diff(a, axis=1), axis=1) / np.maximum(a.std(axis=1), 1.e-9)
    band = uniform_filter1d(dev, size=7, axis=1)[:, 3:-3].max(axis=1) / safe
    spike = abs(dev).max(axis=1) / safe
    broad = uniform_filter1d(b, size=51, axis=1)[:, 25:-25].std(axis=1) / safe
    return np.column_stack([span, rough, band, spike, broad, sigma])


def location_scale(features):
    center = np.median(features, axis=0)
    scale = 1.4826 * np.median(abs(features - center), axis=0)
    if (scale < 1.e-8).any() or not np.isfinite(scale).all():
        raise ValueError("Degenerate training reference")
    return center, scale


def fit_blank(obs, labels, groups):
    """Score water by leaving its entire acquisition out of the reference."""
    water = np.asarray(labels) == BLANK
    x = np.asarray(obs)[water, :len(FEATURES)]
    g = np.asarray(groups)[water]
    if len(set(g)) < 3 or not np.isfinite(x).all():
        raise ValueError("At least three measured water groups required")
    scores = np.empty(len(x))
    folds = []
    for group in sorted(set(g)):
        hold = g == group
        center, scale = location_scale(x[~hold])
        scores[hold] = abs((x[hold] - center) / scale).max(axis=1)
        folds.append(dict(session=str(group), n=int(hold.sum()),
                          median=float(np.median(scores[hold]))))
    # Empirical operating point, not a finite-sample coverage guarantee.
    limit = float(np.quantile(scores, TAIL, method="higher"))
    center, scale = location_scale(x)
    return dict(features=list(FEATURES), center=center.tolist(), scale=scale.tolist(),
                folds=folds, tail=TAIL, limit=limit, broad_min=MIN_BROAD_SNR)


def screen(x, obs, pack, predictions, errors, *, edge_counts, report_individual=False):
    """No true labels, file names, scan IDs or other points enter the decision."""
    gate = pack["water_qc"]
    if (pack["version"] != VERSION or tuple(pack["labels"]) != LABELS
            or tuple(gate["features"]) != FEATURES or set(predictions) != set(MODELS)):
        raise ValueError("Incompatible quality model")
    votes = np.column_stack([predictions[name] for name in MODELS])
    edges = np.asarray(edge_counts, dtype=np.float64)
    if (votes.shape != (len(x), 3) or not np.isin(votes, range(3)).all()
            or obs.shape != (len(x), 6) or len(errors) != len(x) or edges.shape != (len(x),)):
        raise ValueError("Invalid input batch")
    z = abs((obs[:, :len(FEATURES)] - np.asarray(gate["center"])) / np.asarray(gate["scale"]))
    coeff = ml_v2.unit_shapes(x) @ pack["references"].T
    old_reasons = ml_v2.quality(x, errors, pack)

    def assess(i, label):
        # None means the three votes disagree. Only the joint decision requires consensus.
        flags = []
        if (not np.isfinite(obs[i]).all() or not np.isfinite(z[i]).all()
                or not np.isfinite(coeff[i]).all() or not np.isfinite(errors[i])
                or obs[i, 5] <= 1.e-9 or obs[i, 0] <= 1.e-9):
            flags.append("invalid signal statistics")
        if label is None:
            flags.append("model disagreement")
        elif label == BLANK:
            if not np.isfinite(edges[i]):
                flags.append("missing detector edge contrast")
            elif edges[i] < MIN_EDGE_COUNTS:
                flags.append("dark-like detector edge contrast")
            flags.extend(k for k, value in zip(FEATURES, z[i], strict=True) if value > gate["limit"])
        else:
            # Keep both dye protections and compare to the predicted dye itself.
            if coeff[i, label] < pack["min_similarity"]:
                flags.append("low dye similarity")
            if errors[i] > pack["recon_limit"]:
                flags.append("high PCA reconstruction error")
        return " | ".join(flags) or "PASS"

    audit = []
    for i, labels in enumerate(votes):
        label = int(labels[0])
        unanimous = bool(np.all(labels == label))
        row = dict(screening=assess(i, label if unanimous else None),
                   route=LABELS[label] if unanimous else "disagreement",
                   old_screening=old_reasons[i] or "PASS", similarity=float(coeff[i].max()),
                   reconstruction_error=float(errors[i]), water_score=float(z[i].max()),
                   water_limit=gate["limit"], broad_snr=float(obs[i, 4]),
                   edge_contrast_counts=float(edges[i]) if np.isfinite(edges[i]) else None)
        row.update({k: float(v) for k, v in zip(FEATURES, obs[i, :4], strict=True)})
        if report_individual:
            row["individual"] = {name: row["screening"] if unanimous else assess(i, int(vote))
                                 for name, vote in zip(MODELS, labels, strict=True)}
        audit.append(row)
    return audit
