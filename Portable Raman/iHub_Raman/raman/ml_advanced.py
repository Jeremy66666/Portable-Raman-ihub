"""Local V2.2 candidate options. No paths, scripts or live model writes."""
import json
import math


DEFAULTS = dict(normalization="minmax", split="original", seed=42,
                pca_components=20, kernel="rbf", svm_c="auto", gamma="auto",
                cnn_epochs=30, cnn_lr=0.0007, cnn_batch=64,
                transformer_epochs=30, transformer_lr=0.0007, transformer_batch=64,
                water_quantile=0.99, dye_similarity="auto")
CHOICES = {"normalization": ("minmax", "l2"), "split": ("original", "swap", "seeded"),
           "kernel": ("rbf", "linear")}
LIMITS = {"seed": (0, 2147483647), "pca_components": (2, 128), "svm_c": (0.0001, 1000),
          "gamma": (0.000001, 10), "water_quantile": (0.90, 1), "dye_similarity": (0, 1)}
for model in ("cnn", "transformer"):
    LIMITS.update({model + "_epochs": (1, 100), model + "_lr": (0.000001, 0.01),
                   model + "_batch": (16, 128)})


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate advanced option.")
    return obj


def parse_settings(raw):
    """Expand the editor's partial object. Check again inside the training process."""
    if not isinstance(raw, str) or len(raw) > 2048:
        raise ValueError("Invalid advanced settings.")
    try:
        fields = json.loads(raw or "{}", object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("Invalid advanced settings. Reset the options and try again.") from None
    if not isinstance(fields, dict) or fields.keys() - DEFAULTS.keys():
        raise ValueError("Unknown advanced option.")
    cfg = DEFAULTS.copy()
    for k, value in fields.items():
        if type(value) not in (int, float, str):
            raise ValueError(f"Invalid value for {k}.")
        if k in CHOICES:
            if value not in CHOICES[k]:
                raise ValueError(f"Select a supported {k}.")
        elif (DEFAULTS[k] == "auto" and value == "auto") or (k == "gamma" and value == "scale"):
            cfg[k] = value
            continue
        else:
            low, high = LIMITS[k]
            try:
                value = float(value)
            except (ValueError, OverflowError):
                raise ValueError(f"Enter a number for {k}.") from None
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{k} must be between {low} and {high}.")
            if type(DEFAULTS[k]) is int:
                if not value.is_integer():
                    raise ValueError(f"{k} must be a whole number.")
                value = int(value)
            if k.endswith("_batch") and value not in (16, 32, 64, 128):
                raise ValueError("Select batch size 16, 32, 64 or 128.")
        cfg[k] = value
    if cfg["kernel"] == "linear" and cfg["gamma"] != "auto":
        raise ValueError("Use Auto gamma for a linear kernel.")
    return cfg


def summary(cfg):
    return ", ".join(f"{k}={v}" for k, v in cfg.items() if DEFAULTS[k] != v)
