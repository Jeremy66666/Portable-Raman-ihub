# Portable Raman operator guide

See the [installation guide](../../README.md) before using this guide. The example URLs use a placeholder project ID.

Double-click `D:\Portable Raman\Start Portable Raman.cmd` on the instrument computer. The **Laser + RamanAutofocus Controller** window runs the Hamamatsu C15471 and three Thorlabs KDC101 controllers over USB. Use its toolbar for local scans or select **Open iHub** to open the private [portable_Raman project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001). Select **Project Files** to find the Raman campaigns. No Qt, Qt Creator or Visual Studio installation is needed.

The Windows controller owns the USB devices. The [portable_Raman project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001) uses **Portable Raman Broker** (ID 2). **iHub broker · Connected** indicates the Windows service has connected to its dedicated RabbitMQ endpoint at `127.0.0.1:5673`. The project has its own campaign orchestrator. Bind the example campaigns to your local service and use the copies in the dedicated project. Only local confirmation can arm a live scan.

The Launcher lists one instrument, **Portable_Raman**. In a Campaign task group select **+ → PORTABLE RAMAN → Portable_Raman** for `get_status`, `start_scan` and `stop_scan`. The retired `simulate` entry rejects old calls and cannot start a physical run. File inputs and renderers remain available. Refresh any tabs that were open during migration. The project-specific menu is a display filter. The site login, database, Docker network and iHub server are still shared.

A live scan moves the stages and switches on an invisible 785 nm laser. The [Hamamatsu C15471 data sheet](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf) identifies the module as Class 3B and explains the need for external safety measures. A trained operator must verify the enclosure, interlocks, laser protection, clearance and emergency stop under the lab procedure before a live run. Stay at the instrument. Software readback alone cannot establish that the beam is off.

## Start and check the station

1. Close the old Qt controller, SampleApl, Kinesis and any other application holding the instruments.
2. Double-click **Start Portable Raman.cmd**. The launcher checks Docker Desktop, the three dedicated Raman containers, the shared iHub prerequisites and the project route. It resumes stopped dependencies and checks Globus Connect Personal in the background. It opens the controller, waits for the broker connection, then opens the private project in your default browser. Leave the controller open. A repeat launch reuses the same controller. Startup checks USB without homing, moving, enabling the laser or uploading. **Check USB** refreshes the readings. A successful USB check establishes communication only.
3. Use **01 Raman Status** to check the live station. The desktop has no simulation controls. The legacy **02 Raman Simulation** campaign is disabled at the service. `verify_ihub.py` requests status only.
4. Select **Globus Login** and complete browser authorization. The station checks access to the source directory and the ARC destination or its parent. Only a transfer can confirm write access. Login lasts for this process and may expire.

### Stop the station

Save any open campaign. The orchestrator loses in-memory work when it exits. Finish active tasks and verify physical shutdown at the instrument. Double-click [Stop Portable Raman.cmd](../Stop%20Portable%20Raman.cmd) in `D:\Portable Raman`. An active task, pending scan approval, open dialog or unresolved laser session blocks shutdown. Resolve the issue in the controller before trying again.

The script asks the idle desktop to exit, waits for its acknowledgement and checks ownership of the three dedicated containers. It stops the project UI, campaign orchestrator and broker in that order. It leaves the broker data volume, shared iHub services, EBL, Docker Desktop, existing browser tabs and Globus in place. If the station is already closed, the script checks the remaining services. Software shutdown does not disconnect power or confirm optical output.

From Command Prompt in `D:\Portable Raman`, run `"Stop Portable Raman.cmd" check` to inspect software status without stopping anything. Run `"Start Portable Raman.cmd" maintenance` to start the services and desktop without automatically opening USB devices, starting Globus or launching a browser.

### Startup options

- **Portable Raman** runs independently of the PCL launcher. It does not invoke the EBL or JEOL startup scripts, recreate running containers or reset Docker Desktop. Docker may restart other containers according to their own restart policies.
- If Docker is unavailable, open `D:\Portable Raman\iHub_Raman\02_Start_Raman_iHub.cmd` for the controller alone. Keep its console open. The controller retries the broker connection. Run `D:\Portable Raman\Portable_Raman_Docker\Start_Services.cmd` to check just the three Portable Raman containers.
- Run `"D:\Portable Raman\Start Portable Raman.cmd" test` from Command Prompt to launch without a browser or a pause on error. This mode still opens the controller and checks USB when the controller is closed. For maintenance, `station.py --wait-for-usb` starts the UI and broker service without opening devices.
- The **Stop** button beside the axis status requests cancellation. A thin outline marks the active limit and the log uses an **[ERROR]** prefix. Only the Raman spectrum trace is blue. The autofocus curve and dark reference are shown in grayscale. Windows controls the appearance of system dialogs.

### Manual laser control

**Power** applies to **Laser ON** at the current position. Selecting a preset sends no USB command. The selector starts at Low, locks while the session runs and returns to Low after cancellation or completion. **Auto Focus**, grid, line and iHub scans always use Low.

| Preset | SDK code | Typical output | Specified range at 25 °C |
| --- | ---: | ---: | ---: |
| Low | 1 | 5 mW | 4.25–5.75 mW |
| Middle | 2 | 25 mW | 21.25–28.75 mW |
| High | 3 | 50 mW | 42.5–57.5 mW |

These are [C15471 specifications, page 2](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf#page=2). Actual power at the sample requires independent measurement. The SDK numbers follow the Hamamatsu DLL specification, pages 62–65. The original Qt application called the middle setting Medium.

Only a trained local operator may authorize emission. Resolve any inconsistent indicator or other fault before use. Verify the sample, enclosure, reflection containment, interlocks, protection and independent hardware shutdown for the chosen power. Keep the optical path enclosed throughout. A driver hang, lost USB connection or terminated process can prevent software shutdown. Use the lab's hardware emergency procedure immediately if shutdown is uncertain.

1. Use **Check USB**. Select the reviewed **Power** and choose **Laser ON**. Cancel is the default. The local confirmation expires after 60 seconds. This deadline applies only to approval.
2. During **LASER STARTING** the station verifies stationary axes, the initial disabled setting and the power preset. The module receives the Qt sequence of enable, repeat the same preset and read back the settings. **LASER ENABLED** means the SDK reports enabled. Stay at the controls. Manual mode continues until you request shutdown or a protection trips. It has no elapsed-time cutoff.
3. Select **Laser OFF** to end the session, including during startup. **Stop** and **Esc** also request shutdown. **LASER STOPPING** means a request is pending. Check the result and verify physical shutdown at the instrument. After two disabled readbacks the driver restores and verifies Low if needed. No automatic restart is allowed.

Minimizing or attempting to close the station requests shutdown. The window remains available for the final readback. Loss of the UI or controller heartbeat, invalid stage feedback and unexpected SDK readbacks trigger the shutdown path. During manual operation the station blocks other device actions, including motion, autofocus and spectrum capture. No iHub command can start manual operation. No spectrum is acquired or uploaded.

After a clean manual shutdown the last verified axis readings remain current for five minutes. A new session still requires a separate operator confirmation and fresh checks of the instrument and stage positions. No automatic enable command is sent.

Laser Control shows a short result. The SDK events in milliseconds are in `sessions\laser_checks\<session_id>\readback.json` or `incomplete.json` on failure. The enable bit and power setting cannot establish optical output. If indications disagree, stop and resolve the discrepancy on site before further use.

### Recover a manual laser fault

An unexpected ON readback after an OFF command blocks further use even if subsequent shutdown commands report OFF. Restarting the application retains the lock. If shutdown is uncertain, use the hardware emergency procedure immediately. Keep the optical path enclosed.

After a trained operator has verified safe physical shutdown, **Verify OFF** replaces **Check USB** in the top row. The local operator confirms the read-only check. The station opens a new connection, checks the instrument identity and initial state, reads the disabled state twice and checks the stationary controllers. It sends no command to enable the laser, change power, move a stage or capture data. A failed check retains the lock. Successful verification archives the previous session marker and the readback evidence under `sessions\laser_checks\recovery\`. The earlier fault report remains intact. Power defaults to Low. Do not resume emission until the underlying discrepancy is resolved.

### Select a focus signal

**Auto Focus → Focus signal** defaults to **Broadband** for general samples. It scores local spectral contrast across 250–2400 cm⁻¹. Select **Silicon (520.7 cm⁻¹)** when the silicon line is the intended reference. The strongest broadband signal can come from the substrate or another layer. Neither mode identifies the material. The legacy shift axis requires independent calibration.

For line and grid scans, **Scan Setup → Focus signal** has a separate selection that starts in **Silicon (520.7 cm⁻¹)**. Both local and iHub runs use the signal shown in the station's confirmation dialog.

**Open Spectrum...** displays a saved frame. **Draw Once** refreshes the plot without taking an exposure. **Home** and **Manual Move** always address physical instruments.

## Home and position the stages

Nonblocking software indicators and unset travel bounds appear in Scan Setup and the relevant motion reviews. Hardware contacts, blocking faults and communication errors remain visible in the main window.

**Limit: X** means the last readback reported an active hardware limit switch on X. A controller can report both a home reference and an active switch. The station blocks homing, manual moves, live scans, arming and **Laser ON** while any switch is active. Keep the stages stationary and have the setup checked on site under the lab's procedure. Use **Check USB** to refresh the status after inspection. A cleared indicator alone does not establish safe travel.

**Check limits** indicates a blocking or ambiguous software limit. The [Thorlabs protocol](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=126) lists 0x4 and 0x8 as software indicators. The bundled DCServo header marks them inapplicable. The station reads the [stop policy](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=76) each time it opens the controllers. A single indicator is advisory only on a recognized linear KDC101 with valid switch and homing settings, both hardware switches set to make on contact and software mode 1 (Ignore). Both indicators together, unknown settings or an active stop mode still block positioning on that axis and live scans. Independent host travel bounds remain mandatory. Hardware contacts 0x1 and 0x2 always block starting motion or light capture.

The original Qt launcher used the worker in `Source/RamanAutofocus/RamanAutofocus/RamanAutofocusTest.cpp`. This station uses the same Kinesis DLLs and completion messages for Home (2, 0) and absolute positioning (2, 1). After Home it waits 500 ms before checking that the encoder is stable. It never retries Home automatically. The old 2D routine moved Z to 20 mm and returned to a fixed 4 mm working height after sampling. Those commands do not establish a focus position or clearance for an installed sample.

**Verify the actuator labels, mounting and travel.** The KCH301 provides a shared USB and power connection for three KDC101 controllers. This configuration expects Z825B actuators. The station uses the [Z8xx nominal conversion](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=36) of 34,554.96 counts per mm of actuator travel. The old Qt software used 34,700. Do not reuse a saved Qt coordinate without checking it. This conversion describes the actuator, and the installed geometry determines the resulting sample displacement. Inspect the mount and clearances on site. The original controller settings did not provide a reliable SDK scale or travel envelope.

| Axis | KDC101 configuration key | Z825B cable label key |
| --- | --- | --- |
| X | axes.X | actuators.X |
| Y | axes.Y | actuators.Y |
| Z | axes.Z | actuators.Z |

Configure these keys in `devices.local.json`. The USB connection verifies controller serials. Actuator labels are optional metadata entered by the operator. Recheck the physical pairing after any cable or hardware change. The application never loads a controller profile, resets a switch, or writes limit parameters. An active switch at zero needs on-site review before further use.

1. Close Kinesis and run **Check USB**. Identify each stage by serial number. Check its configured home direction, speed, full travel, sample, objective and cable clearance. Verify the laser is off and the hardware stop is accessible. Decide the safe order on site. Startup and arming do not move the stages. Every approved live autofocus run starts with one Z Home, even if Z already reports homed.
2. On the top toolbar, select **Home X**, **Home Y** or **Home Z**. Review the serial number and confirm one axis. **Home physically seeks the reference and may cross the Min and Max values.** Wait for the selected axis to finish and verify the stage is stationary. The readout can be a few encoder counts away from zero. If feedback fails, check the hardware and run **Check USB** again. Never assume that an interrupted axis reached home.
3. Select **Manual Move** to show or hide positions and manual controls. Enter the verified **Min (mm)** and **Max (mm)** for each axis you want to position. These fields are shared with **Scan Setup...** and last for this window only. Both the current position and target must be inside the range. Do not widen the range just to pass a check. See the [Thorlabs controller scaling tables](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=36) for the dependence on the stage model.
4. After homing, use **−X** or **+X** for a single step of **Step (mm)**, initially 0.01 mm. For an absolute position, enter **Target (mm)** and select **Move X**. Y and Z work the same way. Review the requested position and encoder counts before confirming. Verify Z clearance before any lateral move. The controller never retracts another axis for a manual move.
5. **Stop** requests cancellation during homing or motion. Check actual motion at the instrument. If there is any danger, use the hardware stop immediately. The station locks other actions during a command and never retries a failed move automatically. A failed or expired readback requires **Check USB**. The panel reports the last readings when idle and updates during a manual action. It does not poll an idle instrument continuously.

Manual motion is local only. Each action verifies the Raman module's laser-off reading, makes no exposure and uploads no data. Keep the Kinesis application closed so the station can use its bundled Kinesis libraries.

## Auto Focus with fixed X and Y

**Home and scan limits.** The Z controller seeks its reference switch before returning to zero. Its configured offset is 10,366 encoder counts (about 0.300 mm at the nominal scale). A brief negative readout during the controller's Home cycle is possible. The offset does not specify a safe clearance or a scan limit. Verify the entire mechanical path before approving. No negative scan target is allowed.

During a verified Z Home on the reference controller, the Homing flag can clear while the reference input is still active. The station waits for the controller to release that input on its own. It stops on unexpected or repeated contact, travel more than 35 counts deeper after contact, or a contact held for 2 seconds. This timeout is a local precaution. No extra move or Home retry is sent.

During autofocus Home, the station logs [Kinesis LimitUpdated (2, 3)](https://msl-equipment.readthedocs.io/en/latest/_api/msl.equipment.resources.thorlabs.kinesis.messages.html) and continues waiting for Homed (2, 0). Stopped (2, 2) or an unexpected move still aborts the run. After Homed it waits 500 ms, checks the stationary axes, reads back the Z limit and Home settings, then waits another 200 ms and checks the axes again. Scanning requires unchanged settings, the Z home reference, clear switches, fresh feedback and unchanged X and Y.

For a fixed-XY search, both stationary Z readings must be within ±5 encoder counts of zero (about ±0.145 µm nominal) and differ by at most 5 counts. This station uses the Qt worker's stability window as a local zero tolerance. It retains the signed readings. A small negative residual permits Home review and laser-off preparation only. The exception ends as soon as Z moves or leaves the window. It never permits a negative target or a light frame at negative Z.

If the SDK first reports a finite travel range with LimitUpdated, that range must include the entire reviewed interval. On this station the Z controller also reported a lower limit of −10,366 counts after Home with the upper limit still unset. The fixed-XY search recognizes this transition only from initially unset limits after the verified reference contact, release, LimitUpdated and Homed events. It checks the original Home settings and locks the reported bounds for the rest of the run. The operator must independently verify the upper stop and collision margin. The software enforces the reviewed Z interval and never treats 2,147,483,647 as usable travel. Other incomplete bounds and later changes stop the run.

On failure, inspect `home_z.feedback` in `incomplete.json` for the completion event, signed readings, controller bounds, contact flags and feedback age. A later idle reading at zero does not resume a failed scan.

Select **Auto Focus** on the main toolbar. Choose **Broadband** or **Silicon (520.7 cm⁻¹)** under **Focus signal**. This search needs no focus estimate. X and Y remain locked to the measured encoder positions.

1. **Home Z first** applies to every live autofocus run, whether started here or through iHub. Review the full homing path separately. The physical switch can lie beyond the scan limits. A line or grid homes once at the start of the job. **Capture Dark** and manual moves never initiate a Z Home.
2. Run **Check USB**. X and Y must be homed. All axes must be stationary, enabled and clear of active limits. Review the Z settings, initial position, path to the switch, and safe return to zero on site. The search accepts a nonzero starting Z within the reviewed interval. An unreferenced Z reading cannot establish physical clearance. The station requires zero Z backlash compensation for this mode.
3. Enter **First sample** (0 to sample at home) and the **Safe Z stop** verified for this assembly. The stop starts blank. Keep a margin for positioning error and stopping distance. Choose a **Coarse step** of 0.02–0.10 mm. A step wider than the detectable focus region can miss the line. The program fits 4–500 intervals inside the requested range and rounds endpoints inward to encoder counts.
4. **Review live search...** shows the exposure budget before local approval. **Review for iHub...** issues the same type of one-time code as a grid scan. Confirm only at the instrument under the laser SOP. A 0.1–10 mm interval with a 0.04 mm nominal step uses one dark frame and up to 261 LOW frames (249 coarse, 11 fine and one repeat).
5. **Focus curve** shows the selected signal versus Z. The search records the first detection and compares the entire coarse sweep. It refines the strongest interior response between its neighbors, remeasures the best fine position and returns to zero on success. It rejects weak, isolated, flat or edge peaks and never extends the approved range. A failed or cancelled scan may stop away from zero. Inspect the station before any further motion.

The station checks SDK laser disable before and after Home. It records the verified Z home readings and fixed X/Y positions in `home_z.json` and embeds the home record in the run result. Any failure stops the run. A completed search saves `z_search.csv` and `completion.json` with the selected signal, confirmed focus, repeat score and final Z. Broadband records the score divided by estimated noise and leaves the silicon peak and SNR fields blank. A broadband detection requires a score of at least six times the noise. Only completed physical scans enter the Globus workflow.

## Plan a centered grid or line scan

1. Use the controls above to position the assembly at the first XY point near the estimated Z focus.
2. Select **Check USB** again. All axes must be homed, enabled, stationary and clear of limits. The approved Z center is retained through the initial Z Home. The Z interval must include zero and the entire approach to the first focus position. If that path is unsafe, do not approve the scan.
3. Open **Scan Setup...** and enter the settings below. For the first supervised trial, use a **1 × 1** grid. Even one XY point requires Z motion and 11 laser exposures. Verify the sample can tolerate repeated exposure.

| Setting | What to enter |
| --- | --- |
| X, Y and Z limits | Verified safe minimum and maximum positions in absolute mm from home. Leave room for backlash and the entire path. The software caps of 0–24 mm for X/Y and 0–20 mm for Z come from the old program. They do not establish safe travel. |
| X and Y point counts | 1–100 per axis, at most 400 XY points total. The first point is the current XY position. |
| DX and DY | Signed steps in mm. Use a magnitude of at least 0.003 mm on an axis with multiple points. The 2D scan reverses direction on alternate rows. |
| Focus signal | Silicon scores a resolved peak near 520.7 cm⁻¹. Broadband scores local contrasts across 250–2400 cm⁻¹. |
| Z radius | Half-width of the search around the initial Z estimate, 0.016–1 mm. Verify both extremes at every XY point. |
| Clearance Z | Absolute Z position farther from the sample, used after each point and during lateral travel. It must lie outside the focus window. Check the retraction direction physically. |

## Start locally or through iHub

**Local 2D scan.** Select **Grid Scan** and review the confirmation. The controller focuses at every XY point.

**Local 1D scan.** Choose **Y axis** or **X axis**, then **1D Scan**. The other lateral axis stays fixed. Each point still includes a Z search and a return to clearance.

**Optional iHub start.** Select **Arm iHub** on the instrument computer and approve either the 2D plan or a line along the selected axis. In **Open iHub → Project Files → 03 Raman Start Scan**, enter the one-time `R-` code under **Custom → run_code**. Set iterations to **1** and run within five minutes. The code applies only to the approved plan. Keep it out of saved templates. **Stop** revokes an unused code.

Run **01 Raman Status** to follow progress. A Campaign marked `COMPLETED` means iHub handled the request. The scan and upload continue on the instrument computer. **Wait for the station to report `SUCCEEDED` to confirm upload.**

### During a run

| Control | Effect |
| --- | --- |
| **Power** | Select Low, Middle or High for local manual operation. |
| **Laser ON / Laser OFF** | Start or end a supervised stationary session. Verify physical shutdown separately. |
| **Scans: Low** | Fixed Low preset, 100 ms integration and 200 ms cycle. Each light frame has a separate enable and disable sequence. Command and readout time can extend laser-on time beyond 100 ms. |
| **Pause / Resume** | Hold between movements or exposures, then continue. Allow the current operation to finish. |
| **Stop** or **04 Raman Stop Scan** | Request cancellation. Verify actual motion and laser status at the instrument. A submitted Globus transfer continues independently. |
| **Monitor: ON** | Refresh the plot as new frames arrive. Turning it off freezes the display while acquisition continues. |
| **Draw Once** | Redraw the latest available spectrum without taking another exposure. Use the mouse wheel to zoom and double-click to reset. |
| **Capture Dark** | When idle, follow the lab procedure to shield the optical path and confirm capture. Saves a separate laser-off spectrum under `sessions\dark_frames` without moving the stages or uploading. Each scan takes its own dark frame. |
| **Analyze Latest** | Summarize local peaks in the latest spectrum. This does not run a CNN or identify the material. |
| **Open Data** and **Open Spectrum...** | Browse local measurements or load a saved spectrum for review. |

**In an emergency, follow the lab's hardware shutdown procedure immediately.** Do not wait for software when the station is unresponsive, USB communication fails or laser shutdown is uncertain. After an interruption, recheck the hardware and actual positions before planning another scan.

**Laser command diagnostics**

The station verifies the selected preset before enabling the laser and checks it again after enabling. Once a frame is received or the attempt fails, it requests OFF immediately. It checks the enable bit after stopping acquisition and after releasing the buffer. Each failed check invalidates the shot, even if cleanup later reports OFF. The first error is retained separately from shutdown errors. See `incomplete.json` for the operation, last verified position and `laser_steps` in milliseconds for the last SDK request. The enable bit reports the module setting. A spectrum or a power measurement is needed to assess the optical signal. A saved dark frame alone cannot establish emission. After a fault, follow the lab shutdown procedure. Resolve the fault on site and complete **Verify OFF** if shown, or **Check USB**, before considering further motion.

## How autofocus and saving work

At each XY location the controller checks the position, samples five Z heights around the original focus estimate and samples five more around the best coarse height. Both passes must have an interior maximum with sufficient contrast above both ends. An unresolved or flat maximum, edge optimum, position drift, saturation or weak repeat stops the run. No automatic range extension or power increase is allowed.

Silicon mode subtracts the scan dark frame, estimates a local baseline from the sidebands and requires a resolved peak near 520.7 cm⁻¹. Eligible frames are ranked by the median contrast of the peak pixel and its neighbors. A missing silicon line never causes a fallback to the strongest unrelated peak. Broadband mode uses a median filter and scores local peak contrast over 250–2400 cm⁻¹. The station returns to the selected Z for an independent measurement and retracts to the approved clearance after success. The focus coordinate is saved in the point file. A stopped run can leave the stage at its last position.

The station saves each valid frame before the next move. The Raman shift axis comes from the previous Qt application's `main.cpp`. Verify it with a reference sample before relying on quantitative peak positions.

| File in a live session | Contents |
| --- | --- |
| `dark.json` | Scan dark frame, detector metadata and the 2,048-point shift axis |
| `focus_*.json` | Coarse and fine spectra, scores, noise estimates and measured coordinates |
| `point_*.json` | Independent measurements at the chosen focus |
| `spectra.csv` | Positions, shifts, raw counts and dark-subtracted counts for each final point |
| `completion.json` | Completed scan and plan after the hardware has been released |
| `incomplete.json` | Reason for a stopped or failed scan when the station could write the record |
| `globus_receipt.json` | Local submission and task identifiers for transfer recovery |

## Globus transfer and recovery

The station automatically packages each completed live scan as a single ZIP and submits it to **VT ARC Projects** at `/pcl_photonics/raman_workflows/<session_id>.zip`. It includes the scan dark frame, focus spectra, final points, CSV and completion record with instrument identifiers and positions. Credentials, transfer receipts, simulations, standalone dark frames and incomplete runs stay local.

If the station reports `UPLOAD_PENDING`, `ACTIVE` or `FAILED`, keep the session, staged ZIP and receipt intact. Check Globus Connect Personal, browser authorization, available space and permissions. Choose **Retry Upload** and select the original live session folder. The station checks the existing task or reuses its submission identifier if the previous response was lost. It avoids overwriting an existing destination file. Use the task ID in [Globus Activity](https://app.globus.org/activity) to investigate. You can recover an upload without repeating the scan.

## Workstation layout and maintenance

Windows manages the installed USB drivers on **C:**. The controller uses its own 64-bit CPython 3.14.9 runtime, virtual environment and package lock on **D:**. The station does not import the EBL Python environment or read its transfer and broker configuration. Docker Desktop manages its own images and the `portable-raman-broker-data` volume.

| Location | Purpose |
| --- | --- |
| `D:\Portable Raman\Portable_Raman_Environment\` | Dedicated interpreter in Runtime, virtual environment in Scripts and pinned requirements.lock.txt |
| `D:\Portable Raman\Portable_Raman_Config\` | Private devices.local.json, ihub.local.json and globus.local.json |
| `D:\Portable Raman\Portable_Raman_Docker\` | RabbitMQ and orchestrator Compose project, restricted .env and startup script |
| `D:\Portable Raman\Portable_Raman_UI\` | Project-specific web image, build checks, Compose file and Nginx route |
| `D:\Portable Raman\iHub_Raman\` | Controller, launch scripts and supporting libraries |
| `D:\Portable Raman\iHub_Raman\vendor\` | Locally installed instrument libraries and driver packages |
| `D:\Portable Raman\sessions\raman_<date>_<time>_<id>\` | One live scan |
| `D:\Portable Raman\sessions\simulation\` | Historical software-only runs |
| `D:\Portable Raman\sessions\dark_frames\` | Standalone dark captures |
| `D:\PCL\PCL_Data\` | Staged ZIP files at the root of the Globus source folder |
| `D:\Portable Raman\iHub_Raman\portable_Raman_campaigns\` | Four workflow templates bound to Portable Raman Broker |

### USB diagnostics

| Instrument | Device ID in devices.local.json | Windows device and USB ID |
| --- | --- | --- |
| Hamamatsu C15471, firmware 1.03 | spectrometer | Hamamatsu Widerange-RAMAN1 / WinUSB, `0661:294C` |
| KDC101 X | axes.X | APT USB Device, `0403:FAF0` |
| KDC101 Y | axes.Y | APT USB Device, `0403:FAF0` |
| KDC101 Z | axes.Z | APT USB Device, `0403:FAF0` |

Run **01_Check_USB.cmd** while the controller is closed to save a standalone report in `usb_check.json`. Check power, data cables, the USB hub and competing software first. If Device Manager reports a failed driver installation, run **03_Repair_USB.cmd** and verify the administrator prompt. The repair script checks matching USB IDs, package hashes and catalog signatures. Review `driver-results.txt` if repair fails. The controllers use FTDI D2XX through the signed APT USB driver. No COM port selection is needed. The loose Kinesis INF in the old archive targets different IDs.

Windows PowerShell 5.1 hosts the managed Hamamatsu DLL. The x64 Kinesis libraries control motion. The local INTERSECT service `vtech.pcl.raman.station.portable-raman` exchanges commands and status with iHub. Full spectra stay in the session files. Keep the original vendor archive for authorized lab use.

The supplied campaigns use example registration IDs. After a service registration change, export a campaign containing one `Portable_Raman` node with `get_status`, drag the `.icmp` file onto **04_Bind_Campaigns.cmd**, then import the status, start and stop files into the same project's **Project Files**. The remaining template is retired.

## Reference workstation observations

A supervised Z search completed Home and saved 108 coarse frames before cancellation. Offline analysis of those frames found no detection above threshold in either focus mode. The search did not confirm focus. Manual sessions at Low and High recorded an initial ON readback after an OFF request, followed by disabled readbacks after a second OFF request. A subsequent Low session recorded two disabled readbacks without a fault. The earlier discrepancy remains unexplained. These records do not verify optical power, successful live autofocus or an end-to-end transfer.
