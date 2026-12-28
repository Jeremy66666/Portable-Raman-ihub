# Raman Intelligence Lab

The Windows application explores completed Raman scans and runs the same analysis modules as iHub Campaign 07. The [hosted viewer](hosted/) has a separate sign-in page and reads archived measurements.

## Local prerequisites

Keep this folder under `Portable Raman` or set `RAMAN_ROOT` to the workstation's existing installation. The launcher uses `Machine_Learning\.venv\Scripts\python.exe` for the server and `Portable_Raman_Environment\Scripts\python.exe` for the job worker. Install the [ML dependencies](../Machine_Learning/requirements.txt) in the ML environment.

The application expects the matching local scans in `Data_Base` and `sessions`, release files under `Machine_Learning/models`, and completed `run_01` reports for both `pure_300ms_v2_2_20261228` and `pure_baseline_v1` under `Machine_Learning/experiments`. The startup page loads the saved reports. A source checkout alone does not contain those private artifacts.

## Open and close

Double-click **Start Raman Lab.cmd** to open [the lab](http://127.0.0.1:8767/). The launcher reuses a running instance. Closing a tab leaves the local server running. **Stop Raman Lab.cmd** asks the lab to exit only when idle. Start it again after a PC restart.

The server listens on IPv4 loopback only. Its HTTP API is intended for a trusted local workstation. Keep the port private. No cloud service, device connection or additional sign-in is needed. The site uses local Raman Python installations and the analysis modules under `iHub_Raman`. It does not initiate acquisition, motion or file transfers.

## Tools

- **Spectrum** opens a completed scan. Click a position or enter a point number. Switch between raw counts, matched dark, dark removal, baseline correction and normalization. CSV export uses the displayed stage. A scan map shows maximum raw counts. Reacquired positions use measured coordinates, which may differ from the original regular grid.
- **Training** defaults to Review. Review uses the existing training records and checks the frozen dataset and deployed V2.2 models. Training curves come from model selection. Retrain requires confirmation, uses CPU time and stores a new candidate under `Machine_Learning\experiments\pure_300ms_v2_2_20261228`. It cannot promote a candidate to the live model set. Run large jobs while the workstation is idle.
- **Benchmark** compares PCA-SVM, CNN and Transformer with three fixed baselines. Select a model to inspect its confusion matrix. Accuracy is calculated before joint quality checks. The shared review count applies only to V2.2.
- **Prediction** uses the deployed models. Browse completed scans and choose up to three calibrated High 300 ms acquisitions. Use **Clear all** to replace the default replay selections. Select Unknown if a sample has no label. For an independent test, use newly prepared and measured samples excluded from training and model selection.
- **Python** exports a Python recipe or notebook that calls the same worker with the selected job settings. Run it from the `Portable Raman` folder or set `RAMAN_ROOT` first. Downloaded scripts run independently of web history.
- **Run history** saves local review, prediction and candidate results in `runs`. Select a run ID to view or export it. The iHub comparison is available when the local reference file is present.

## Reproducibility

The frozen dataset consists of 15 grids, with 2,000 spectra each of R6G, methylene blue and DI water. The original retrospective split used 3,600 training, 1,200 validation and 1,200 held-out spectra. The final weights were refitted on all 6,000. Replay checks reproducibility. Use independent measurements for prospective accuracy.

For an optional check, save the completed Campaign 07 run ID and exact output strings in a local `ihub_reference.json` beside this README. Its four keys are `run_id`, `review`, `analysis` and `baseline`. Leave the file out of Git along with the job records and replay CSVs.

For the first check, pass `--jobs` followed by one review ID and five prediction IDs covering all 15 grids. Each ID is the 32-character filename stem under `runs`. Add `--record` to save the audit, including these IDs, in the local reference after verification. To repeat a recorded check without writing files or training, run this command from the lab folder in PowerShell.

```powershell
& '..\Machine_Learning\.venv\Scripts\python.exe' -I -B -X utf8 .\verify_replay.py
```

The check requires every scan and point exactly once, identical reference labels and raw/dark hashes between the two CSVs, matching votes from six classifiers and matching joint QC for all 6,000 spectra. The website can export the comparison as JSON.
