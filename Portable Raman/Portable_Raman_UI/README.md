# Portable Raman iHub display

This overlay applies to the local PCL build of iHub 0.118.10. It changes the Launcher and the Campaign editor in the browser. The iHub server, the message broker credentials and local instrument approval remain responsible for access control.

The project `00000000-0000-4000-8000-000000000001` presents three services at the same level. Menu labels are local to this project. Existing Campaigns keep their original routing names.

| Services menu | Registered service | Capability | Endpoints |
| --- | --- | --- | --- |
| PORTABLE RAMAN | `portable-raman` | `Portable_Raman` | `open_controller`, `calibration`, `auto_focus`, `line_scan`, `grid_scan` |
| GLOBUS TRANSFER | `raman-globus-transfer` | `Globus_Transfer` | `globus_transfer` |
| MACHINE LEARNING | `raman-machine-learning` | `Machine_Learning` | `input_data`, `train_models`, `analysis_pca_svm`, `analysis_cnn`, `analysis_transformer`, `baseline_svm`, `baseline_deepcnn`, `baseline_transformer` |

The editor selects the dedicated broker when opening an empty campaign, including an empty draft originally associated with broker 1. A nonempty campaign keeps its saved association. Rebind such a file explicitly if the instrument moves. Other projects keep their existing broker choices and omit the dedicated broker. Generic document tools, campaign inputs and renderers stay available.

## Machine learning

The **+** menu shows eight workflow nodes when the station registers them. Campaigns saved with other endpoints still use their original metadata. A station without workflow nodes keeps its full menu.

- In **input_data**, leave the three rows blank to review the 15 training grids. For analysis, choose one to three complete High 300 ms scans from **sessions** or **Data_Base**. Use **Type** for an exact folder name or **Browse** to select a local scan folder in Edge or Chrome on localhost. The browser may request permission to read the folder. It checks the folder name and the SHA-256 digest of `completion.json` against the station catalog locally, then supplies only the folder name. The same controls work in existing **pure_compare** nodes.
- Select **R6G**, **MB** or **DI Water** as the ground truth to measure accuracy. Choose **Unknown** to skip accuracy scoring.
- In **train_models**, **Review** previews the saved results and settings. **Retrain** saves a separate V2.2 candidate. **Advanced settings** groups the data, PCA-SVM, CNN, Transformer and rejection parameters. **Reset all** restores the defaults. The baseline models retain their original settings.

## Building a scan after Auto Focus

The menu reads the station's registered endpoints dynamically. Refresh the project after updating the Raman station and orchestrator. The existing project overlay supports the new operations without a new UI image or routing change.

For one silicon plane, connect **auto_focus → calibration → line_scan → globus_transfer → Text** in one task group. For a separate silicon reference, use **calibration → auto_focus → line_scan → globus_transfer → Text** as in template 04. Replace **line_scan** with **grid_scan** for a grid. Use direct dependency wires and leave `calibration_id`, `session_id` and `focus_id` empty. Map the last operation's `message` output to Text. The orchestrator links each step to the exact result of its predecessor.

- After Auto Focus, **calibration** uses its repeat spectrum. Keep the same silicon sample in place. With a separate reference, calibrate first and verify the intended sample and travel path before approving Auto Focus. Omit this node to use the controller's current calibration.
- Choose **line_scan** for 10 points along one axis or **grid_scan** for 10 × 10 points. Enter the spacing in millimeters at the station and review the full travel. Ten positions span nine steps along each scanned axis. Local approval covers continuous illumination during XY moves between points.
- Connect **Globus Transfer** directly to the scan to upload its completed folder. Omit the transfer node to keep the scan local. A direct wire from Auto Focus to Globus Transfer selects the focus session instead.

## Choosing where to save a measurement

Run **Auto Focus** alone to save locally. To send this run to VT ARC, draw a wire from the right output of **Auto Focus** to the left input of **Globus Transfer** in the same task group. Leave both `focus_id` fields and `session_id` blank. Connect **Globus Transfer** to **Text** and map `message` to the text input. Check the destination in the local settings before approving a scan.

**Auto Focus** stays active through local review, acquisition, SDK shutdown checks and local export at the confirmed focus. The [Raman orchestrator](../Portable_Raman_Docker/README.md) passes the successful run's session ID to **Globus Transfer** without changing the saved document. After delivery verification, **Text → Preview** shows the confirmed Z, **Globus SUCCEEDED**, the destination and the task ID. An unconnected transfer with blank inputs in the same group sends no files.

For an earlier measurement, use **Globus Transfer** independently. Enter its exact `session_id` or leave it blank for the local picker. An open focus window alone never authorizes a transfer.

## Configure the project in a deployment copy

The UUID ending in `0001` is a non-production example. Use the UUID of your private Portable Raman project in the following files. Leave the separate test sentinel ending in `0002` unchanged.

- `../iHub_Raman/raman/start_services.py` supplies the project URL for the launcher and controller.
- `patch-ui.cjs` embeds the project ID into the scoped filters.
- `project-location.conf` matches the project URL and its assets.
- `docker-compose.yml` checks for the same UUID in a generated asset.

The example uses broker ID 2. Rebuild with your own dedicated numeric broker ID whenever it changes. Keep the original iHub broker in place. The UI image requires the exact PCL base image and scripts described below. The public source omits the private base image and cached bundles.

## Build

From the parent directory, use the dedicated broker's numeric iHub ID. For ID 2 the command is

```powershell
docker build --pull=false --progress=plain --build-arg BROKER_ID=2 -t pcl-ihub-ui:0.118.10-portable-raman.9-source Portable_Raman_UI
```

Keep the original image `pcl-ihub-ui:0.118.10-menu.2-meep.4892223` locally. The build checks the hashes of 3 original scripts and 8 project route files. It verifies both the Portable and PCL selection rules, tests stale blank and nonempty campaigns, parses all transformed JavaScript, checks the route references, assigns fresh asset URLs and verifies the resulting files. A mismatch stops the build. Review the overlay against the new upstream UI before changing any expected hashes.

Add `--progress=plain` to the build command to read the three generated filenames. For an offline check against an extracted base image, run `node patch-ui.cjs --check <path-to-.next> 2` from this folder with the actual broker ID. Each output line maps an original filename to a versioned script. Update the three names in `project-location.conf` in that order, without the `.js` suffix. Use the first generated script including its suffix in the Compose health check. The committed example filenames correspond to the example UUID and broker ID 2.

Back up the existing Nginx template. Insert only the marked project location inside the existing iHub server block with the platform's proxy variables. Check location priority against existing routes, render the platform template and validate with `nginx -t` before a graceful reload. Check the project response for the header `X-Portable-Raman-UI: 1`.

## Verify a rollout

1. Start the dedicated UI with `docker compose up -d --wait` here. Leave the original ihub-ui and the PCL image in place. Refresh open browser tabs after deployment.
2. Open the private project. Check that **Browse capabilities** lists the three capabilities above. Confirm the broker shown in a new Campaign is **Portable Raman Broker**. Inside a task group, use **+** to check the three service labels, then verify the five **PORTABLE RAMAN** operations and eight **MACHINE LEARNING** endpoints. Check the folder picker in **input_data** and the default **Review** mode in **train_models**.
3. Open the original PCL project and verify the original EBL and ALD entries and the original broker remain available.
4. Run **00 Open Raman Controller** to verify the connection. Run **01 Auto Focus**, check for **Save locally only** and cancel locally. Run **02 Globus Transfer** with a blank session ID to check the local picker without sending files. Close the picker and run **03 Auto Focus and Transfer**. Verify that the settings show **Save locally + VT ARC folder on success** while Globus waits. Cancel locally to keep the instrument idle. Cancellation ends the focus request without uploading.

## Installed routing

The dedicated service `portable-raman-ui` has no published host port. After site setup, the Nginx template in `D:\PCL\PCL_iHub_Local\platform\apps\backend\nginx_dev\default.conf` contains one marked location matching this project ID and its three versioned JavaScript assets. The original /hub handler, project list, PCL routes and API continue to use the existing services. The scoped rule requests a full document on entry from other projects to avoid reusing a previously loaded Campaign editor. Dynamic DNS keeps the base site independent of this container's startup order.

To roll back the display change, remove only the marked Portable Raman location, render the configuration with the existing Nginx template script, check it with `nginx -t` and reload Nginx gracefully. Compare against your own pre-deployment backup and keep unrelated changes. Keep the dedicated UI available until old browser tabs have refreshed. The project files and dedicated broker can stay in place.

When upgrading the base UI, verify the source hashes, regenerate the project assets and update the three hashed filenames in the route and UI health check. Recheck both projects before releasing the new version.
