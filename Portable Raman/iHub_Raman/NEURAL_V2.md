# Portable Raman CNN and Transformer V2.1

Open **07 Raman Model Comparison** in the Portable Raman iHub project. In Task Group 1, expand Saved scan, enter a completed local session folder name in the session_id field and run. Expand the three Text previews to compare the same point numbers. Use the final repeat for Auto Focus and the individual measurement points for 1D and Grid. This graph has no acquisition, motion, laser or transfer nodes.

## Model inputs and outputs

- V2.0 reuses the frozen PCA-SVM pipeline. Validate the session axis and dark pairing, subtract dark once, drop 90 detector pixels, correct the baseline and interpolate to 1,436 shifts from 330 to 3,200 cm⁻¹ at a spacing of 2 cm⁻¹. Archived training data already corrected for dark and baseline enter at alignment. Never apply today's calibration to historical data.
- V2.1 retrains the in-house SE-ResNet1D and 1D vision transformer on the same parent-disjoint split as PCA-SVM V2.1. The smaller residual CNN retains 16 spectral regions before classification. The transformer has 30 patches with 48 samples each, four trailing zeros and four attention blocks. The three sigmoid scores are evaluated independently at 0.50. The archived cnn and transformer endpoints retain their original weights and inputs.
- Each model has two training runs with seed 42, one using per-spectrum min-max normalization and one using per-wavenumber standardization fitted to training rows. Pick the best validation macro-F1 across epochs and transforms. The standardization statistics are checked against the frozen PCA-SVM training scaler. Selection does not use silicon or the test split. This is an exploratory internal benchmark.
- REJECTED indicates unusable data or a spectrum outside the training domain. Shared V2 checks include saturation, weak signal, reference shape and PCA residual. A rejection is not proof of chemical absence or a positive identification of silicon. Raw neural scores on these rows are for audit only. UNKNOWN means the spectrum passed those checks but none of R6G, methylene blue and adenine reached the reporting threshold. Scores are neither concentrations nor calibrated chemical probabilities.
- The shared domain check can reject genuine targets. Inspect coverage and full-denominator exact matches alongside accepted-only metrics. Evaluate independently prepared samples across substrate batches, acquisition dates, blanks, targets and real mixtures. Ten points on one wafer represent a single sample group.

## Offline reproducibility

From the Portable Raman directory, choose a new output directory for every training run.

~~~powershell
& ".\Machine_Learning\.venv\Scripts\python.exe" -B -E -s -X utf8 ".\iHub_Raman\train_neural_v2.py" --root . --out ".\Machine_Learning\experiments\neural_repeat_01"
~~~

The training script writes a metrics file, checkpoint hashes and CSVs for the internal split and archived sessions. Deployment is separate. Inference checks the approved weights in Machine_Learning/models/neural_v2_1 against the SHA-256 values in raman/ml_neural_v2.py. It also verifies the original PCA-SVM bundle via raman/ml_v2.py. The installation does not replace the original CNN, transformer, literature controls, PCA weights or notebook.
