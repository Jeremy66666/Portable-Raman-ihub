# Raman ML Analysis in iHub

[Raman_ML_Analysis.ipynb](Raman_ML_Analysis.ipynb) runs the [legacy baseline comparison](../iHub_Raman/make_baseline_campaign.py) on a synchronized scan. It uses PCA-SVM V2.1 and the three literature baselines. For the current High 300 ms pure-sample classifiers, use [Campaign 06](../iHub_Raman/portable_Raman_campaigns/06%20Raman%20Pure%20Model%20Comparison.icmp). The notebook does not operate the instrument or submit Globus transfers.

## Set up the kernel once

This example targets the local iHub single-user server and its persistent Jupyter work volume. It assumes the PCL kernelspec registry with the Meep kernel already exists. The Windows workstation needs the [ML environment and four model files](../Machine_Learning/README.md). Measurements and weights are local to the installation.

1. Run [setup_kernel.py](setup_kernel.py) as the notebook user inside the Linux server. It creates the private CPU environment and registers **Python (Raman ML)**.
2. Place [analysis.py](analysis.py) and [launch.py](launch.py) in the notebook user's `~/work/.raman-ml/`. Import the unexecuted notebook into the iHub project.
3. Verify that [sync_session.py](sync_session.py) targets your intended local single-user container. The example checks for one specific user server and image. From the Windows `Raman_Notebook` directory, install the inference modules and model snapshot with the first completed scan.

```powershell
& '..\Machine_Learning\.venv\Scripts\python.exe' -I -B -X utf8 .\sync_session.py latest --install-files
```

## Analyze a scan

1. Start the local iHub Jupyter server. Run [Sync_Latest.cmd](Sync_Latest.cmd) on Windows to copy the latest completed measurement. Check the printed session ID. The sync step validates the point counts, matched dark frame and calibration axis before copying. A conflicting file stops the copy and leaves the existing snapshot intact.
2. Set `SESSION_ID` to `"latest"` or the exact synchronized folder name. Select **Python (Raman ML)** and run the code cell. If the iHub editor starts its default Python 3 environment, the cell launches a temporary Raman ML kernel.
3. Read the plots and pointwise results. Reports are stored under `~/work/.raman-ml/results/`. For a comparison with the Windows output, use the following command with the actual session ID and the matching CSV filename from `Machine_Learning/comparisons/`.

```powershell
& '..\Machine_Learning\.venv\Scripts\python.exe' -I -B -X utf8 .\sync_session.py '<session_id>' --reference '<comparison_filename.csv>'
```

The notebook reads the optional reference after inference. A match checks agreement between implementations. Measuring identification accuracy requires independent sample labels.
