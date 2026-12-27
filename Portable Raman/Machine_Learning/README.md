# Portable Raman machine learning

In iHub, open **+ → Services → MACHINE LEARNING → Machine_Learning** and select a model. Connect its `message` output to **Text** to view the results.

## Compare pure samples at High 300 ms

Open [06 Raman Pure Model Comparison](../iHub_Raman/portable_Raman_campaigns/06%20Raman%20Pure%20Model%20Comparison.icmp). Set `session_id` in **pure_compare** to the exact name of a completed, calibrated High 300 ms scan with a matching dark frame. The folder must occur exactly once under `sessions/`, `Data_Base/R6G/`, `Data_Base/Methylene_Blue/` or `Data_Base/DI_Water/`. Run the campaign and open **Text → Preview**. The comparison writes one row per point to `Machine_Learning/comparisons/pure_*.csv`.

PCA-SVM, CNN and Transformer each predict one of R6G, methylene blue or DI water. The summary excludes points marked `REVIEW`, including spectra with any clipped pixels. The individual `pca_svm`, `cnn` and `transformer` endpoints and their `_v2` aliases use these same classifiers.

The default `@reference` replays the three original 20 × 20 training grids (1,200 spectra). Use separate acquisitions to assess generalization. The [training script](experiments/pure_300ms_20261227/train_pure_300ms.py) uses those three grids and writes a separate run directory. Training does not replace the models used by iHub.

Set up the [ML environment](requirements.txt) in `Machine_Learning/.venv/`. The [inference worker](../iHub_Raman/raman/ml_pure_worker.py) verifies the release manifest and model checksums. Supply the matching `manifest.json`, `pca_svm.joblib`, `cnn.pt` and `transformer.pt` in `Machine_Learning/models/pure_300ms_20261227/`. Measurements, model files and generated reports stay on the workstation.

For individual model nodes, you can supply the measurement in either of two ways.

- **Saved session** — Enter the exact High 300 ms scan folder name in `session_id`.
- **Connected campaign** — Connect Auto Focus, Line Scan, Grid Scan, or Globus Transfer directly to the model. Leave `session_id` blank to use the session returned by that step.

## Inspect a saved scan

- [07 Raman Model Comparison](../iHub_Raman/NEURAL_V2.md) is an older template with separate Text previews. The current service routes its three model calls to the pure-sample classifiers.
- [08 Raman Preprocessing and QC](../iHub_Raman/PREPROCESS_08.md) shows raw and normalized spectra and exports detector counts, aligned spectra, quality checks and an interactive report under `preprocessing/`. Supply the original session to each campaign.
- [Raman ML Analysis](../Raman_Notebook/README.md) runs the four-model comparison below on a synchronized snapshot in Jupyter.

## Legacy four-model comparison

Generate the [legacy baseline template](../iHub_Raman/make_baseline_campaign.py). Enter a completed session's folder name in `baseline_compare`, run the campaign, and open **Text → Preview**. The comparison saves a local CSV in `Machine_Learning/comparisons/` with four rows per measurement point, one per model. Running this template on its own does not start a scan, upload data, or train a model.

| Endpoint | Model |
| --- | --- |
| `pca_svm_v2` | [PCA-SVM V2.1](../iHub_Raman/raman/ml_v2.py) with peak features and projections onto reference spectra |
| `baseline_pca_svm` | PCA-SVM baseline |
| `baseline_cnn` | DeepCNN baseline |
| `baseline_ramanformer` | RamanFormer baseline |

All four models share the V2 preprocessing and quality checks. The pipeline verifies the saved Raman shift axis against the session's calibration, subtracts the dark frame pixel by pixel, and corrects the baseline. It then interpolates each spectrum onto a grid from 330 to 3200 cm⁻¹ in steps of 2 cm⁻¹.

For spectra that pass the checks, the comparison reports each component with a score of **0.50 or higher** as a candidate.

| Result | Interpretation |
| --- | --- |
| `UNKNOWN` | The spectrum passed the checks, but no component reached the threshold. |
| `REJECTED` | The spectrum failed a shared quality check. Use any raw scores on that row for troubleshooting only. |

Measuring classification accuracy requires independently verified sample labels.

### Run the comparison from PowerShell

On a configured workstation, start in the `Portable Raman` directory and replace the placeholder with the full session folder name.

```powershell
Set-Location -LiteralPath '.\iHub_Raman'
$id = 'REPLACE_WITH_FULL_SESSION_FOLDER_NAME'
& '..\Portable_Raman_Environment\Scripts\python.exe' -B -E -s -X utf8 -c "from pathlib import Path; import sys; from raman.machine_learning import compare; print(compare(Path('../sessions'), sys.argv[1])['message'])" $id
```

### Training and model files

The [V2.1 training script](../iHub_Raman/train_pca_v2.py) and [baseline training script](../iHub_Raman/train_baselines.py) use local reference data. The two neural network baselines use [pinned upstream implementations](https://github.com/asineesh/Benchmark_Raman_DeepLearning/tree/56b715e0dddcd3ef356777e3e539c14a19a7a0ca/models) and retain the [MIT license](../iHub_Raman/raman/benchmark_raman/LICENSE).

The inference code verifies model file hashes. Paths below are relative to `Machine_Learning/`.

- V2.1 and the QC report require `models/pca_svm_v2_1/model.joblib`.
- The archived neural V2.1 worker requires `cnn_v2.pt` and `transformer_v2.pt` in `models/neural_v2_1/`. See the [neural training script](../iHub_Raman/train_neural_v2.py) for the offline training procedure.
- The four-model comparison also requires `pca_svm.joblib`, `deepcnn.pt`, and `ramanformer.pt` in `models/literature_v1/`.

## Archived models

| Historical name | Archived version | Local source directories |
| --- | --- | --- |
| `pca_svm` | SVM4 v7 multilabel branch. Its four weight files match v5, so it uses the archive's shared copy. | `source/pca_svm/training/` and `source/pca_svm/inference/` |
| `cnn` | CNN3_1, SE-ResNet1D v3 mixture model | `source/cnn/training/` and `source/cnn/inference/` |
| `transformer` | Transformer5_1, ViT-1D v2 mixture model | `source/transformer/training/` and `source/transformer/inference/` |

The public repository includes the [iHub interface](../iHub_Raman/raman/machine_learning.py), [archived inference worker](../iHub_Raman/raman/ml_infer.py), and [archive organizer](../iHub_Raman/organize_ml.py). The directories in the table are local to the workstation. This repository directory excludes model weights, research data, training notebooks, and historical scripts. Set up the local environment and the required model files before running inference.

### Inputs and results

The archived models accept completed instrument sessions from Auto Focus, Grid Scan, or 1D Scan. They use the final spectrum at each position. For Auto Focus, this is the independent repeat measurement.

The pipeline subtracts the dark frame from the same session, discards the first 90 pixels, and keeps 1,958 values. It then applies the original model's baseline correction and normalization. The output explains any rejection for low signal. PCA-SVM also checks reconstruction error.

The three scores at each position correspond to R6G, methylene blue, and adenine, in that order. The archived models report each component scoring **0.40 or higher** as a candidate. If none reaches the threshold, the result is `UNKNOWN`. Focus standards may fall outside the training classes. Use these scores for research only. They do not establish concentrations or validate chemical identities.

## Local files and setup

| Path | Contents |
| --- | --- |
| `index.csv` | Relative paths, original paths, and SHA-256 hashes. The original files, historical weights, and datasets remain in `../Portable_Raman_Reference_Data/Research_20261027/Analysis/`. |
| `source/` | Historical scripts and notebooks, including their original hard-coded paths, training side effects, and experiment versions. Each model's `variants/` directory holds pure-substance and other variants. Reproduce these experiments in an isolated environment. |
| `benchmark/` | The archived Figure 4 evaluation uses a separate data split and a 0.50 threshold. Keep results from different versions separate. The scripts expect the original project's data layout. |
| `models/` | Inference weights and configuration files for each version. iHub launches a separate local inference process through [machine_learning.py](../iHub_Raman/raman/machine_learning.py). |

To restore the local setup from an existing archive, start in the `Portable Raman` directory.

1. Run `iHub_Raman/organize_ml.py` with the controller's Python interpreter. The organizer preserves the originals. If a working copy has changed, it stops and lists the conflicts.
2. Use Python 3.14 to create `Machine_Learning/.venv`.
3. Install the packages in `Machine_Learning/requirements.txt` into that environment.
