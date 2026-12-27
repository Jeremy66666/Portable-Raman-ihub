"""Public iHub capability names and their Campaign Builder operations."""

# The shared iHub registry identifies services by name across projects.
# The unqualified globus-transfer service belongs to EBL.
RAMAN_SERVICE = "portable-raman"
TRANSFER_SERVICE = "raman-globus-transfer"
ML_SERVICE = "raman-machine-learning"
NEURAL_V2 = ("cnn_v2", "transformer_v2")
BASELINES = ("baseline_pca_svm", "baseline_cnn", "baseline_ramanformer")
COMPARE = "baseline_compare"
PURE_COMPARE = "pure_compare"

CAPABILITIES = {
    "Portable_Raman": frozenset({"open_controller", "calibration", "auto_focus", "grid_scan", "line_scan"}),
    "Globus_Transfer": frozenset({"globus_transfer"}),
    "Machine_Learning": frozenset({"pca_svm", "pca_svm_v2", "cnn", "transformer",
                                   *NEURAL_V2, *BASELINES, COMPARE, PURE_COMPARE, "preprocess_spectra"}),
}
