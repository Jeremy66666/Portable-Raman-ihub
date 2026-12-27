# 08 Raman Preprocessing and QC

Open **08 Raman Preprocessing and QC** in iHub. In the JSON input, replace only the value of `session_id` with the name of a completed local session. Run the campaign. It reads one final measurement per position, including the final repeat for Auto Focus. Intermediate focus search frames are excluded. The campaign does not start an acquisition, upload data, classify a sample or change the inputs to 07.

The two iHub previews show raw counts and the normalized V2 spectrum at point 1. If processing fails at this point the second preview is empty. The text panel gives the results for the entire session and a local report path. Open **report.html** on the instrument PC, choose a point and compare the four panels. Use the 460–580 cm⁻¹ view to inspect silicon.

Each run creates a new folder under `Machine_Learning/preprocessing`. Keep these files together.

| File | Contents |
| --- | --- |
| detector.csv | All 2048 pixels per point, the saved Raman axis, raw and dark counts, signed difference, estimated baseline and corrected signal. Cropped or unusable values are blank. |
| aligned.csv | Corrected counts interpolated to 330–3200 cm⁻¹ in steps of 2 cm⁻¹, per-spectrum min–max values for the current neural models, training-set z scores for the PCA input and model QC. |
| qc.csv | All points, coordinates, exposure, dark source, strongest corrected detector bin, model similarity, reconstruction residual, limits and rejection reason. |
| report.html | Offline plots with linked cursors, point navigation and links to the three CSV files. |

## Interpretation

The worker reads the same local point JSON and matched dark reference as 07. It checks exposure and uses the axis stored with the measurement. It subtracts dark once, drops 90 leading pixels, uses the V2 rolling minimum and moving average (15 pixels each) and interpolates onto the V2 grid. No extra smoothing, cosmic ray removal, peak shifting or fitting is applied. Preserve raw counts for intensity comparisons. Per-spectrum normalization loses the absolute intensity scale.

Processing failures such as saturation or low signal remain in the detector and QC exports. Spectra outside the training domain can be processed and plotted even when model QC rejects them. A strong silicon spectrum can therefore have a rejected status. The peak bin is a detector sample, not a fitted peak position. To run the models, use the **same original session ID** in 07. Do not feed its preprocessing stage a corrected CSV.

A dark frame records detector background with the laser off. A laser-on blank on the same substrate addresses a different background. A substrate-specific internal standard needs independent validation. Examples from the Zhou group include [Nam, section 8.3.8](https://vtechworks.lib.vt.edu/server/api/core/bitstreams/67d7b115-4ec7-4670-b231-b94904ba31b3/content#page=189) and [electronic Raman scattering for SERS calibration](https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=931130#page=6).
