# Portable Raman machine learning

## Generate the two iHub workflows

Open an empty directory in PowerShell with the local Raman service connected. The [generator](../iHub_Raman/make_ml_workflow.py) reads the current broker registration and creates two new campaign files. Import the registered copies into the matching iHub project. The templates in this repository have no broker or workstation binding.

```powershell
$root = 'D:\Portable Raman'
& "$root\Portable_Raman_Environment\Scripts\python.exe" -E -s -B "$root\iHub_Raman\make_ml_workflow.py"
```

## 04 Raman Training Pipeline

The [04 template](../iHub_Raman/portable_Raman_campaigns/04%20Raman%20Training%20Pipeline.icmp) defaults to **Review**. The training node handles V2.2. V3.0 has a separate offline trainer.

| Input and mode | Behavior |
| --- | --- |
| Blank inputs with **Review** | Check the 15 recorded grids and review the existing V2.2 and baseline runs. No fit occurs. |
| One to three folders with **Review** | Use the installed models to analyze the selected scans. Supply known labels to score accuracy or leave them unknown. |
| Blank inputs with **Retrain** | Fit a separate V2.2 candidate using the selected [advanced parameters](../iHub_Raman/raman/ml_advanced.py). Keep the live models and baseline run unchanged. |

The eight menu entries consist of `input_data`, `train_models`, three V2.2 analysis nodes and three baseline nodes. Each branch has its own Text output. The analysis branch uses PCA-SVM, CNN and Transformer with joint screening. The baseline branch uses PCA-SVM, DeepCNN and RamanFormer. A changed grid split prevents direct comparison with the fixed baseline holdout.

### Local artifacts

Install the [ML dependencies](requirements.txt) in `Machine_Learning/.venv/`. The [V2.2 protocol](experiments/pure_300ms_v2_2_20261228/train_v22.py) uses 3,600 training, 1,200 validation and 1,200 held-out spectra from separate grids. The final classifiers were refitted on all 6,000 spectra. Use independent scans to test generalization.

The reference workstation keeps manifests and weights in `models/pure_300ms_v2_2_20261228/` and `models/pure_baseline_v1/`. Review also requires the matching run records under `experiments/<release>/run_01/` and the private training scans. The separate [baseline trainer](experiments/pure_baseline_v1/train_pure_baselines.py) retains the original workstation root and byte-level protocol checksum. The data, trained weights and generated reports stay local.

## 05 Raman Analysis and Baselines

1. Open **05 Raman Analysis and Baselines** and set `input_data` to **Multi-label**. Choose one to three completed, calibrated High 300 ms scans with paired dark frames. The [unbound 05 template](../iHub_Raman/portable_Raman_campaigns/05%20Raman%20Analysis%20and%20Baselines.icmp) leaves the folder blank. The generator preselects the third mixed grid on the reference workstation.
2. Leave truth set to **Unknown** for mixtures. To replay the five original mixed grids under `Test_Data/R6G_MB/`, enter `@mix5` on its own. To test new samples, select their folders individually.
3. Run the campaign once. Three Text panels report the V3.0 PCA-SVM, CNN and Transformer results. The fourth summarizes the [adapted PCA-SVM, DeepCNN and RamanFormer baselines](../iHub_Raman/ADAPTED_BASELINES.md). The workflow checks that both branches use the same ordered spectra.
4. Open `Machine_Learning/comparisons/` for two point-level CSVs with the same run prefix. The V3.0 file ends in `_multilabel.csv` and the baseline file ends in `_adapted_multilabel.csv`. Campaign 05 performs local inference only.

All six models test for R6G and MB independently. The five possible results are R6G only, MB only, R6G + MB, DI Water and Unknown. A dual call counts toward each dye total and once in the R6G + MB category. A spectrum with neither dye must pass the blank checks to count as DI Water. Excluded points count as Unknown. On known mixtures, report the fraction of spectra with both dyes detected. On pure samples, report the fraction with a false dual call. Report Unknown separately and include it in the denominator for both rates.

Multi-label inference requires both local releases under `Machine_Learning/models/`, in `multilabel_v3_0/` and `adapted_multilabel_v1/`. The repository includes the [offline baseline trainer](../iHub_Raman/train_adapted_baselines.py) and [CPU verification script](../iHub_Raman/verify_adapted_baselines.py). Weights, release manifests and the private training inventory stay on the workstation.

**Standard** mode retains the earlier shared mixture screen and pure-model votes. It requires the separate `models/mixture_six20_v1/` release. The [screen trainer](../iHub_Raman/train_mixture.py) writes a new candidate file. The paper pilot and standalone multi-label scripts support older projects. The current generator creates only 04 and 05.

### V3.0 training and local files

The [reader](experiments/multilabel_v3_0_20261231/source_v3.py) checks the private V2.2 split and point digests for 15 pure grids under `Data_Base/`. The [trainer](experiments/multilabel_v3_0_20261231/train_v3.py) uses 3,600 training, 1,200 validation and 1,200 internal test spectra. Synthetic profiles combine pure spectra within each partition. The final fit uses all 6,000 pure spectra. Measured mixtures in `Test_Data/` stay outside training.

To reproduce a candidate on the configured workstation, run `train_v3.py --out NEW_DIRECTORY` with the isolated ML interpreter. The script expects the original `D:/Portable Raman` layout and an unused output directory. It does not replace deployed models. Inference checks the pinned manifest, implementation and weight files in the local V3.0 release under `Machine_Learning/models/multilabel_v3_0/`. All scan files, split records, trained weights and comparison outputs stay local.

## Legacy comparisons

The [06 comparison template](../iHub_Raman/portable_Raman_campaigns/06%20Raman%20Pure%20Model%20Comparison.icmp) remains available for existing workflows. The `pure_compare` endpoint accepts up to three calibrated High 300 ms scans with matching dark references. Each name must resolve uniquely under `sessions/`, `Data_Base/R6G/`, `Data_Base/Methylene_Blue/` `Data_Base/DI_Water/` or a supported sample subfolder in `Test_Data/`. The [project UI](../Portable_Raman_UI/README.md) supports folder selection and manual input. Use `@reference` alone to replay the three original 01 grids.

The comparison writes point-level predictions and a summary CSV under `Machine_Learning/comparisons/`. Training replays and other scans are summarized separately.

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
