# Portable Raman with iHub

See the [installation guide](../../README.md) before using this guide. The example URLs use a placeholder project ID.

Double-click `D:\Portable Raman\Start Portable Raman.cmd` on the instrument computer. The [iHub project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001) opens with the station running in the background. Under **Project Files**, double-click a campaign, then click **Run campaign** once. Opening the file alone loads the workflow. Leave the inputs blank for a new run. Only **02 Globus Transfer** needs a session ID to send an earlier measurement directly.

| Campaign | Operation | Effect on the instrument PC |
| --- | --- | --- |
| [00 Open Raman Controller](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001/00%20Open%20Raman%20Controller.icmp) | `open_controller` | Shows or restores the **Laser + RamanAutofocus Controller** window. |
| [01 Auto Focus](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001/01%20Auto%20Focus.icmp) | `auto_focus` | Opens the controller's [Auto Focus settings](#auto-focus-with-fixed-x-and-y) directly. Use **Check USB** in the dialog before reviewing the search. |
| [02 Globus Transfer](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001/02%20Globus%20Transfer.icmp) | `globus_transfer` | Choose saved measurements locally or enter one exact `session_id` in the node to queue a transfer to VT ARC. |
| [03 Auto Focus and Transfer](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001/03%20Auto%20Focus%20and%20Transfer.icmp) | `auto_focus` → `globus_transfer` | Save locally and send the folder to VT ARC after successful completion. |

**Auto Focus** stays active in iHub while you review the settings and while the instrument runs. Opening settings leaves USB idle. Use the local controller to check USB, approve and start a run, monitor progress or request **Stop**. Opening the standalone Globus picker completes the picker request without sending files.

The Windows controller owns the USB devices. The [portable_Raman project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001) uses **Portable Raman Broker** (ID 2). **iHub broker · Connected** indicates the Windows service has connected to its dedicated RabbitMQ endpoint at `127.0.0.1:5673`. The project has its own campaign orchestrator. Bind the example campaigns to your local service and use the copies in the dedicated project.

Under **+ → Services**, choose **PORTABLE RAMAN → Portable_Raman** for `open_controller`, `calibration`, `auto_focus`, `line_scan` and `grid_scan`, **GLOBUS TRANSFER → Globus_Transfer** for `globus_transfer`, or **MACHINE LEARNING → Machine_Learning** for [individual models and the four-model comparison](../Machine_Learning/README.md).

### Scan after Auto Focus

For a single silicon plane, connect **Auto Focus → Calibration → Line Scan or Grid Scan → Globus Transfer → Text**. Use direct dependency edges in one task group. Leave the ID fields blank. Connect the final node's `message` to Text.

1. **Auto Focus** saves the search locally. After the repeat passes, the station verifies shutdown and leaves Z at the confirmed focus. **Calibration** uses that repeat and its dark without another exposure or move. Review the silicon peak and choose **Apply...** to continue. A weak peak leaves Apply disabled. The correction applies to subsequent spectra. The saved focus spectra stay unchanged.
2. Keep the same silicon sample and focal plane throughout. The station checks the focus session and applied calibration before the scan. A restart, unrelated calibration, intervening acquisition or move invalidates that focus. For a separate silicon reference and sample, templates **04** and **05** still use **Calibration → Auto Focus → Scan**. Supply an already focused stationary reference or an eligible Viewer CSV, then focus the sample. Without Calibration the active profile or nominal scale applies.
3. Choose **Power** (Low, Medium or High) and **Integration** (100–10000 whole ms per frame). Each new scan starts at Low and 100 ms. With the same power and integration as Auto Focus the scan reuses its verified dark counts by pixel. The local copy in `dark.json` records the original time and `source_session_id` with the current calibrated axis. A change in power or integration calls for one new dark before the scan. The window shows which applies.
4. Enter **Start X** and **Start Y** in absolute mm, even when homed at zero. A blank start uses that axis's current coordinate. X and Y default to 0–24 mm unless narrower bounds are configured. The allowed travel must cover the approach and all samples. For **Line**, choose X or Y, 1–100 points and a signed step. Both axes can move to the start, then the other axis stays fixed. **Grid** takes separate X and Y counts and reverses X on alternate rows. Set 2–100 points per axis, up to 400 total. The minimum step magnitude is 0.003 mm. Leave margin for positioning and backlash, including at the first X when the grid returns.
5. Select **Check USB**. Review the complete path at the confirmed Z. The first approach is dark. One continuous interval covers all planned points, including XY moves and settling. Each station acquires one frame after arrival. Integration is detector time only. Approve this mode locally only when the SOP covers illuminated travel and the full dose, enclosure, interlocks and clearance have been checked. **Stop**, **Laser OFF** or **Esc** ends the run.
6. **Globus Transfer** is optional. Connect it after the scan to transfer only its completed folder, including the source focus session ID, confirmed Z, calibration, dark, point spectra and CSV. Without that connection the data stay local. Incomplete acquisitions cannot feed the linked transfer.

For [Machine Learning](../Machine_Learning/README.md), supply the folder name of a calibrated High 300 ms Auto Focus, 1D or Grid session as `session_id`. Alternatively, draw a direct edge from Auto Focus, Line Scan, Grid Scan or Globus Transfer in the same task group and leave the ID blank. Multiple models may share that output. Connect each model's `message` to a Text renderer. Inference reads the saved final point spectra and matching dark reference on this PC. It never triggers a measurement or transfer. The three pure-sample models return labels and review flags.

**06 Raman Pure Model Comparison** connects `pure_compare` to Text. Enter an exact scan folder name or keep `@reference` to replay the three training grids. The repository template contains example bindings. To generate a fresh copy for a configured project, start the service, register Machine Learning and run `..\Portable_Raman_Environment\Scripts\python.exe -B make_pure_campaign.py --out .` from this directory. Import the new file into the same project. Choose a directory without an existing file of that name.

**[07 Raman Model Comparison](NEURAL_V2.md)** and **[08 Raman Preprocessing and QC](PREPROCESS_08.md)** use one saved session each. Enter a completed local folder name in the **Saved scan** JSON input. The templates use example broker and service registrations. Check the Machine Learning nodes against your local registration before running them.

**Auto Focus → Globus Transfer → Text.** Use **03 Auto Focus and Transfer** or connect Auto Focus directly to Globus Transfer in one task group. Leave `focus_id` and `session_id` blank. Map the transfer node's `message` to Text.

1. Check for **Save locally + VT ARC folder on success** in the local settings. A standalone Auto Focus or the desktop button shows **Save locally only**.
2. Globus waits for a confirmed repeat, successful SDK shutdown checks, a final focus position check and local export. The dedicated orchestrator passes the completed session ID to the linked transfer. A cancelled, unconfirmed or failed search cannot trigger that transfer.
3. After [delivery verification](#globus-transfer-and-recovery), **Text → Preview** shows the confirmed Z in mm, **Globus SUCCEEDED**, the VT ARC folder and the task ID.

A live scan moves the stages and switches on an invisible 785 nm laser. The [Hamamatsu C15471 data sheet](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf) identifies the module as Class 3B and explains the need for external safety measures. A trained operator must verify the enclosure, interlocks, laser protection, clearance and emergency stop under the lab procedure before a live run. Stay at the instrument. Software readback alone cannot establish that the beam is off.

## Start and check the station

1. Double-click **Start Portable Raman.cmd**. The launcher checks Docker Desktop, the three dedicated Raman containers, shared iHub dependencies, the project route and the dedicated queue. It checks Globus Connect Personal and waits for a recent heartbeat with the current endpoints. A repeat launch reuses the station. Normal startup leaves USB alone.
2. Run **00 Open Raman Controller** for the main window or **01 Auto Focus** for the search settings. Run **02 Globus Transfer** for saved results or **03 Auto Focus and Transfer** for a new search with upload. To check connectivity without opening a window, use `verify_ihub.py`. It reads only the service heartbeat and endpoint schema on the broker.
3. Before instrument access, verify shutdown at the instrument and close Raman Spectrum Viewer, the old Qt controller, SampleApl, Kinesis and other applications holding the instruments. Select **Check USB** in the controller or Auto Focus dialog for fresh readings. Resolve any **Verify OFF** prompt locally before use.
4. Select **Check Globus** to verify the existing PCL CLI session, local source and VT ARC destination. This optional check reads both directories. Only a transfer confirms write access.

### Startup checks

- **ONLINE** describes the iHub connection. The desktop sends a heartbeat every 60 seconds. If an old tab shows **STALE**, run the launcher and refresh that tab after startup. The launcher checks the local iHub session, dedicated queue and service heartbeat. It never changes the shared broker or restarts EBL.
- **USB 4/4** means the expected spectrometer and all three axes responded. The controller checks the SDK OFF readback and stationary axes. The explicit diagnostic command `"Start Portable Raman.cmd" test` requires a fresh USB result and opens no browser tab. **Not homed** is separate from USB connectivity. Startup never homes an axis.
- If the Viewer has just closed, the check retries a denied initialization up to twice. If access still fails, verify shutdown on site, close the other instrument software and select **Check USB** in the controller. For a shutdown fault, follow the existing **Verify OFF** procedure at the instrument. Automatic startup cannot clear a fault.
- The local installation uses broker 2 and service 16. If these registrations change, verify the project before updating `raman/hub_health.py`. The launcher uses a temporary local session and does not store or reuse browser cookies.

### Stop the station

In normal iHub mode, closing an idle, fault-free window hides the controller and clears local preparation. Run **00** to show it again. The station stays online while hidden. During an operation, closing the window requests a stop and keeps the window available for review. Save your work and use the Stop script to exit fully.

Double-click **Stop Portable Raman.cmd** next to **Start Portable Raman.cmd** in `D:\Portable Raman`. Finish pending work and verify physical shutdown at the instrument first. The script requests a normal exit from the local controller. An active job, outstanding approval, open dialog or busy Raman SDK blocks automatic closure. An idle controller with a saved shutdown fault can exit once the SDK has released the device. The fault stays on disk and blocks instrument use after restart until the operator resolves the issue on site and completes **Verify OFF**. You can stop the software with the device disconnected. The script never requests laser emission, movement or cancellation. It does not measure optical output or disconnect instrument power.

The script stops only the dedicated project UI, campaign orchestrator and broker. Save work in iHub first. In-memory campaign state is lost when the orchestrator exits. Docker gives the Raman orchestrator 15 seconds to finish background tasks before forcibly ending that service. This deadline applies only to the orchestrator. The script verifies its exit before stopping the broker. The broker volume, shared iHub platform, EBL, Docker Desktop, browser and Globus Connect Personal stay in place. An existing browser tab can be refreshed after the next start.

From a command prompt in this folder, use `"Stop Portable Raman.cmd" check` to inspect software status. Use `"Start Portable Raman.cmd" maintenance` to launch the real services and controller without opening USB devices, Globus or a browser on startup. These commands do not confirm the current physical state of the instrument.

### Startup options

- **Portable Raman** runs independently of the PCL launcher. It does not invoke the EBL or JEOL startup scripts, recreate running containers or reset Docker Desktop. Docker may restart other containers according to their own restart policies.
- To open the controller locally, run `D:\Portable Raman\iHub_Raman\02_Start_Raman_iHub.cmd`. It restores an existing station. If no station is running, it starts a standalone controller that can check USB on startup. Verify shutdown and close other device software first. Keep its console open. Run `D:\Portable Raman\Portable_Raman_Docker\Start_Services.cmd` to check just the three Portable Raman containers.
- Run `"D:\Portable Raman\Start Portable Raman.cmd" test` from Command Prompt to launch without a browser or a pause on error. This mode checks the real USB devices and iHub connection even when reusing an idle controller. For maintenance, `station.py --wait-for-usb` starts the UI and broker service without opening devices.
- Use **Stop** on the first toolbar to request cancellation. Open **Manual Move** to check individual axis states. The footer and log show faults. Only the Raman spectrum trace is blue. The autofocus curve and dark reference are shown in grayscale. Windows controls the appearance of system dialogs.

### Manual laser control

**Power** applies to manual operation started with **Laser ON** at the current position. Selecting a different preset shows **Power changed · Capture Dark** on the existing button. This reminder sends no USB command. Use the same integration for the dark frame. The reminder clears after capture or an automatic power reset. A standalone dark frame is saved separately and manual spectra remain raw. The selector starts at Low and locks during checks and acquisition. Switching windows or cancelling preparation preserves the selection. An actual manual shutdown or laser fault resets it to Low. **Auto Focus** and [linked scans](#scan-after-auto-focus) each have independent power and integration settings.

| Preset | SDK code | Typical output | Specified range at 25 °C |
| --- | ---: | ---: | ---: |
| Low | 1 | 5 mW | 4.25–5.75 mW |
| Medium | 2 | 25 mW | 21.25–28.75 mW |
| High | 3 | 50 mW | 42.5–57.5 mW |

These are [C15471 specifications, page 2](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf#page=2). Actual power at the sample requires independent measurement. The SDK numbers follow the Hamamatsu DLL specification, pages 62–65. The original Qt application called the middle setting Medium.

Only a trained local operator may authorize emission. Resolve any inconsistent indicator or other fault before use. Verify the sample, enclosure, reflection containment, interlocks, protection and independent hardware shutdown for the chosen power. Keep the optical path enclosed throughout. A driver hang, lost USB connection or terminated process can prevent software shutdown. Use the lab's hardware emergency procedure immediately if shutdown is uncertain.

1. Verify that all three axes are homed and clear of limits. **Check USB** checks the connection. Arming and manual laser control never initiate motion. If a reference is missing, verify shutdown and clearance before homing separately.
2. Select the lowest suitable **Power** and set **Integration** in whole milliseconds from 100 to 10,000. The default is 100 ms. The detector cycle adds 100 ms. Changing integration does not limit laser-on time. Repeat **Capture Dark** at the same integration if you need a dark measurement. The manual control saves a raw single spectrum. Calibration and automatic acquisition retain their original timings.
3. Verify the full permitted travel on site. **Wheel Limits...** lets you narrow the manual bounds for this window. The defaults are 0–25 mm per axis, restricted further by any tighter controller bounds. These settings are independent of Scan Setup. The software cannot physically stop the external wheels. Changes in feedback, an active switch, missing reference or an out-of-range reading block startup.
4. **Arm Laser** confirms the operator has checked the SOP, protection, prior faults and wheel limits on site. It reads the disabled state twice and checks XYZ. Review the power and bounds in Laser Control. After **Ready**, **Laser ON** requests continuous emission. Wait for **LASER ENABLED** before any approved wheel movement. **Monitor** only toggles live spectra. **Single Scan** only requests one spectrum. Neither can start the laser.
   - Each approval is valid for one start within 30 seconds of readiness. Switching windows before starting, pressing **Esc** or clicking **Laser OFF** cancels preparation. When preparation is cancelled during the read-only check, the check finishes without enabling Laser ON. Returning to the window never starts a request. Loss of foreground during the SDK opening also requests cancellation.
   - A click starts the final device checks. SDK feedback can take a few seconds. **Laser OFF** also works during startup.
5. **Single Scan** requests a fresh 2,048-pixel spectrum. Let all axes settle first. The station discards a single frame if movement is detected. Wait for the save message. Raw counts, shift axis, calibration, integration, observed XYZ positions and preset are stored under `sessions/laser_checks/<session_id>/single_######.json`. There is no averaging or repeat count.
6. **Laser OFF**, **Stop** or **Esc** requests shutdown, including during a live frame. Minimizing or closing the window also requests shutdown. The station stops issuing frames, cancels a pending capture and requests laser OFF on the same SDK connection. It verifies OFF again before restoring defaults. Verify physical shutdown at the instrument. There is no automatic restart.
   - A blocked SDK call can prevent shutdown. If the state is uncertain, keep the enclosure closed and use the lab's hardware emergency procedure immediately. A timeout retains the fault and reports the SDK process ID and last available status. The last report may precede the blocked call. Do not kill the SDK process, remove the marker or retry emission. Have the fault investigated on site. **Verify OFF** requires local clearance and a free SDK connection.
7. **Auto Focus**, **Grid Scan** and **1D Scan** require a separate operation from idle. They cannot take over a manual session. Automatic focus still homes Z with X and Y held fixed.

The integration control follows the Raman Spectrum Viewer instruction manual, sections 5-3 and 6. The DLL specification includes a more restrictive 100 ms guaranteed operating note. Verify longer integrations locally under the lab procedure. The station checks timing readbacks before use. The manual detector adapter is `raman/HamamatsuManual.cs`. The previous adapter is retained for compatibility with older running processes.

### External XYZ wheels

Home all three axes with the laser off. Approve manual XYZ operation only if the lab procedure authorizes illuminated XYZ travel at the selected power. Verify the absolute minimum and maximum of every axis in mm with stopping margin. Confirm independent physical stops, external wheel access, sample clearance and an interlocked enclosure containing the beam and all reflections over the entire combined volume. See the [C15471 safety notice](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf#page=1) and [Virginia Tech laser safety program](https://ehs.vt.edu/programs/radiation-safety/laser-safety.html).

The application never drives a motor in a manual laser session. Use only the external wheels, never a Home button. The station checks encoders even when Monitor is off. Missing feedback, lost reference, hardware limits, controller faults, observed travel outside the reviewed volume or lost supervision request shutdown. USB polling is delayed. It cannot constrain physical motion, verify interlocks or establish safe clearance. Independent hardware protection is essential.

Moving spectra are previews. Encoder samples describe observed positions during the request, not a synchronized measurement of exposure position. A saved XYZ single includes the encoder range and reviewed limits. Manual control is local only, with no automatic upload. A single station driver owns USB through SDK cleanup, including after a timeout.

### Recover a manual laser fault

Lost XYZ supervision requests immediate shutdown. An interrupted manual run can leave an unresolved session and diagnostics in `incomplete.json`. A clean run requires valid controller feedback, a single OFF request followed by consistent OFF readings, successful preset handling and clean SDK closure. Verify physical shutdown and recheck positions before moving. Unexpected SDK results, including a first OFF readback of ON even if a later readback is OFF, still require fault recovery. Never treat an SDK readback as a measurement of optical power.

An unexpected ON readback after an OFF command blocks further use even if subsequent shutdown commands report OFF. Restarting the application retains the lock. If shutdown is uncertain, use the hardware emergency procedure immediately. Keep the optical path enclosed.

After a trained operator has verified safe physical shutdown, **Verify OFF** replaces **Check USB** in the top row. The local operator confirms the read-only check. The station opens a new connection, checks the instrument identity and initial state, reads the disabled state twice and checks the stationary controllers. It sends no command to enable the laser, change power, move a stage or capture data. A failed check retains the lock. Successful verification archives the previous session marker and the readback evidence under `sessions\laser_checks\recovery\`. The earlier fault report remains intact. Power defaults to Low. Do not resume emission until the underlying discrepancy is resolved.

### Wavenumber calibration

**Calibration...** and **Auto Focus** are independent. Calibration corrects the horizontal scale in cm⁻¹. Autofocus searches along the mechanical Z axis for repeatable spectral features. Neither operation starts the other. Autofocus works on an unknown sample with the nominal scale, even before the first calibration.

Check a single-crystal silicon standard before a quantitative measurement series, after a change to the spectrometer or optics, and whenever a reference peak drifts. The saved correction persists across restarts. Follow the lab's reference schedule. Changing samples alone does not require a new correction.

1. Start with a focused, verified silicon reference. Keep the reference and optics stationary. Leave manual emission off. Use only one application at a time with the spectrometer.
2. Select **Calibration...** and **Capture Reference...**. The station checks USB before capture review. Review the local confirmation. This requests one dark frame and one Low light frame at the current position, with the existing 100 ms integration. It never homes an axis, searches for focus, retries or uploads. **Stop** or **Esc** requests cancellation. Verify physical shutdown on site. If shutdown is uncertain, follow the lab emergency procedure immediately.
3. Alternatively, select **Calibration...** and **Viewer CSV...** to review a dark-subtracted silicon export from Hamamatsu RamanSpectrumViewer. This reads a file without accessing USB. The station averages the recorded frames, checks the wavelength table and reports the measurement date. Only a reference acquired today, in local time, is eligible for a new correction. Older files are for inspection. The Viewer CSV does not prove the serial number or rule out hidden clipping. Confirm the instrument, sample, exposure and source data before applying.
4. Review the peak position, effective excitation wavelength and total offset. **Use Lorentzian fitting** is selected initially. Clear it to use the maximum measured pixel. The target is 520.6 cm⁻¹. A weak, ambiguous, unresolved or saturated reference cannot be applied. A failed check or closing the dialog keeps the previous settings.
5. Choose **Apply...** and confirm the reference to save it for subsequent acquisitions. Check an independent reference spectrum before relying on corrected peak positions. **Reset to 785 nm** clears the correction for this instrument. Neither button changes a hardware setting or overwrites previously recorded spectra.

The calculation follows the RamanSpectrumViewer instruction manual, sections 8-1 and 8-4. The starting table matches the 2,048 pixel positions of the station's original 785 nm exports. With wavelengths in nm, the shift is `10^7 (1 / source - 1 / pixel_wavelength)`. The new total offset is the previous reference-axis offset plus `520.6 - measured_peak`. The saved effective wavelength is `10^7 / (10^7 / 785 + total_offset)`. This is a numerical correction, not an independent laser wavelength measurement. The station applies the total offset once to the nominal scale.

The reference checks are local quality criteria. They include a 460–580 cm⁻¹ nominal window, signal-to-noise ratio of at least 12, a resolved width of 4–22 cm⁻¹ and R² of at least 0.90 for Lorentzian calibration. They require validation on the installed instrument. Passing these checks alone cannot identify the reference material.

Settings are stored by instrument serial number in `Portable_Raman_Config/calibration.json` with UTC time, method, source, measured peak, offset and effective wavelength. A self-contained local reference is saved in `sessions/calibration/<session_id>/reference.json`. A running scan locks calibration changes. Only the local controller provides calibration controls.

### Reviewing spectra

The plot starts at 200–2500 cm⁻¹. **Full range** shows all detector pixels, including those outside the specified band. **Dark Subtraction** is initially on for paired frames. It uses the matching dark from the same acquisition and retains negative values. Viewer exports already corrected for dark are displayed as recorded. The checkbox is unavailable when no reversible pair exists. **Capture Dark** produces a separate diagnostic record.

**Open Spectrum...** accepts a station frame JSON or a RamanSpectrumViewer CSV. Archived data retain their own scale. Keep the session dark file beside the focus and point files for paired review. The station's own multi-point `spectra.csv` is a separate analysis export. Zoom with the wheel. **Analyze Latest** finds local peaks on the visible trace. **Peak Fit...** fits one positive Gaussian or Lorentzian on a linear baseline in the selected interval, with a dashed overlay, center, FWHM, height and R². Adjust the interval to include both sides of one peak. Display controls and peak fitting never change a stored spectrum or the focus score.

### Focus an unknown sample

Leave manual emission off. **Auto Focus** holds X and Y at their measured positions, homes Z and searches for repeatable spectral features. It requires no sample name, target band or initial focus estimate. The station takes one dark reference at the chosen integration time and requests continuous emission at the reviewed preset during the search, including Z moves. Verify the local procedure allows illuminated travel before approving the run. Line and grid scans use the same score at each planned XY location.

Focus means the strongest supported spectral response within the reviewed range. A substrate, window or another layer can dominate the spectrum. This measurement cannot identify a material or prove that the selected layer is the intended one.

**Open Spectrum...** displays a saved frame. **Redraw** refreshes the plot without taking an exposure. **Home** and **Manual Move** always address physical instruments.

## Home and position the stages

Select **Home XYZ** to check the devices. After verifying clearance, laser shutdown, the reference order and hardware stop on site, choose **Path clear · Home XYZ** in the status bar. **Cancel**, **Esc** or a 60-second timeout discards the request. The command physically homes X, then Y, then Z, even if a controller already reports zero. Each axis must complete before the next starts. Approve this order only if the full paths are clear, including lateral travel at the current Z. Otherwise use the individual Home buttons after verifying safety. The station checks SDK OFF before and after each axis, waits for completion and stable feedback, and monitors the idle axes. Stop, an unexpected limit, a switch that fails to release, a changed setting or a timeout interrupts the sequence. Verify physical shutdown and position before any further action. No automatic retries.

**Home XYZ reconnect.** When a partial SDK travel range requires reopening the controllers after a completed Home, the station checks all three serial numbers, settings, references, positions and limits again. Only the paired KDC101 `settingsReset (0, 5)` notices in the initial connection queue with a settings reply are accepted. New resets during motion or settling still abort the sequence. Resolve any unexpected motion after Stop on site before approving another Home.

**Physical Home.** Single-axis Home, Home XYZ and the Z Home before Auto Focus use the same Kinesis sequence. The station sends one `CC_Home`, waits for the controller's `Homed (2, 0)` event, allows 500 ms to settle and verifies two stationary readings near zero with clear switches. The controller handles reversal at its reference switch. Clear input samples during the controller's return are provisional until Homed and clear, stationary feedback. The controller can briefly report idle before the offset move. Once return travel has been observed, the same reference input can change again at the same encoder position (within five counts) during this pause. The station continues waiting for the current command's Homed event. It checks the controller profile, return direction and original offset from first contact throughout any renewed contact. It records these events as `reference_recontacts`. An opposite input, a contact after Homed or a renewed contact outside this return interrupts the operation. There is no separate switch timer. Stop, the overall operation timeout, stale feedback, faults, unexpected switch contact and abnormal travel still abort the operation. See the [Thorlabs communications protocol](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=77).

On a Home interruption the station immediately requests a stop on each attempted axis. It monitors all three controllers over the full two-second observation period and requires at least three distinct stable readings per axis. Movement after an apparent stop remains an error even if the axis later settles. Suspend operation and have the cause investigated on site. Stationary feedback with a hardware limit still active leaves Home incomplete. Do not retry. Have the stage and switch checked on site. An unconfirmed stop requires immediate on-site attention. If a reference input returns before Homed while the controller reports idle, `idle_recontact` records the last clear and active encoder counts. `stop_feedback.idle_switch_changes` counts switch changes between consecutive valid idle readings within five counts of the same position during stop verification. The log records the observed Stopped event (2, 2) in `stop_feedback.stopped_event` separately from `motion_observed` and the final stationary check. A late Homed event cannot change a failed sequence to a success. These observations do not identify the physical cause. See `sessions/diagnostics/<session_id>/home_xyz.json` for the per-axis status flags, encoder counts and timing.

Nonblocking software indicators and unset travel bounds appear in Scan Setup and the relevant motion reviews. Hardware contacts, blocking faults and communication errors remain visible in the main window.

**Limit active** in the X row of **Manual Move** indicates an active hardware limit switch on X. A controller can report both a home reference and an active switch. The station blocks homing, manual moves, live scans, arming and **Laser ON** while any switch is active. Keep the stages stationary and have the setup checked on site under the lab's procedure. Use **Check USB** to refresh the status after inspection. A cleared indicator alone does not establish safe travel.

**Check limits** indicates a blocking or ambiguous software limit. The [Thorlabs protocol](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=126) lists 0x4 and 0x8 as software indicators. The bundled DCServo header marks them inapplicable. The station reads the [stop policy](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=76) each time it opens the controllers. A single indicator is advisory only on a recognized linear KDC101 with valid switch and homing settings, both hardware switches set to make on contact and software mode 1 (Ignore). Both indicators together, unknown settings or an active stop mode still block positioning on that axis and live scans. Independent host travel bounds remain mandatory. Hardware contacts 0x1 and 0x2 always block starting motion or light capture.

The original Qt launcher used the worker in `Source/RamanAutofocus/RamanAutofocus/RamanAutofocusTest.cpp`. This station uses the same Kinesis DLLs and completion messages for Home (2, 0) and absolute positioning (2, 1). After Home it waits 500 ms before checking that the encoder is stable. It never retries Home automatically. The old 2D routine moved Z to 20 mm and returned to a fixed 4 mm working height after sampling. Those commands do not establish a focus position or clearance for an installed sample.

**Verify the actuator labels, mounting and travel.** The KCH301 provides a shared USB and power connection for three KDC101 controllers. This configuration expects Z825B actuators. The station uses the [Z8xx nominal conversion](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=36) of 34,554.96 counts per mm of actuator travel. The old Qt software used 34,700. Do not reuse a saved Qt coordinate without checking it. This conversion describes the actuator, and the installed geometry determines the resulting sample displacement. Inspect the mount and clearances on site. The original controller settings did not provide a reliable SDK scale or travel envelope.

| Axis | KDC101 configuration key | Z825B cable label key |
| --- | --- | --- |
| X | axes.X | actuators.X |
| Y | axes.Y | actuators.Y |
| Z | axes.Z | actuators.Z |

Configure these keys in `devices.local.json`. The USB connection verifies controller serials. Actuator labels are optional metadata entered by the operator. Recheck the physical pairing after any cable or hardware change. The application never loads a controller profile, resets a switch, or writes limit parameters. An active switch at zero needs on-site review before further use.

The controller automatically checks USB for **Home X/Y/Z**, **Home XYZ**, **Manual Move**, the **Auto Focus** toolbar button, line and grid scans, **Arm Laser**, **Capture Dark** and reference capture. If you open Auto Focus from iHub, select **Check USB** in the dialog. Motion and scan requests use the status bar for local approval. The station uses the new readings and still validates the approved operation on the hardware connection. Stop or cancel during a check to discard the pending review. A successful motion publishes the measured positions of all three axes. After a scan this includes the return to zero or clearance. A check never repeats a motor command or clears a shutdown fault.

1. Close Kinesis. Identify each stage by serial number. Check its configured home direction, speed, full travel, sample, objective and cable clearance. Verify the laser is off and the hardware stop is accessible. Decide the safe order on site. Startup and arming do not move the stages. Every approved live autofocus run starts with one Z Home, even if Z already reports homed.
2. On the top toolbar, select **Home X**, **Home Y** or **Home Z**. Review the serial number and confirm the full path in the status bar. **Home physically seeks the reference and may cross the Min and Max values.** Wait for the selected axis to finish and verify the stage is stationary. The readout can be a few encoder counts away from zero. If feedback fails, check the hardware and run **Check USB** again. Never assume that an interrupted axis reached home. A successful Home refreshes all three axes automatically. You can select the next axis without a separate USB check. If only the reference offset was populated in the SDK cache, the station reopens the controllers for readback and checks the Home result again. It never repeats the motion.
3. Select **Manual Move** to show or hide positions and manual controls. Enter the verified **Min (mm)** and **Max (mm)** for each axis you want to position. These fields are shared with **Scan Setup...** and last for this window only. Both the current position and target must be inside the range. Do not widen the range just to pass a check. See the [Thorlabs controller scaling tables](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=36) for the dependence on the stage model.
4. After homing, use **−X** or **+X** for a single step of **Step (mm)**, initially 0.01 mm. For an absolute position, enter **Target (mm)** and select **Move X**. Y and Z work the same way. Review the requested position and encoder counts before confirming. Verify Z clearance before any lateral move. The controller never retracts another axis for a manual move.
5. **Stop** requests cancellation during homing or motion. Check actual motion at the instrument. If there is any danger, use the hardware stop immediately. The station locks other actions during a command and never retries a failed move automatically. If feedback fails, investigate on site and use **Check USB** for diagnostics. Expired readings refresh on the next request. The panel reports the last readings when idle and updates during a manual action. It does not poll an idle instrument continuously.

Manual motion is local only. Each action verifies the Raman module's laser-off reading, makes no exposure and uploads no data. Keep the Kinesis application closed so the station can use its bundled Kinesis libraries.

## Auto Focus with fixed X and Y

**Home and scan limits.** The Z controller seeks its reference switch before returning to zero. Its configured offset is 10,366 encoder counts (about 0.300 mm at the nominal scale). A brief negative readout during the controller's Home cycle is possible. The offset does not specify a safe clearance or a scan limit. Verify the entire mechanical path before approving. No negative scan target is allowed.

During both manual and autofocus Home, the station records [Kinesis LimitUpdated (2, 3)](https://msl-equipment.readthedocs.io/en/latest/_api/msl.equipment.resources.thorlabs.kinesis.messages.html) and continues waiting for Homed (2, 0). Stopped (2, 2) or an unexpected move still aborts the run. After Homed it waits 500 ms, checks the stationary axes, reads back the Z limit and Home settings, then waits another 200 ms and checks the axes again. Scanning requires unchanged settings, the Z home reference, clear switches, fresh feedback and unchanged X and Y.

**Before Auto Focus homes Z**, a stationary, referenced Z can start up to one positioning tolerance (35 counts) below nominal zero for laser-off Home review. The controller limits and fault checks still apply. The signed start reading must match exactly when checked again before motion.

**After the Homed event**, both stationary Z readings must be within ±5 encoder counts of zero (about ±0.145 µm nominal) and differ by at most 5 counts. The station keeps the signed readings. A negative residual within this window permits laser-off preparation only. The window closes when Z moves or leaves it. Negative scan targets and light frames at negative Z remain blocked.

If the SDK first reports a finite travel range with LimitUpdated, that range must include the entire reviewed interval. On this station the Z controller also reported a lower limit of −10,366 counts after Home with the upper limit still unset. The fixed-XY search recognizes this transition only from initially unset limits after the verified reference contact, release, LimitUpdated and Homed events. It checks the original Home settings and locks the reported bounds for the rest of the run. The operator must independently verify the upper stop and collision margin. The software enforces the reviewed Z interval and never treats 2,147,483,647 as usable travel. Other incomplete bounds and later changes stop the run.

On failure, inspect `home_z.feedback` in `incomplete.json` for the completion event, signed readings, controller bounds, contact flags and feedback age. A later idle reading at zero does not resume a failed scan.

Verify shutdown at the instrument before checking USB. Both routes use the same settings on the instrument PC.

- From iHub, run **01 Auto Focus** and select **Check USB** in the dialog. A newly opened dialog requires fresh readings even if the controller recently checked USB.
- From the controller toolbar, select **Auto Focus**. The controller checks USB before opening the dialog.

If the readings expire after five minutes, select **Check USB** again in the dialog. X and Y remain locked to the measured encoder positions throughout homing, the search and final Z verification.

1. **Home Z first** applies to every live autofocus run. Review the full homing path separately. The physical switch can lie beyond the scan limits. Fixed-height line and grid scans never home Z. **Capture Dark** and manual moves never initiate a Z Home.
2. Check the readings. X and Y must be homed. All axes must be stationary, enabled and clear of active limits. Review the Z settings, initial position, path to the switch, and safe return to zero on site. The **Safe Z stop** applies after Z Home. For example, a stationary Z near 3 mm can be reviewed for a 2.5 mm search if the full path to the Home switch and back to zero is clear. The pre-Home reading must meet the station's own bounds and match the reviewed encoder count exactly before motion. It never extends the search range. An unreferenced Z reading cannot establish physical clearance. The station requires zero Z backlash compensation for this mode.
3. Choose **Power** (Low, Medium or High) and **Integration** (100–10000 whole milliseconds per detector frame). Each new dialog starts at Low and 100 ms, independent of the manual controls. Enter **First sample** (0 to sample at home) and the **Safe Z stop** verified for this assembly. The stop starts blank. Keep a margin for positioning error and stopping distance. Choose a **Coarse step** of 0.02–0.10 mm. A step wider than the detectable focus region can miss the line. The program fits 4–500 intervals inside the requested range. The final target is one positioning tolerance (35 counts, about 0.00101 mm) below the last permitted encoder count. Earlier coarse targets do not change. For example, a 3 mm stop gives a last target of 2.99896 mm. The reviewed stop remains the hard limit on feedback. This allowance does not replace the physical clearance margin.
4. Select **Review live search...** and check the preset, integration, Z range, step and frame budget in the controller footer. A 0.1–10 mm interval with a 0.04 mm nominal step uses one dark frame and up to 261 light frames (249 coarse, 11 fine and one repeat). The selected preset covers the whole search, including repositioning between frames. The detector integration time does not limit laser duration.
5. Confirm enclosure of the full beam path and reflections, working interlocks and independent shutdown for illuminated Z travel. Complete the laser SOP checks at the instrument. Only then select **SOP verified · Start Auto Focus** with the reviewed preset and integration in the footer to start Z Home and the search. Stay at the station.
6. **Focus curve** shows the selected signal versus Z. The search records the first detection and compares the entire coarse sweep. It refines the strongest interior response between its neighbors. A candidate supported by the adjacent spectra still requires one independent measurement at that Z. The station verifies shutdown and checks the final Z against the repeat position. A search never extends the approved range. A failed or cancelled scan may stop away from zero. Inspect the station before any further motion.

**Illumination sequence.** Home Z, capture the dark reference and reach the first sample with the laser disabled. A single supervised stream starts there. The software watchdog allows 30 seconds plus 2.9 seconds and the integration time per planned light frame, rounded up to whole seconds. Plans above the original 1569-second maximum are rejected before motion. After Medium or High, the station also checks the return to Low while disabled. This bounds the software request and cannot guarantee physical shutdown or establish a safe dose. Approve only if the full interval is acceptable for the sample and the installation. Only a fresh stationary frame at a verified position enters the score. The same stream covers the coarse sweep, the fine sweep and the final repeat. During a search the Laser Control heading shows the SDK state. For the last planned Auto Focus frame, the SDK adapter stops acquisition and requests OFF before sending the spectrum to Python. The stream also requests OFF on failure, cancellation or loss of supervision. The station checks for two disabled readings before buffer release and one afterwards. A clean final frame has a separate end-of-stream report. If shutdown fails, the local record keeps any validated repeat evidence separately from the fault. An unchecked frame in `unchecked_repeat.json` is diagnostic only. It checks the shutdown response and releases the spectrometer before completing the search. No automatic restart is attempted. A shutdown fault requires local recovery through **Verify OFF**.

**Auto Focus shutdown.** After a normal final frame, the controller immediately sends two absolute OFF commands in sequence. Both must succeed. The first enable query begins at least 80 ms after the first acknowledgement. Two OFF readings before buffer release and two afterwards must agree. The controller records `second_off_ack_ms`, `first_off_query_ms`, `first_off_reply_ms` and `off_recheck_reply_ms` relative to the first acknowledgement. The 80 ms setting is a software interval. It delays detection of a persistent ON state, and the two writes cannot establish which one took effect. Neither the interval nor the enable bit measures optical output.

**Stops and faults.** Manual operation, early stops and errors skip this wait. A Stop or lost controller connection interrupts an active wait. The scheduled second write uses one of the two available resends, leaving one immediate retry if a check fails. Cleanup still applies. Any ON readback, rejected command or failed verification remains a fault and blocks automatic travel and upload. Investigate any repeated discrepancy at the instrument before further use.

After on-site **Verify OFF**, a completed independent repeat with only an initial ON readback fault followed by three clean shutdown readings can be reviewed locally. The controller checks the saved frames and writes `z_search.csv` and `spectra.csv` under `sessions/_review/<session_id>/`. The original failed session stays intact. These tables do not mark the run complete or resume the campaign.

The station checks SDK laser disable before and after Home. It records the verified Z home readings and fixed X/Y positions in `home_z.json` and embeds the home record in the run result. A completed search saves `z_search.csv` and `completion.json`. The confirmed Z is stored in `zero_search.confirmed_z_mm`. The return position is separate. Only linked, completed searches upload automatically.

## Fixed-height 1D Scan and Grid Scan

1. Select **X axis** or **Y axis** and click **1D Scan**, or click **Grid Scan**. The controller checks USB and reads the referenced axes. Both scans hold the starting Z without homing, retraction or refocusing.
2. Choose power, integration time, point counts and signed steps. Blank X and Y starts use the measured positions. The defaults are 10 positions per line and 10 × 10 per grid. With 30 points and a +0.05 mm step, a line spans 1.45 mm. A grid with 10 X positions and 25 Y positions saves 250 spectra. Each position yields one spectrum. The controller rejects plans that exceed travel or the 1,569 s session timeout budget.
3. X and Y travel limits default to 0–24 mm. The scan dialog uses the station's X/Y limits when set. Set narrower travel in Scan Setup if needed. Check clearance for the approach and the whole route at this Z. Review the path, sample flatness and dose before approving.

Standalone scans acquire a dark reference and save locally. An independent iHub **line_scan** or **grid_scan** uses the current Z. A scan connected to Auto Focus verifies that the stage is still at the confirmed focus. Connect **Globus Transfer** for upload.

**Scan name.** Enter a unique folder name for a line or grid before review. Blank names use the automatic ID. Choose up to 64 characters, starting with a letter or digit. The controller checks for reserved names and existing folders before acquisition.

For X, Y and grid scans, **Confirm SOP, path & dose · Start** combines the local review and start in one click. Check the route and exposure before selecting it. Auto Focus and these scans wait at least 500 ms from SDK ON acknowledgement to the first frame request of each continuous interval. This wait counts toward the illumination timeout. No extra frame is collected. The session records the first request delay as `first_frame_request_after_on_ms` in `illumination.json`. The SDK status does not measure optical power or guarantee a Raman peak.

Fixed-height scans share the Auto Focus stream. The first sample starts the interval. The detector captures one frame per stationary point and the laser stays enabled between points. The status bar requires local approval for each route. Review the timeout in the scan settings. It is a software limit and cannot establish safe dose or physical shutdown. On the final frame the SDK adapter issues the paired OFF commands, waits at least 80 ms from the first acknowledgement before querying and verifies four OFF readings. The interval, readbacks and frame count are recorded in `illumination.json`. Stop and acquisition errors request immediate shutdown. An ON reply during shutdown blocks the run even if a later retry reads OFF. The separate per-point refocus options retain their stationary single-frame cycles.

**Clipped XY spectra.** Fixed-height 1D and Grid scans show **SATURATED** only when more than 10 raw pixels in a single light frame reach 65,535 before dark subtraction. Exactly 10 triggers no warning. The counter starts over at each point. The controller saves each valid frame once and continues the approved route without retries.

Point JSON retains the original counts, raw maximum, ADC limit, zero-based `saturated_pixels` indices and `saturated_pixel_count`. Use those indices with the dark reference's `shift_cm_1` for calibrated shifts. The `saturated` flag and one-based `saturated_points` still record any clipping. The separate `saturation_warning` flag and `saturation_warning_points` list identify only frames exceeding `saturation_warning_limit`. CSV columns are unchanged. Intensity above the ceiling is unknown even without a warning. Clipped points receive no peak score and Campaign 06 still marks them for review. Exclude them from quantitative analysis and training.

Dark references, calibration and autofocus retain their saturation checks. Invalid frames, instrument faults, stop requests and shutdown verification keep their usual handling.

## Plan a centered grid or line with per-point autofocus

1. Use the controls above to position the assembly at the first XY point near the estimated Z focus.
2. The scan request refreshes USB automatically. All axes must be homed, enabled, stationary and clear of limits. The approved Z center is retained through the initial Z Home. The Z interval must include zero and the entire approach to the first focus position. If that path is unsafe, do not approve the scan.
3. Open **Scan Setup...** and enter the settings below. For the first supervised trial, use a **1 × 1** grid. Even one XY point requires Z motion and 11 laser exposures. Verify the sample can tolerate repeated exposure.

| Setting | What to enter |
| --- | --- |
| X, Y and Z limits | Verified safe minimum and maximum positions in absolute mm from home. Leave room for backlash and the entire path. The software caps of 0–24 mm for X/Y and 0–20 mm for Z come from the old program. They do not establish safe travel. |
| X and Y point counts | 1–100 per axis, at most 400 XY points total. The first point is the current XY position. |
| DX and DY | Signed steps in mm. Use a magnitude of at least 0.003 mm on an axis with multiple points. The 2D scan reverses direction on alternate rows. |
| Z radius | Half-width of the search around the initial Z estimate, 0.016–1 mm. Verify both extremes at every XY point. |
| Clearance Z | Absolute Z position farther from the sample, used after each point and during lateral travel. It must lie outside the focus window. Check the retraction direction physically. |

## Per-point autofocus options in Scan Setup

Verify motion, laser protection, interlocks, emergency stop and transfer destination on site before starting either scan. Review the travel and confirm the plan in the controller's status bar.

- For a separate Z search at each point on a grid, open **Scan Setup...**, fill in the settings and choose **Review Grid + per-point AF...**.
- For a separate Z search at each point on a line, select the axis, open **Scan Setup...**, fill in the settings and choose **Review 1D + per-point AF...**.

### During a run

The local controller reports `SAVED_LOCAL` when it finishes a local run. In a linked Campaign, the transfer then runs separately. Wait for `SUCCEEDED` to confirm delivery.

| Control | Effect |
| --- | --- |
| **Power** | Select Low, Medium or High for local manual operation. |
| **Integration** | Manual measurement and standalone dark frames, 100 to 10,000 ms per frame. |
| **Arm Laser** | Confirm on-site safety checks and run the read-only preflight for one manual start. |
| **Laser ON / Laser OFF** | Click once to request the selected operation. Verify physical shutdown at the instrument. |
| **Grid Scan and 1D Scan** | Choose power and integration in the scan window. The separate per-point autofocus options under Scan Setup use Low and 100 ms. |
| **Pause / Resume** | Available for Grid Scan and 1D Scan. For Auto Focus use **Laser OFF**, **Esc** or **Stop** to end the run. Hiding or closing the station also cancels Auto Focus. Pause waits for the current operation to finish. Verify clearance, position and laser protection on site before selecting **Path clear · Resume**. |
| **Stop** | Request cancellation at the controller. Verify actual motion and laser status at the instrument. A submitted Globus transfer continues independently. |
| **Home XYZ** | Home X, then Y, then Z with the laser disabled. Verify the order and full paths first. |
| **Monitor** | Start or stop live spectra within a manual session. The laser stays on when preview stops. |
| **Single Scan** | Save one fresh stationary spectrum locally without changing Monitor. The laser remains enabled. |
| **Auto Plot** | Follow or freeze the display during automated scans. Manual frames always display. |
| **Redraw** | Redraw the latest available spectrum without taking another exposure. Use the mouse wheel to zoom and double-click to reset. |
| **Capture Dark** | Shield the optical path under the lab procedure before selecting **Capture Dark**. Capture follows a successful USB check without another prompt. Saves a separate laser-off spectrum under `sessions\dark_frames` without moving the stages or uploading. Linked scans can reuse the Auto Focus dark. |
| **Analyze Latest** | Summarize local peaks in the latest spectrum. This does not run a CNN or identify the material. |
| **Open Data** and **Open Spectrum...** | Browse local measurements or load a saved spectrum for review. |

**In an emergency, follow the lab's hardware shutdown procedure immediately.** Do not wait for software when the station is unresponsive, USB communication fails or laser shutdown is uncertain. After an interruption, recheck the hardware and actual positions before planning another scan.

**Laser command diagnostics**

Auto Focus and fixed-height scans verify the selected preset, enable the laser, reapply the same preset and check power and enable status. Each run uses a single shutdown sequence at its final frame or on interruption. It checks the enable bit after stopping acquisition and after releasing the buffer. Each failed check invalidates the shot, even if cleanup later reports OFF. The first error is retained separately from shutdown errors. See `incomplete.json` for the operation, last verified position and `laser_steps` in milliseconds for the last SDK request. For interrupted Auto Focus and fixed-height scans, `scan_error` and `shutdown_error` preserve both failures. `illumination.off_history` groups enable readings by OFF command. An ON reading after OFF keeps the station locked even when the retry reports OFF. When the initial readback is ON and the retry returns OFF, the controller displays the recorded timings relative to the first accepted OFF command. The total includes later checks during preset and timing restoration. These timestamps indicate when the SDK calls returned. They cannot establish when optical emission ended. If a validated independent repeat preceded the fault, the controller and the iHub failure message also report its Z and SNR. This local measurement does not mark the Campaign successful or schedule a transfer. The full trace stays in the session record. Keep the beam enclosed and use the hardware shutdown procedure immediately if shutdown is uncertain. Timeouts and other faults still display errors. An interrupted search never authorizes return travel or upload. Its best coarse candidate is provisional until refinement and a repeat succeed. The enable bit reports the module setting. A spectrum or a power measurement is needed to assess the optical signal. A saved dark frame alone cannot establish emission. After a fault, follow the lab shutdown procedure. Resolve the fault on site and complete **Verify OFF** if shown, or **Check USB**, before considering further motion.

## How autofocus and saving work

**Auto Focus** scans through the displayed last target, then measures 11 positions between the two neighbors of the strongest eligible coarse point. Line and grid scans instead measure five coarse and five fine positions per XY point around a reviewed center. Each uses one independent repeat at the best measured fine Z. No search increases power or extends the approved range.

**Frame scoring.** The `multi_metric_v1` algorithm subtracts the dark frame, estimates noise from first differences and evaluates local peaks over 250–2400 cm⁻¹. It estimates a sloping baseline from both sides of each candidate and requires support from adjacent pixels. It integrates up to five separated bands using their actual shift spacing. The displayed 0–100 score weights peak prominence (40%), peak signal-to-noise ratio (30%) and integrated area (30%). Each quantity x is scaled as x / (x + k), with k set to 600 counts, 16 and 12,000 counts·cm⁻¹ respectively. These initial settings require validation for this instrument. Scores are relative quality measures, not probabilities.

**Candidate selection.** The coarse maximum must be interior. Fine selection requires a measured position on both sides of the candidate. A candidate needs SNR ≥6. Coarse selection, line scans and grid scans retain their original contrast checks. Auto Focus uses either of two fine selection rules.

- **Contrast.** Prominence exceeds both endpoints by at least 5% of the candidate prominence and three times the candidate noise. One adjacent spectrum must have at least 25% of its prominence and spectral similarity ≥0.50.
- **Neighbors.** Both immediate neighbors must retain at least half the prominence and match the candidate spectrum with similarity ≥0.70. At least one must reach SNR 6. An interior maximum with this support goes directly to an independent repeat. The drops in prominence to the two endpoints are recorded for review only. This rule takes priority when both rules apply. These thresholds are provisional and require validation across samples.

**Fine edge.** A unique highest score at a fine endpoint can use the next distinct coarse position outside the fine window and the adjacent fine position inside it. The coarse reading at the same nominal Z cannot count as a neighbor. Both flanking spectra must be detected, score lower and meet the neighbors rule. The repeat uses the original endpoint target. There is no extrapolation, extra sweep or repeat at an unbracketed search limit.

**Independent repeat.** The selected fine peak must match the coarse spectrum and retain at least 60% of the coarse prominence. One fresh spectrum at the selected Z must reach SNR 6, reproduce the fine pattern (cosine similarity ≥0.70 within 8 cm⁻¹) and retain at least 60% of the larger coarse or fine prominence. The smaller and larger fine and repeat prominences must have a ratio of at least 0.60. For the neighbors rule, the station checks coarse-to-fine agreement after the repeat and also requires the repeat to match the coarse spectrum with similarity ≥0.50. This identifies a reproducible measured position. A broad response can span several equally useful positions. The final score combines 80% of the lower fine or repeat score with 20% spectral repeatability (similarity times this ratio, scaled to 100).

With clean shutdown, insufficient spectral evidence produces **Focus unconfirmed**. The station keeps the local data and records the reason in `incomplete.json` without an automatic return or upload. Inspect the position before any further motion. A rejected repeat is saved separately in `rejected_repeat.json`. The `fine_selection` field records the rule and neighbor measurements when a candidate advances to the repeat.

**After the search.** Auto Focus verifies shutdown and leaves Z at the confirmed repeat position. Fixed-height grid and line scans issue only XY moves. Only separate per-point autofocus runs use the clearance Z in Scan Setup. A first sample at zero uses the original Home position. A fine sweep approaching the lower boundary starts at least 35 counts above zero. A weak or ambiguous response, position drift, saturation or fault stops acquisition. Inspect the station before further motion.

When a complete coarse or fine sweep ends without a supported focus, Auto Focus uses the planned shutdown checks and records the unconfirmed result. Stop requests and acquisition faults still trigger immediate shutdown.

The station saves each valid frame before the next move. A scan takes one snapshot of its calibration. The dark record includes the complete shift axis. Each light record carries the applied offset. Display, exported peaks and CSV use the corrected scale. Autofocus retains the same detector pixels, intervals and thresholds on the nominal scale, so a wavenumber correction cannot move the selected focus.

| File in a live session | Contents |
| --- | --- |
| `dark.json` | Scan dark frame, detector metadata and the 2,048-point shift axis |
| `focus_*.json` | Coarse and fine spectra, scores, noise estimates and measured coordinates |
| `point_*.json` | Independent measurements at the chosen focus with confirmation metrics |
| `illumination.json` | Local Auto Focus SDK timing, preset and shutdown evidence after a clean stream closure. Completed searches include this record in `completion.json`. SDK readback does not measure optical output. |
| `z_search.csv` | Auto Focus trace with measured Z, power preset, integration time, score, prominence, SNR, area and repeat checks |
| `rejected_repeat.json` | Local diagnostic frame when the final spectrum fails confirmation |
| `spectra.csv` | Positions, shifts, raw counts and dark-subtracted counts for each final point |
| `completion.json` | Completed scan and plan after the hardware has been released |
| `incomplete.json` | Reason for a stopped or failed scan when the station could write the record |
| `globus_folder_receipt.json` | Local submission and task identifiers for transfer recovery |

## Globus transfer and recovery

Run **02 Globus Transfer** in iHub or select **Globus Transfer** on the controller. Keep Docker Desktop and Globus Connect Personal running. No USB connection is needed.

Raman uses the existing PCL Globus CLI authorization in Docker volume `pcl-jw-chat_jw_cli`. A noninteractive helper runs as `ihub` from the pinned local PCL image for each request. Only the CLI volume is mounted, with write access for normal CLI refresh. No token is exported to Windows, iHub or measurement folders. Authorized users of this station can submit transfers under the shared PCL identity. Keep broker and desktop access restricted.

If PCL needs a fresh login or VT ARC consent, renew it through PCL, then select **Check Globus**. Raman never opens a separate sign-in page or logs PCL out. If the pinned image is removed, verify the installed PCL transfer container and update `pcl_image_id` in `Portable_Raman_Config/globus.local.json` with the full image ID from `docker inspect --format "{{.Image}}" pcl-globus-transfer`.

- Leave `session_id` blank to view recent results in iHub and choose a session on the instrument PC. Select a row and click **Upload folder**, **Check task** or **Retry Upload**. Opening the list sends no files. `EMPTY` means no eligible results were found.
- To submit directly, close the picker, enter the exact `raman_YYYYMMDD_HHMMSS_xxxxxxxx` session ID in the node and run it. The node waits for verification or reports a failure or timeout. The broker cannot specify a source path or override the destination. Keep this capability restricted to authorized operators.
- `QUEUED` means the station accepted the job. `ACTIVE` means Globus is still working. Only `SUCCEEDED` confirms delivery. Review the task ID and path in the controller or run the node again with the same ID. A successful receipt prevents a duplicate upload.
- Manual sessions are opt-in. After a clean shutdown, a manual upload includes only the saved `single_*.json` spectra for the selected session. Monitor previews and shutdown logs stay local. Interrupted runs and searches without confirmed focus are excluded.

Automatic transfers and the picker require a completed measurement. An explicitly requested export of a real `FOCUS_UNCONFIRMED` result after verified shutdown uses a separate `_FOCUS_UNCONFIRMED/` folder and `globus_unconfirmed_folder_receipt.json`. It preserves the original status.

Auto Focus alone, desktop scans and saved Single Scans stay local by default. A linked or explicitly requested transfer sends the original measurement files to **VT ARC Projects** at `/pcl_photonics/Portable-Raman/<session_id>/` in one task. This includes dark, focus and point spectra, CSV, completion, Z Home and illumination records when present. Credentials, locks and transfer receipts stay local. After task success the station checks the folder listing and file sizes before removing temporary staging copies. A **ZIP ONLY** row represents a previous archive. Choose **Upload folder** to send it again as a folder and retain the ZIP.

If the station reports `UPLOAD_PENDING`, `ACTIVE` or `FAILED`, keep the session, staged files and receipt intact. Check Globus Connect Personal, PCL CLI authorization, available space and permissions. Open **Globus Transfer** and select the original session. The station checks the existing task or reuses its submission identifier if the previous response was lost. It avoids overwriting an existing destination folder. If a failed task left a partial folder, inspect it and rename it to preserve it before retrying. Use the task ID in [Globus Activity](https://app.globus.org/activity) to investigate. You can recover an upload without repeating the scan.

## Workstation layout and maintenance

Update the installed controller in place under `D:\Portable Raman\iHub_Raman`. Keep one current version and use Git history for earlier revisions. Do not create ZIP backups or dated copies of the code.

Windows manages the installed USB drivers on **C:**. The controller uses its own 64-bit CPython 3.14.9 runtime, virtual environment and package lock on **D:**. The station does not import the EBL Python environment or read its transfer and broker configuration. Docker Desktop manages its own images and the `portable-raman-broker-data` volume.

| Location | Purpose |
| --- | --- |
| `D:\Portable Raman\Portable_Raman_Environment\` | Dedicated interpreter in Runtime, virtual environment in Scripts and pinned requirements.lock.txt |
| `D:\Portable Raman\Portable_Raman_Config\` | Private devices.local.json, ihub.local.json and globus.local.json |
| `D:\Portable Raman\Portable_Raman_Docker\` | RabbitMQ and orchestrator Compose project, restricted .env and startup script |
| `D:\Portable Raman\Portable_Raman_UI\` | Project-specific web image, build checks, Compose file and Nginx route |
| `D:\Portable Raman\iHub_Raman\` | Controller, launch scripts and supporting libraries |
| `D:\Portable Raman\iHub_Raman\vendor\` | Installed instrument libraries and driver packages |
| `D:\Portable Raman\Portable_Raman_Paper\` | Instrument manuals and project literature |
| `D:\Portable Raman\sessions\` | Session folders and four legacy reference files for R6G and methylene blue |
| `D:\Portable Raman\sessions\raman_<date>_<time>_<id>\` | One live scan |
| `D:\Portable Raman\sessions\simulation\` | Historical software-only runs |
| `D:\Portable Raman\sessions\dark_frames\` | Standalone dark captures |
| `D:\PCL\PCL_Data\` | Temporary measurement files at the root of the Globus source folder |
| `D:\Portable Raman\iHub_Raman\portable_Raman_campaigns\` | Example workflow templates for the dedicated broker |

### USB diagnostics

| Instrument | Device ID in devices.local.json | Windows device and USB ID |
| --- | --- | --- |
| Hamamatsu C15471, firmware 1.03 | spectrometer | Hamamatsu Widerange-RAMAN1 / WinUSB, `0661:294C` |
| KDC101 X | axes.X | APT USB Device, `0403:FAF0` |
| KDC101 Y | axes.Y | APT USB Device, `0403:FAF0` |
| KDC101 Z | axes.Z | APT USB Device, `0403:FAF0` |

Run **01_Check_USB.cmd** while the controller is closed to save a standalone report in `usb_check.json`. Check power, data cables, the USB hub and competing software first. If Device Manager reports a failed driver installation, run **03_Repair_USB.cmd** and verify the administrator prompt. The repair script checks matching USB IDs, package hashes and catalog signatures. Review `driver-results.txt` if repair fails. The controllers use FTDI D2XX through the signed APT USB driver. No COM port selection is needed. The loose Kinesis INF in the old archive targets different IDs.

Windows PowerShell 5.1 hosts the managed Hamamatsu DLL. The x64 Kinesis libraries control motion. The local INTERSECT service `vtech.pcl.raman.station.portable-raman` exposes `open_controller`, `calibration`, `auto_focus`, `line_scan` and `grid_scan` to iHub. The separate service `vtech.pcl.raman.station.raman-globus-transfer` exposes `globus_transfer`. Full spectra stay in the session files. Normal startup uses the installed libraries. To reinstall missing vendor files with `prepare.py`, supply a separately obtained authorized archive using `--archive`.

The supplied campaigns use example registration IDs. After a service registration change, export a campaign containing one fresh `Portable_Raman` node and one `Globus_Transfer` node, drag the `.icmp` file onto **04_Bind_Campaigns.cmd**, then import the desired files into the same project's **Project Files**. A seed with all five Portable Raman endpoints generates 00–05. Earlier seeds still generate 00–03.

## Reference workstation observations

On December 23, 2026, five consecutive Z searches on the same setup produced their highest recorded scores between 1.984 and 2.064 mm. These positions describe the observed signal maxima for this setup. They do not establish a unique focus, a calibrated uncertainty or a default Z for another sample.

The last run homed Z with X and Y fixed at zero, acquired a dark reference and recorded 64 coarse frames at Low with 100 ms integration. The highest score was at 2.064 mm with SNR 5.74. With a minimum SNR of 6, the controller reported `FOCUS_UNCONFIRMED`. It saved the data locally and stopped near 2.499 mm without a return move or transfer.

The SDK recorded a single enable and one OFF command. The enable bit read zero 17, 37 and 57 ms after that command. An earlier run needed a second OFF request. The latest run ended before the fine sweep and did not test shutdown at the independent repeat. It also did not test the manual presets or measure optical power independently.

An earlier supervised Z search completed Home and saved 108 coarse frames before cancellation. Offline analysis of those frames found no detection above threshold with the earlier focus algorithms. The search did not confirm focus. Manual sessions at Low and High recorded an initial ON readback after an OFF request, followed by disabled readbacks after a second OFF request. A subsequent Low session recorded two disabled readbacks without a fault. The earlier discrepancy remains unexplained. These records do not verify optical power, successful live autofocus or an end-to-end transfer.

On December 23, 2026, **Home XYZ** completed the full X, Y, Z sequence on the reference workstation. Each controller reported `Homed`. Final encoder readings were −1 count on X and 0 counts on Y and Z. All three axes were stationary with their reference switches clear.
