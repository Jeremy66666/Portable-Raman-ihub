"""Two independent Li-inspired PCA-SVM decisions (R6G, MB).

Li et al., doi:10.1117/1.JBO.18.2.027008, used a binary serum task,
triplicate means and leave-one-specimen-out evaluation. Here each row is
a spectrum, synthetic pairs can be positive for both dyes, and tuning uses
the caller's fixed validation grids. The polynomial filter approximates
Vancouver preprocessing. No labels or decisions are inferred from paths.
"""
import numpy as np
from scipy.spatial.distance import cdist


_BAND = slice((600 - 330) // 2, (1800 - 330) // 2 + 1)
_WIDTH = _BAND.stop - _BAND.start
_POLY = np.linalg.qr(np.polynomial.legendre.legvander(
    np.linspace(-1., 1., _WIDTH), 5), mode="reduced")[0]


def features(paired):
    """Use dark-subtracted spectra on the 330:2:3200 grid, before baseline removal."""
    paired = np.asarray(paired, dtype=np.float64)
    if paired.ndim != 2 or paired.shape[1] != 1436 or not np.isfinite(paired).all():
        raise ValueError("Expected finite, aligned dark-subtracted spectra.")
    out = np.zeros((len(paired), _WIDTH), dtype=np.float64)
    for start in range(0, len(paired), 512):
        raw = paired[start:start + 512, _BAND]
        work = raw.copy()
        # Orthogonal projection keeps the fifth-order fit well conditioned.
        # Clip at one residual SD above the fit, so photon noise is retained
        # while bright bands have less influence on the next iteration.
        for _ in range(24):
            baseline = (work @ _POLY) @ _POLY.T
            sigma = (work - baseline).std(axis=1, keepdims=True)
            work = np.minimum(work, baseline + sigma)
        residual = np.maximum(raw - (work @ _POLY) @ _POLY.T, 0.)
        # Trapezoidal integration at 2 cm^-1 spacing. Do not amplify roundoff
        # in a flat row. The caller handles detector and blank QC separately.
        area = (residual[:, 1:] + residual[:, :-1]).sum(axis=1, keepdims=True)
        floor = 1e-10 * np.maximum(1., abs(raw).max(axis=1, keepdims=True))
        np.divide(residual, area, out=out[start:start + len(raw)], where=area > floor)
    if not np.isfinite(out).all():
        raise ValueError("Invalid area-normalized spectra.")
    return out


def scores(model, x):
    """Return two signed margins, with positive meaning dye detected."""
    x = np.asarray(x, dtype=np.float64)
    if x.ndim != 2 or x.shape[1] != _WIDTH or not np.isfinite(x).all():
        raise ValueError("Expected finite 600-1800 cm^-1 area-normalized features.")
    projected = (x - model["mean"]) @ model["components"].T
    margins = np.empty((len(x), 2), dtype=np.float64)
    for k in range(2):
        sv, dual = model[f"sv{k}"], model[f"dual{k}"]
        gamma, bias = float(model[f"gamma{k}"]), float(model[f"bias{k}"])
        if gamma == 0.:
            margins[:, k] = projected @ (dual @ sv) + bias
        else:
            for start in range(0, len(x), 256):
                d2 = cdist(projected[start:start + 256], sv, metric="sqeuclidean")
                margins[start:start + len(d2), k] = np.exp(-gamma * d2) @ dual + bias
    if not np.isfinite(margins).all():
        raise ValueError("Non-finite SVM margins.")
    return margins


def _arrays(x, y):
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y)
    if (x.ndim != 2 or x.shape[1] != _WIDTH or not np.isfinite(x).all()
            or y.shape != (len(x), 2) or not np.isin(y, [0, 1]).all()
            or any(len(np.unique(y[:, k])) != 2 for k in range(2))):
        raise ValueError("Each split needs 601 features and two nonconstant binary targets.")
    return x, y.astype(np.int32)


def fit(x_train, y_train, x_val, y_val, x_full, y_full):
    """Select each kernel on validation accuracy, then refit PCA and both heads."""
    from sklearn.decomposition import PCA
    from sklearn.svm import SVC
    from threadpoolctl import threadpool_limits

    x_train, y_train = _arrays(x_train, y_train)
    x_val, y_val = _arrays(x_val, y_val)
    x_full, y_full = _arrays(x_full, y_full)
    # Subset of the power-of-two search. Li's Eq. 3 specifies Gaussian
    # width sigma. LIBSVM instead takes gamma = 1 / (2 * sigma**2).
    choices = [dict(kernel="linear", C=c) for c in (1., 32.)]
    choices += [dict(kernel="rbf", C=c, gamma=1. / (2. * (2.**s)**2))
                for c in (2., 32., 512.) for s in (-5, -7, -9)]
    report = dict(method="Li-inspired dual binary SVM", pca_components=20,
                  validation_metric="binary accuracy per head, first best on ties",
                  positive_rule="margin > 0", band_cm_1=[600, 1800, 2],
                  preprocessing="fifth-order iterative clipping, 24 steps, positive area normalization",
                  train_rows=len(x_train), validation_rows=len(x_val), refit_rows=len(x_full),
                  selected={}, trials={})

    def projection(a):
        pca = PCA(n_components=20, svd_solver="full").fit(a)
        if pca.explained_variance_[-1] <= np.finfo(float).eps * pca.explained_variance_[0]:
            raise ValueError("Insufficient PCA training rank.")
        return pca, pca.transform(a)

    with threadpool_limits(limits=1, user_api="blas"):
        pca, z = projection(x_train)
        v = pca.transform(x_val)
        for k, dye in enumerate(("R6G", "MB")):
            trials = []
            for params in choices:
                clf = SVC(**params).fit(z, y_train[:, k])
                correct = int(((clf.decision_function(v) > 0.) == y_val[:, k]).sum())
                trials.append(dict(params=params, correct=correct, accuracy=correct / len(v)))
            report["trials"][dye] = trials
            report["selected"][dye] = max(trials, key=lambda r: r["correct"])["params"]

        pca, z = projection(x_full)
        model = dict(mean=pca.mean_, components=pca.components_)
        # Verify across the refit rows, including any appended synthetic pairs.
        probe = np.linspace(0, len(z) - 1, min(256, len(z)), dtype=int)
        reference = []
        for k, dye in enumerate(("R6G", "MB")):
            params = report["selected"][dye]
            clf = SVC(**params).fit(z, y_full[:, k])
            model[f"sv{k}"] = clf.support_vectors_
            model[f"dual{k}"] = clf.dual_coef_[0]
            model[f"gamma{k}"] = np.asarray(params.get("gamma", 0.))
            model[f"bias{k}"] = np.asarray(clf.intercept_[0])
            reference.append(clf.decision_function(z[probe]))
        expected = np.column_stack(reference)
        actual = scores(model, x_full[probe])
        np.testing.assert_allclose(actual, expected, rtol=1e-7, atol=1e-7)
        report["export_max_abs_error"] = float(np.max(abs(actual - expected)))
    return model, report
