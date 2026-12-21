# Portable Raman operator guide

See the [installation guide](../../README.md) before using this guide. The example URLs use a placeholder project ID.

On the configured station, double-click `D:\PCL\Start Portable Raman.cmd` on the instrument computer. The **Laser + RamanAutofocus Controller** window runs the Hamamatsu C15471 and three Thorlabs KDC101 controllers over USB. Use its toolbar for local scans or select **Open iHub** to open the private [portable_Raman project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001). Select **Project Files** to find the four Raman campaigns. No Qt, Qt Creator or Visual Studio installation is needed.

The Windows controller owns the USB devices. The [portable_Raman project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001) uses **Portable Raman Broker** (ID 2). **iHub broker · Connected** indicates the Windows service has connected to its dedicated RabbitMQ endpoint at `127.0.0.1:5673`. The project has its own campaign orchestrator. The four workflows are bound to this broker. Use the copies in this private project for all future runs. Older copies in the PCL project still refer to broker 1. They have not been migrated. Only local confirmation can arm a live scan.

The Launcher lists one instrument, **Portable_Raman**. In a Campaign task group select **+ → PORTABLE RAMAN → Portable_Raman** for `get_status`, `simulate`, `start_scan` and `stop_scan`. File inputs and renderers remain available. Refresh any tabs that were open during migration. The project-specific menu is a display filter. The site login, database, Docker network and iHub server are still shared.

**Try Simulate 2x2 first.** A live scan moves the stages and switches on an invisible 785 nm laser. The [Hamamatsu C15471 data sheet](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf) identifies the module as Class 3B and explains the need for external safety measures. A trained operator must verify the enclosure, interlocks, laser protection, clearance and emergency stop under the lab procedure before a live run. Stay at the instrument. Software readback alone cannot establish that the beam is off.

## Start and check the station

1. Close the old Qt controller, SampleApl, Kinesis and any other application holding the instruments.
2. Double-click **Start Portable Raman.cmd**. The launcher checks Docker Desktop, the three dedicated Raman containers, the shared iHub prerequisites and the project route. It resumes stopped dependencies and checks Globus Connect Personal in the background. It opens the controller, waits for the broker connection, then opens the private project in your default browser. Leave the controller open. A repeat launch reuses the same controller. Startup checks USB without homing, moving, enabling the laser or uploading. **Check USB** refreshes the readings. A successful USB check establishes communication only.
3. Select **Simulate 2x2**, or select **Open iHub** and run **02 Raman Simulation** under **Project Files** with **Campaign iterations** set to **1**. Check **01 Raman Status** for `SIMULATED` and 4/4 points. The simulation uses synthetic spectra, makes no hardware calls and sends no files.
4. Select **Globus Login** and complete browser authorization. The station checks access to the source directory and the ARC destination or its parent. Only a transfer can confirm write access. Login lasts for this process and may expire.

### Startup options

- **Portable Raman** runs independently of the PCL launcher. It does not invoke the EBL or JEOL startup scripts, recreate running containers or reset Docker Desktop. Docker may restart other containers according to their own restart policies.
- If Docker is unavailable, open `D:\PCL\Raman_Materials\iHub_Raman\02_Start_Raman_iHub.cmd` for the controller alone. Keep its console open. The controller retries the broker connection. Run `D:\PCL\Raman_Materials\Portable_Raman_Docker\Start_Services.cmd` to check just the three Portable Raman containers.
- Run `"D:\PCL\Start Portable Raman.cmd" test` from Command Prompt to launch without a browser or a pause on error. This mode still opens the controller and checks USB when the controller is closed. Use `05_Offline_Tests.cmd` for tests without hardware.
- The black **Stop** button requests cancellation. Error labels use white text on black. The Windows application uses Times New Roman with regular weight. Only the Raman spectrum trace is blue. The autofocus curve and dark reference are shown in grayscale. Windows controls the appearance of system dialogs.

### Why the simulation has two strong peaks

The simulated spectrum contains two artificial peaks centered at **1002 and 1580 cm⁻¹** on a baseline of about 3,800 counts. The heights change with simulated focus. These peaks test the autofocus algorithm and do not identify a sample. **Open Spectrum...** displays a saved frame. **Draw Once** refreshes the plot without taking a new exposure. **Home** and **Manual Move** always address the physical instruments, even while a saved simulation is on screen.

## Home and position the stages

**Verify the stage models and scale first.** The legacy calibration is 34,700 counts/mm. KDC101 identifies a controller, so the attached stage and scale must be checked separately. The initial USB inspection found all three axes unhomed, with no valid stage profile or configured controller travel limits. A zero reading in that state gives no physical reference. Stop if you cannot verify the scale, direction or travel.

1. Close Kinesis and run **Check USB**. Identify each stage by serial number. Check its configured home direction, speed, full travel, sample, objective and cable clearance. Verify the laser is off and the hardware stop is accessible. Decide the safe order on site. No axis homes automatically.
2. On the top toolbar, select **Home X**, **Home Y** or **Home Z**. Review the serial number and confirm one axis. **Home physically seeks the reference and may cross the Min and Max values.** Wait for the selected axis to finish and verify the stage is stationary. The readout can be a few encoder counts away from zero. If feedback fails, check the hardware and run **Check USB** again. Never assume that an interrupted axis reached home.
3. Select **Manual Move** to show or hide positions and manual controls. Enter the verified **Min (mm)** and **Max (mm)** for each axis you want to position. These fields are shared with **Scan Setup...** and last for this window only. Both the current position and target must be inside the range. Do not widen the range just to pass a check. See the [Thorlabs controller scaling tables](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=36) for the dependence on the stage model.
4. After homing, use **−X** or **+X** for a single step of **Step (mm)**, initially 0.01 mm. For an absolute position, enter **Target (mm)** and select **Move X**. Y and Z work the same way. Review the requested position and encoder counts before confirming. Verify Z clearance before any lateral move. The controller never retracts another axis for a manual move.
5. **Stop** requests cancellation during homing or motion. Check actual motion at the instrument. If there is any danger, use the hardware stop immediately. The station locks other actions during a command and never retries a failed move automatically. A failed or expired readback requires **Check USB**. The panel reports the last readings when idle and updates during a manual action. It does not poll an idle instrument continuously.

Manual motion is local only. Each action verifies the Raman module's laser-off reading, makes no exposure and uploads no data. Keep the Kinesis application closed so the station can use its bundled Kinesis libraries.

## Plan the first live scan

1. Use the controls above to position the assembly at the first XY point near the estimated Z focus.
2. Select **Check USB** again. Confirm all three axes are homed, enabled, stationary and clear of limits. Refresh readings older than five minutes. The station checks the starting coordinates again before it moves.
3. Open **Scan Setup...** and enter the settings below. For the first supervised trial, use a **1 × 1** grid. Even one XY point requires Z motion and 11 laser exposures. Verify the sample can tolerate repeated exposure.

| Setting | What to enter |
| --- | --- |
| X, Y and Z limits | Verified safe minimum and maximum positions in absolute mm from home. Leave room for backlash and the entire path. The software caps of 0–24 mm for X/Y and 0–20 mm for Z come from the old program. They do not establish safe travel. |
| X and Y point counts | 1–100 per axis, at most 400 XY points total. The first point is the current XY position. |
| DX and DY | Signed steps in mm. Use a magnitude of at least 0.003 mm on an axis with multiple points. The 2D scan reverses direction on alternate rows. |
| Z radius | Half-width of the search around the initial Z estimate, 0.016–1 mm. Verify both extremes at every XY point. |
| Clearance Z | Absolute Z position farther from the sample, used after each point and during lateral travel. For multiple points it must lie outside the focus window. Check the retraction direction physically. |

## Start locally or through iHub

**Local 2D scan.** Select **Start Z scan then 2D scan** and review the confirmation. The controller focuses at every XY point.

**Local 1D scan.** Choose **Y axis** or **X axis**, then **1D Scan**. The other lateral axis stays fixed. Each point still includes a Z search and a return to clearance.

**Optional iHub start.** Select **Arm iHub** on the instrument computer and approve either the 2D plan or a line along the selected axis. In **Open iHub → Project Files → 03 Raman Start Scan**, enter the one-time `R-` code under **Custom → run_code**. Set iterations to **1** and run within five minutes. The code applies only to the approved plan. Keep it out of saved templates. **Stop** revokes an unused code.

Run **01 Raman Status** to follow progress. A Campaign marked `COMPLETED` means iHub handled the request. The scan and upload continue on the instrument computer. **Wait for the station to report `SUCCEEDED` to confirm upload.**

### During a run

| Control | Effect |
| --- | --- |
| **Power Low** | Fixed low power, 100 ms integration and 200 ms cycle. The station switches the laser on for each light frame and checks that it is off before advancing. Command and readout time can extend laser-on time beyond 100 ms. Continuous illumination is unavailable. |
| **Pause / Resume** | Hold between movements or exposures, then continue. Allow the current operation to finish. |
| **Stop** or **04 Raman Stop Scan** | Request cancellation. Verify actual motion and laser status at the instrument. A submitted Globus transfer continues independently. |
| **Monitor: ON** | Refresh the plot as new frames arrive. Turning it off freezes the display while acquisition continues. |
| **Draw Once** | Redraw the latest available spectrum without taking another exposure. Use the mouse wheel to zoom and double-click to reset. |
| **Capture Dark** | When idle, follow the lab procedure to shield the optical path and confirm capture. Saves a separate laser-off spectrum under `sessions\dark_frames` without moving the stages or uploading. Each scan takes its own dark frame. |
| **Analyze Latest** | Summarize local peaks in the latest spectrum. This does not run a CNN or identify the material. |
| **Open Data** and **Open Spectrum...** | Browse local measurements or load a saved spectrum for review. |

**In an emergency, follow the lab's hardware shutdown procedure immediately.** Do not wait for software when the station is unresponsive, USB communication fails or laser shutdown is uncertain. After an interruption, recheck the hardware and actual positions before planning another scan.

## How autofocus and saving work

At each XY location the controller checks the position, samples five Z heights around the original focus estimate and samples five more around the best coarse height. It subtracts the scan's dark frame and uses a three-point median filter to reduce isolated spikes. The score measures local peak contrast against noise over 250–2400 cm⁻¹. The controller returns to the selected Z and takes an independent measurement. Weak or saturated signals, a flat coarse response, an edge optimum or a failed repeat can stop the scan. The station does not automatically expand the search or raise power.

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
| `D:\PCL\Raman_Materials\Portable_Raman_Environment\` | Dedicated interpreter in Runtime, virtual environment in Scripts and pinned requirements.lock.txt |
| `D:\PCL\Raman_Materials\Portable_Raman_Config\` | Independent ihub.local.json and globus.local.json |
| `D:\PCL\Raman_Materials\Portable_Raman_Docker\` | RabbitMQ and orchestrator Compose project, restricted .env and startup script |
| `D:\PCL\Raman_Materials\Portable_Raman_UI\` | Project-specific web image, build checks, Compose file and Nginx route |
| `D:\PCL\Raman_Materials\iHub_Raman\` | Controller, launch scripts and supporting libraries |
| `D:\PCL\Raman_Materials\Portable_Raman_Local_Win64.zip` | Original archive |
| `D:\PCL\Raman_Materials\sessions\raman_<date>_<time>_<id>\` | One live scan |
| `D:\PCL\Raman_Materials\sessions\simulation\` | Software-only runs |
| `D:\PCL\Raman_Materials\sessions\dark_frames\` | Standalone dark captures |
| `D:\PCL\PCL_Data\` | Staged ZIP files at the root of the Globus source folder |
| `D:\PCL\Raman_Materials\iHub_Raman\portable_Raman_campaigns\` | Four workflow templates bound to Portable Raman Broker |

### USB diagnostics

| Instrument | Device ID in devices.local.json | Windows device and USB ID |
| --- | --- | --- |
| Hamamatsu C15471, firmware 1.03 | spectrometer | Hamamatsu Widerange-RAMAN1 / WinUSB, `0661:294C` |
| KDC101 X | axes.X | APT USB Device, `0403:FAF0` |
| KDC101 Y | axes.Y | APT USB Device, `0403:FAF0` |
| KDC101 Z | axes.Z | APT USB Device, `0403:FAF0` |

Run **01_Check_USB.cmd** while the controller is closed to save a standalone report in `usb_check.json`. Check power, data cables, the USB hub and competing software first. If Device Manager reports a failed driver installation, run **03_Repair_USB.cmd** and verify the administrator prompt. The repair script checks matching USB IDs, package hashes and catalog signatures. Review `driver-results.txt` if repair fails. The controllers use FTDI D2XX through the signed APT USB driver. No COM port selection is needed. The loose Kinesis INF in the old archive targets different IDs.

Windows PowerShell 5.1 hosts the managed Hamamatsu DLL. The x64 Kinesis libraries control motion. The local INTERSECT service `vtech.pcl.raman.station.portable-raman` exchanges commands and status with iHub. Full spectra stay in the session files. Keep the original vendor archive for authorized lab use.

Use **05_Offline_Tests.cmd** to run software tests. The supplied campaign templates use the example installation's broker and service IDs. After a service registration change, export a campaign containing one `Portable_Raman` node with `get_status`, drag the `.icmp` file onto **04_Bind_Campaigns.cmd**, then import the four generated files into the same project's **Project Files**.
