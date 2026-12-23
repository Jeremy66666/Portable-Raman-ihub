# Portable Raman with iHub

See the [installation guide](../../README.md) before using this guide. The example URLs use a placeholder project ID.

Double-click `D:\Portable Raman\Start Portable Raman.cmd` on the instrument computer. The Start and Stop scripts are in the same folder. The **Laser + RamanAutofocus Controller** window runs the Hamamatsu C15471 and three Thorlabs KDC101 controllers over USB. Use its toolbar for local scans or select **Open iHub** to open the private [portable_Raman project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001). Select **Project Files** to find the Raman campaigns. No Qt, Qt Creator or Visual Studio installation is needed.

The Windows controller owns the USB devices. The [portable_Raman project](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001) uses **Portable Raman Broker** (ID 2). **iHub broker · Connected** indicates the Windows service has connected to its dedicated RabbitMQ endpoint at `127.0.0.1:5673`. The project has its own campaign orchestrator. Bind the example campaigns to your local service and use the copies in the dedicated project. Only local confirmation can arm a live scan.

The Launcher lists one instrument, **Portable_Raman**. In a Campaign task group select **+ → PORTABLE RAMAN → Portable_Raman** for `get_status`, `start_scan` and `stop_scan`. The retired `simulate` entry rejects old calls and cannot start a physical run. File inputs and renderers remain available. Refresh any tabs that were open during migration. The project-specific menu is a display filter. The site login, database, Docker network and iHub server are still shared.

A live scan moves the stages and switches on an invisible 785 nm laser. The [Hamamatsu C15471 data sheet](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf) identifies the module as Class 3B and explains the need for external safety measures. A trained operator must verify the enclosure, interlocks, laser protection, clearance and emergency stop under the lab procedure before a live run. Stay at the instrument. Software readback alone cannot establish that the beam is off.

## Start and check the station

1. Verify physical shutdown at the instrument and close Raman Spectrum Viewer, the old Qt controller, SampleApl, Kinesis and any other application holding the instruments. The launcher waits up to 45 seconds for the Viewer to exit. It never forces another application to close.
2. Double-click **Start Portable Raman.cmd**. The launcher checks Docker Desktop, the three dedicated Raman containers, the shared iHub prerequisites and the project route. It resumes stopped dependencies and checks Globus Connect Personal in the background. It checks the iHub consumer on the dedicated queue and restores a missing subscription only after matching the Portable Raman project and broker. The project opens in your browser after the station reports a fresh USB check and iHub receives a recent heartbeat. Leave the controller open. A repeat launch or **Open iHub** from an idle controller requests a fresh check from the same window. During a job, local approval or laser fault, **Open iHub** opens the project for monitoring without a new USB check. A job, dialog, approval or unresolved shutdown can block the check. Startup checks USB without homing, moving, enabling the laser or uploading. **Check USB** refreshes the readings. A successful USB check establishes communication only.
3. Use **01 Raman Status** to check the live station. The desktop has no simulation controls. The legacy **02 Raman Simulation** campaign is disabled at the service. `verify_ihub.py` requests status only.
4. Select **Globus Login** and complete browser authorization. The station checks access to the source directory and the ARC destination or its parent. Only a transfer can confirm write access. Login lasts for this process and may expire.

### Startup checks

- **ONLINE** describes the iHub connection. The desktop sends status every 60 seconds. If an old tab shows **STALE**, run the launcher and refresh that tab after startup. The launcher checks the local iHub session, dedicated queue and service heartbeat. It never changes the shared broker or restarts EBL.
- **USB 4/4** means the expected spectrometer and all three axes responded. The launcher also checks the SDK OFF readback and stationary axes. **Not homed** is separate from USB connectivity. Startup never homes an axis.
- If the Viewer has just closed, the check retries a denied initialization up to twice. If access still fails, verify shutdown on site, close the other instrument software and rerun the launcher. For a shutdown fault, follow the existing **Verify OFF** procedure at the instrument. Automatic startup cannot clear a fault.
- The local installation uses broker 2 and service 16. If these registrations change, verify the project before updating `raman/hub_health.py`. The launcher uses a temporary local session and does not store or reuse browser cookies.

### Stop the station

Double-click **Stop Portable Raman.cmd** next to **Start Portable Raman.cmd** in `D:\Portable Raman`. Finish pending work and verify physical shutdown at the instrument first. The script requests a normal exit from the local controller. An active job, outstanding approval, open dialog or unresolved laser fault blocks automatic closure. The script never requests laser emission, movement or cancellation. It does not measure optical output or disconnect instrument power.

The script stops only the dedicated project UI, campaign orchestrator and broker. Save work in iHub first. In-memory campaign state is lost when the orchestrator exits. The broker volume, shared iHub platform, EBL, Docker Desktop, browser and Globus Connect Personal stay in place. An existing browser tab can be refreshed after the next start.

From a command prompt in this folder, use `"Stop Portable Raman.cmd" check` to inspect software status. Use `"Start Portable Raman.cmd" maintenance` to launch the real services and controller without opening USB devices, Globus or a browser on startup. These commands do not confirm the current physical state of the instrument.

### Startup options

- **Portable Raman** runs independently of the PCL launcher. It does not invoke the EBL or JEOL startup scripts, recreate running containers or reset Docker Desktop. Docker may restart other containers according to their own restart policies.
- If Docker is unavailable, open `D:\Portable Raman\iHub_Raman\02_Start_Raman_iHub.cmd` for the controller alone. Keep its console open. The controller retries the broker connection. Run `D:\Portable Raman\Portable_Raman_Docker\Start_Services.cmd` to check just the three Portable Raman containers.
- Run `"D:\Portable Raman\Start Portable Raman.cmd" test` from Command Prompt to launch without a browser or a pause on error. This mode checks the real USB devices and iHub connection even when reusing an idle controller. For maintenance, `station.py --wait-for-usb` starts the UI and broker service without opening devices.
- Use **Stop** on the first toolbar to request cancellation. Open **Manual Move** to check individual axis states. The footer and log show faults. Only the Raman spectrum trace is blue. The autofocus curve and dark reference are shown in grayscale. Windows controls the appearance of system dialogs.

### Manual laser control

**Power** applies to manual operation started with **Monitor** or **Laser ON** at the current position. Selecting a preset sends no USB command. The selector starts at Low, locks while the session runs and returns to Low after cancellation or completion. **Auto Focus**, grid, line and iHub scans always use Low.

| Preset | SDK code | Typical output | Specified range at 25 °C |
| --- | ---: | ---: | ---: |
| Low | 1 | 5 mW | 4.25–5.75 mW |
| Medium | 2 | 25 mW | 21.25–28.75 mW |
| High | 3 | 50 mW | 42.5–57.5 mW |

These are [C15471 specifications, page 2](https://www.hamamatsu.com/content/dam/hamamatsu-photonics/sites/documents/99_SALES_LIBRARY/ssd/c15471_kacc1297e.pdf#page=2). Actual power at the sample requires independent measurement. The SDK numbers follow the Hamamatsu DLL specification, pages 62–65. The original Qt application called the middle setting Medium.

Only a trained local operator may authorize emission. Resolve any inconsistent indicator or other fault before use. Verify the sample, enclosure, reflection containment, interlocks, protection and independent hardware shutdown for the chosen power. Keep the optical path enclosed throughout. A driver hang, lost USB connection or terminated process can prevent software shutdown. Use the lab's hardware emergency procedure immediately if shutdown is uncertain.

1. After **Check USB**, verify that all three axes are homed and clear of hardware limits. The manual controls never start any movement. If a reference is missing, verify shutdown and clearance before homing separately.
2. Select the lowest suitable **Power** and set **Integration** in whole milliseconds from 100 to 10,000. The default is 100 ms. The detector cycle adds 100 ms. Changing integration does not limit laser-on time. Repeat **Capture Dark** at the same integration if you need a dark measurement. The manual control saves a raw single spectrum. Calibration and automatic acquisition retain their original timings.
3. Choose **Monitor** or **Laser ON** while idle. The station checks positions with the laser disabled and shows a 60-second review below the toolbar. The external wheels default to 0–25 mm per axis, narrowed by any tighter controller bounds. Use **Edit limits** to reduce the window for the current setup. The software monitors this range independently of Scan Setup and cannot physically stop the wheels. Verify the current position, permitted volume and safety conditions before approving each session. An out-of-range reading, missing reference or active switch blocks startup.
4. Only after the safety review, confirm **Laser ON + Monitor** for continuous emission and live, unsaved spectra. Wait for **LASER ENABLED** before any approved wheel movement. **End + OFF** requests shutdown. The separate **Laser ON** workflow starts without preview. In that workflow **Monitor** toggles preview only and the laser stays enabled until shutdown.
5. **Single Scan** requests a fresh 2,048-pixel spectrum. Let all axes settle first. The station discards a single frame if movement is detected. Wait for the save message. Raw counts, shift axis, calibration, integration, observed XYZ positions and preset are stored under `sessions/laser_checks/<session_id>/single_######.json`. There is no averaging or repeat count.
6. **Laser OFF**, **Stop** or **Esc** requests shutdown. Minimizing or closing the window also requests shutdown. Verify physical shutdown at the instrument. The driver checks OFF twice and restores the default settings on clean shutdown. There is no automatic restart.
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
2. Select **Check USB**, then **Calibration...** and **Capture Reference...**. Review the local confirmation. This requests one dark frame and one Low light frame at the current position, with the existing 100 ms integration. It never homes an axis, searches for focus, retries or uploads. **Stop** or **Esc** requests cancellation. Verify physical shutdown on site. If shutdown is uncertain, follow the lab emergency procedure immediately.
3. Alternatively, select **Calibration...** and **Viewer CSV...** to review a dark-subtracted silicon export from Hamamatsu RamanSpectrumViewer. This reads a file without accessing USB. The station averages the recorded frames, checks the wavelength table and reports the measurement date. Only a reference acquired today, in local time, is eligible for a new correction. Older files are for inspection. The Viewer CSV does not prove the serial number or rule out hidden clipping. Confirm the instrument, sample, exposure and source data before applying.
4. Review the peak position, effective excitation wavelength and total offset. **Use Lorentzian fitting** is selected initially. Clear it to use the maximum measured pixel. The target is 520.6 cm⁻¹. A weak, ambiguous, unresolved or saturated reference cannot be applied. A failed check or closing the dialog keeps the previous settings.
5. Choose **Apply...** and confirm the reference to save it for subsequent acquisitions. Check an independent reference spectrum before relying on corrected peak positions. **Reset to 785 nm** clears the correction for this instrument. Neither button changes a hardware setting or overwrites previously recorded spectra.

The calculation follows the RamanSpectrumViewer instruction manual, sections 8-1 and 8-4. The starting table matches the 2,048 pixel positions of the station's original 785 nm exports. With wavelengths in nm, the shift is `10^7 (1 / source - 1 / pixel_wavelength)`. The new total offset is the previous reference-axis offset plus `520.6 - measured_peak`. The saved effective wavelength is `10^7 / (10^7 / 785 + total_offset)`. This is a numerical correction, not an independent laser wavelength measurement. The station applies the total offset once to the nominal scale.

The reference checks are local quality criteria. They include a 460–580 cm⁻¹ nominal window, signal-to-noise ratio of at least 12, a resolved width of 4–22 cm⁻¹ and R² of at least 0.90 for Lorentzian calibration. They require validation on the installed instrument. Passing these checks alone cannot identify the reference material.

Settings are stored by instrument serial number in `Portable_Raman_Config/calibration.json` with UTC time, method, source, measured peak, offset and effective wavelength. A self-contained local reference is saved in `sessions/calibration/<session_id>/reference.json`. A running or armed scan locks calibration changes. Only the local controller provides calibration controls.

### Reviewing spectra

The plot starts at 200–2500 cm⁻¹. **Full range** shows all detector pixels, including those outside the specified band. **Dark Subtraction** is initially on for paired frames. It uses the matching dark from the same acquisition and retains negative values. Viewer exports already corrected for dark are displayed as recorded. The checkbox is unavailable when no reversible pair exists. **Capture Dark** produces a separate diagnostic record.

**Open Spectrum...** accepts a station frame JSON or a RamanSpectrumViewer CSV. Archived data retain their own scale. Keep the session dark file beside the focus and point files for paired review. The station's own multi-point `spectra.csv` is a separate analysis export. Zoom with the wheel. **Analyze Latest** finds local peaks on the visible trace. **Peak Fit...** fits one positive Gaussian or Lorentzian on a linear baseline in the selected interval, with a dashed overlay, center, FWHM, height and R². Adjust the interval to include both sides of one peak. Display controls and peak fitting never change a stored spectrum or the focus score.

### Focus an unknown sample

Leave manual emission off. **Auto Focus** holds X and Y at their measured positions, homes Z and searches for repeatable spectral features. It requires no sample name, target band or initial focus estimate. The station controls each Low exposure. Line and grid scans use the same score at each planned XY location.

Focus means the strongest supported spectral response within the reviewed range. A substrate, window or another layer can dominate the spectrum. This measurement cannot identify a material or prove that the selected layer is the intended one.

**Open Spectrum...** displays a saved frame. **Redraw** refreshes the plot without taking an exposure. **Home** and **Manual Move** always address physical instruments.

## Home and position the stages

**Home XYZ** physically homes X, then Y, then Z, even if a controller already reports zero. Each axis must complete before the next starts. Approve this order only if the full paths are clear, including lateral travel at the current Z. Otherwise use the individual Home buttons after verifying safety. The station checks SDK OFF before and after each axis, waits for completion and stable feedback, and monitors the idle axes. Stop, an unexpected limit, a switch that fails to release, a changed setting or a timeout interrupts the sequence. Verify physical shutdown and position before any further action. No automatic retries.

**Home XYZ reconnect.** When a partial SDK travel range requires reopening the controllers after a completed Home, the station checks all three serial numbers, settings, references, positions and limits again. Only the paired KDC101 `settingsReset (0, 5)` notices in the initial connection queue with a settings reply are accepted. New resets during motion or settling still abort the sequence. Resolve any unexpected motion after Stop on site before approving another Home.

**Physical Home.** Single-axis Home, Home XYZ and the Z Home before Auto Focus use the same Kinesis sequence. The station sends one `CC_Home`, waits for the controller's `Homed (2, 0)` event, allows 500 ms to settle and verifies two stationary readings near zero with clear switches. The controller handles reversal at its reference switch. Clear input samples during the controller's return are provisional until Homed and clear, stationary feedback. If the same reference input asserts again, the station requires the verified controller profile, uninterrupted return status across the clear samples and increasing encoder counts within the original offset from first contact. It records these events as `reference_recontacts`. An opposite input, a contact after Homed or a renewed contact outside this return interrupts the operation. There is no separate switch timer. Stop, the overall operation timeout, stale feedback, faults, unexpected switch contact and abnormal travel still abort the operation. See the [Thorlabs communications protocol](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=77).

On a Home interruption the station immediately requests a stop on each attempted axis. It monitors all three controllers over the full two-second observation period and requires at least three distinct stable readings per axis. Movement after an apparent stop remains an error even if the axis later settles. Suspend operation and have the cause investigated on site. Stationary feedback with a hardware limit still active leaves Home incomplete. Do not retry. Have the stage and switch checked on site. An unconfirmed stop requires immediate on-site attention. If a reference input returns before Homed while the controller reports idle, `idle_recontact` records the last clear and active encoder counts. `stop_feedback.idle_switch_changes` counts switch changes between consecutive valid idle readings within five counts of the same position during stop verification. These observations do not identify the physical cause. See `sessions/diagnostics/<session_id>/home_xyz.json` for the per-axis status flags, encoder counts and timing.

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

1. Close Kinesis and run **Check USB**. Identify each stage by serial number. Check its configured home direction, speed, full travel, sample, objective and cable clearance. Verify the laser is off and the hardware stop is accessible. Decide the safe order on site. Startup and arming do not move the stages. Every approved live autofocus run starts with one Z Home, even if Z already reports homed.
2. On the top toolbar, select **Home X**, **Home Y** or **Home Z**. Review the serial number and confirm one axis. **Home physically seeks the reference and may cross the Min and Max values.** Wait for the selected axis to finish and verify the stage is stationary. The readout can be a few encoder counts away from zero. If feedback fails, check the hardware and run **Check USB** again. Never assume that an interrupted axis reached home. A successful Home refreshes all three axes automatically. You can select the next axis without a separate USB check. If only the reference offset was populated in the SDK cache, the station reopens the controllers for readback and checks the Home result again. It never repeats the motion.
3. Select **Manual Move** to show or hide positions and manual controls. Enter the verified **Min (mm)** and **Max (mm)** for each axis you want to position. These fields are shared with **Scan Setup...** and last for this window only. Both the current position and target must be inside the range. Do not widen the range just to pass a check. See the [Thorlabs controller scaling tables](https://www.thorlabs.com/Software/Motion%20Control/APT_Communications_Protocol.pdf#page=36) for the dependence on the stage model.
4. After homing, use **−X** or **+X** for a single step of **Step (mm)**, initially 0.01 mm. For an absolute position, enter **Target (mm)** and select **Move X**. Y and Z work the same way. Review the requested position and encoder counts before confirming. Verify Z clearance before any lateral move. The controller never retracts another axis for a manual move.
5. **Stop** requests cancellation during homing or motion. Check actual motion at the instrument. If there is any danger, use the hardware stop immediately. The station locks other actions during a command and never retries a failed move automatically. A failed or expired readback requires **Check USB**. The panel reports the last readings when idle and updates during a manual action. It does not poll an idle instrument continuously.

Manual motion is local only. Each action verifies the Raman module's laser-off reading, makes no exposure and uploads no data. Keep the Kinesis application closed so the station can use its bundled Kinesis libraries.

## Auto Focus with fixed X and Y

**Home and scan limits.** The Z controller seeks its reference switch before returning to zero. Its configured offset is 10,366 encoder counts (about 0.300 mm at the nominal scale). A brief negative readout during the controller's Home cycle is possible. The offset does not specify a safe clearance or a scan limit. Verify the entire mechanical path before approving. No negative scan target is allowed.

During both manual and autofocus Home, the station records [Kinesis LimitUpdated (2, 3)](https://msl-equipment.readthedocs.io/en/latest/_api/msl.equipment.resources.thorlabs.kinesis.messages.html) and continues waiting for Homed (2, 0). Stopped (2, 2) or an unexpected move still aborts the run. After Homed it waits 500 ms, checks the stationary axes, reads back the Z limit and Home settings, then waits another 200 ms and checks the axes again. Scanning requires unchanged settings, the Z home reference, clear switches, fresh feedback and unchanged X and Y.

For a fixed-XY search, both stationary Z readings must be within ±5 encoder counts of zero (about ±0.145 µm nominal) and differ by at most 5 counts. This station uses the Qt worker's stability window as a local zero tolerance. It retains the signed readings. A small negative residual permits Home review and laser-off preparation only. The exception ends as soon as Z moves or leaves the window. It never permits a negative target or a light frame at negative Z.

If the SDK first reports a finite travel range with LimitUpdated, that range must include the entire reviewed interval. On this station the Z controller also reported a lower limit of −10,366 counts after Home with the upper limit still unset. The fixed-XY search recognizes this transition only from initially unset limits after the verified reference contact, release, LimitUpdated and Homed events. It checks the original Home settings and locks the reported bounds for the rest of the run. The operator must independently verify the upper stop and collision margin. The software enforces the reviewed Z interval and never treats 2,147,483,647 as usable travel. Other incomplete bounds and later changes stop the run.

On failure, inspect `home_z.feedback` in `incomplete.json` for the completion event, signed readings, controller bounds, contact flags and feedback age. A later idle reading at zero does not resume a failed scan.

Select **Auto Focus** on the main toolbar. X and Y remain locked to the measured encoder positions throughout homing, the search and the return to zero.

1. **Home Z first** applies to every live autofocus run, whether started here or through iHub. Review the full homing path separately. The physical switch can lie beyond the scan limits. A line or grid homes once at the start of the job. **Capture Dark** and manual moves never initiate a Z Home.
2. Run **Check USB**. X and Y must be homed. All axes must be stationary, enabled and clear of active limits. Review the Z settings, initial position, path to the switch, and safe return to zero on site. The search accepts a nonzero starting Z within the reviewed interval. An unreferenced Z reading cannot establish physical clearance. The station requires zero Z backlash compensation for this mode.
3. Enter **First sample** (0 to sample at home) and the **Safe Z stop** verified for this assembly. The stop starts blank. Keep a margin for positioning error and stopping distance. Choose a **Coarse step** of 0.02–0.10 mm. A step wider than the detectable focus region can miss the line. The program fits 4–500 intervals inside the requested range and rounds endpoints inward to encoder counts.
4. **Review live search...** shows the exposure budget before local approval. **Review for iHub...** issues the same type of one-time code as a grid scan. Confirm only at the instrument under the laser SOP. A 0.1–10 mm interval with a 0.04 mm nominal step uses one dark frame and up to 261 LOW frames (249 coarse, 11 fine and one repeat).
5. **Focus curve** shows the selected signal versus Z. The search records the first detection and compares the entire coarse sweep. It refines the strongest interior response between its neighbors, remeasures the best fine position and returns to zero on success. It rejects weak, isolated, flat or edge peaks and never extends the approved range. A failed or cancelled scan may stop away from zero. Inspect the station before any further motion.

The station checks SDK laser disable before and after Home. It records the verified Z home readings and fixed X/Y positions in `home_z.json` and embeds the home record in the run result. A completed search saves `z_search.csv` and `completion.json`. The confirmed Z is stored in `zero_search.confirmed_z_mm`. The return position is separate. Only completed physical scans enter the Globus workflow.

## Plan a centered grid or line scan

1. Use the controls above to position the assembly at the first XY point near the estimated Z focus.
2. Select **Check USB** again. All axes must be homed, enabled, stationary and clear of limits. The approved Z center is retained through the initial Z Home. The Z interval must include zero and the entire approach to the first focus position. If that path is unsafe, do not approve the scan.
3. Open **Scan Setup...** and enter the settings below. For the first supervised trial, use a **1 × 1** grid. Even one XY point requires Z motion and 11 laser exposures. Verify the sample can tolerate repeated exposure.

| Setting | What to enter |
| --- | --- |
| X, Y and Z limits | Verified safe minimum and maximum positions in absolute mm from home. Leave room for backlash and the entire path. The software caps of 0–24 mm for X/Y and 0–20 mm for Z come from the old program. They do not establish safe travel. |
| X and Y point counts | 1–100 per axis, at most 400 XY points total. The first point is the current XY position. |
| DX and DY | Signed steps in mm. Use a magnitude of at least 0.003 mm on an axis with multiple points. The 2D scan reverses direction on alternate rows. |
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
| **Power** | Select Low, Medium or High for local manual operation. |
| **Integration** | Manual measurement and standalone dark frames, 100 to 10,000 ms per frame. |
| **Laser ON / Laser OFF** | Start or end local manual operation with reviewed XYZ limits. Verify physical shutdown separately. |
| **Scans: Low** | Fixed Low preset, 100 ms integration and 200 ms cycle. Each light frame has a separate enable and disable sequence. Command and readout time can extend laser-on time beyond 100 ms. |
| **Pause / Resume** | Appear next to scan progress during Auto Focus, Grid Scan and 1D Scan. Pause waits for the current operation to finish. Resume continues after a local check. |
| **Stop** or **04 Raman Stop Scan** | Request cancellation. Verify actual motion and laser status at the instrument. A submitted Globus transfer continues independently. |
| **Home XYZ** | Home X, then Y, then Z with the laser disabled. Verify the order and full paths first. |
| **Monitor** | From idle, review and start live spectra. End + OFF requests shutdown. In a Laser ON session, toggle preview only. |
| **Single Scan** | Save one fresh stationary spectrum locally without changing Monitor. The laser remains enabled. |
| **Auto Plot** | Follow or freeze the display during automated scans. Manual frames always display. |
| **Redraw** | Redraw the latest available spectrum without taking another exposure. Use the mouse wheel to zoom and double-click to reset. |
| **Capture Dark** | When idle, follow the lab procedure to shield the optical path and confirm capture. Saves a separate laser-off spectrum under `sessions\dark_frames` without moving the stages or uploading. Each scan takes its own dark frame. |
| **Analyze Latest** | Summarize local peaks in the latest spectrum. This does not run a CNN or identify the material. |
| **Open Data** and **Open Spectrum...** | Browse local measurements or load a saved spectrum for review. |

**In an emergency, follow the lab's hardware shutdown procedure immediately.** Do not wait for software when the station is unresponsive, USB communication fails or laser shutdown is uncertain. After an interruption, recheck the hardware and actual positions before planning another scan.

**Laser command diagnostics**

The station verifies the selected preset before enabling the laser and checks it again after enabling. Once a frame is received or the attempt fails, it requests OFF immediately. It checks the enable bit after stopping acquisition and after releasing the buffer. Each failed check invalidates the shot, even if cleanup later reports OFF. The first error is retained separately from shutdown errors. See `incomplete.json` for the operation, last verified position and `laser_steps` in milliseconds for the last SDK request. The enable bit reports the module setting. A spectrum or a power measurement is needed to assess the optical signal. A saved dark frame alone cannot establish emission. After a fault, follow the lab shutdown procedure. Resolve the fault on site and complete **Verify OFF** if shown, or **Check USB**, before considering further motion.

## How autofocus and saving work

**Auto Focus** scans the full approved interval, then measures 11 positions between the two neighbors of the strongest eligible coarse point. Line and grid scans instead measure five coarse and five fine positions per XY point around a reviewed center. Each uses one independent repeat at the best measured fine Z. No search increases power or extends the approved range.

**Frame scoring.** The `multi_metric_v1` algorithm subtracts the dark frame, estimates noise from first differences and evaluates local peaks over 250–2400 cm⁻¹. It estimates a sloping baseline from both sides of each candidate and requires support from adjacent pixels. It integrates up to five separated bands using their actual shift spacing. The displayed 0–100 score weights peak prominence (40%), peak signal-to-noise ratio (30%) and integrated area (30%). Each quantity x is scaled as x / (x + k), with k set to 600 counts, 16 and 12,000 counts·cm⁻¹ respectively. These initial settings require validation for this instrument. Scores are relative quality measures, not probabilities.

**Decision.** An eligible candidate needs a peak SNR of at least 6. Both sweeps must peak inside the interval with a clear rise above the edges. A neighboring fine measurement must support the same features. The fine and coarse peaks must agree in position on the spectral axis and the fine prominence must retain at least 60% of the coarse prominence. The independent repeat must reproduce the peak pattern (cosine similarity ≥0.70 within 8 cm⁻¹) and retain at least 60% of the larger prominence. The smaller and larger fine and repeat prominences must have a ratio of at least 0.60. The final score combines 80% of the lower fine or repeat score with 20% spectral repeatability (similarity times this ratio, scaled to 100). A failed repeat cannot confirm focus.

**After the search.** Success returns Z to zero for Auto Focus or to the approved clearance for a grid or line. A weak or ambiguous response, position drift, saturation or fault stops acquisition. A stopped run can remain away from zero. Inspect the station before taking any further action.

The station saves each valid frame before the next move. A scan takes one snapshot of its calibration. The dark record includes the complete shift axis. Each light record carries the applied offset. Display, exported peaks and CSV use the corrected scale. Autofocus retains the same detector pixels, intervals and thresholds on the nominal scale, so a wavenumber correction cannot move the selected focus.

| File in a live session | Contents |
| --- | --- |
| `dark.json` | Scan dark frame, detector metadata and the 2,048-point shift axis |
| `focus_*.json` | Coarse and fine spectra, scores, noise estimates and measured coordinates |
| `point_*.json` | Independent measurements at the chosen focus with confirmation metrics |
| `z_search.csv` | Auto Focus trace with measured Z, score, prominence, SNR, area and repeat checks |
| `rejected_repeat.json` | Local diagnostic frame when the final spectrum fails confirmation |
| `spectra.csv` | Positions, shifts, raw counts and dark-subtracted counts for each final point |
| `completion.json` | Completed scan and plan after the hardware has been released |
| `incomplete.json` | Reason for a stopped or failed scan when the station could write the record |
| `globus_receipt.json` | Local submission and task identifiers for transfer recovery |

## Globus transfer and recovery

The station automatically packages each completed live scan as a single ZIP and submits it to **VT ARC Projects** at `/pcl_photonics/raman_workflows/<session_id>.zip`. It includes the scan dark frame, focus spectra, final points, CSV and completion record with instrument identifiers and positions. Credentials, transfer receipts, simulations, standalone dark frames and incomplete runs stay local.

If the station reports `UPLOAD_PENDING`, `ACTIVE` or `FAILED`, keep the session, staged ZIP and receipt intact. Check Globus Connect Personal, browser authorization, available space and permissions. Choose **Retry Upload** and select the original live session folder. The station checks the existing task or reuses its submission identifier if the previous response was lost. It avoids overwriting an existing destination file. Use the task ID in [Globus Activity](https://app.globus.org/activity) to investigate. You can recover an upload without repeating the scan.

## Workstation layout and maintenance

Update the installed controller in place under `D:\Portable Raman\iHub_Raman`. Keep one current version and use Git history for earlier revisions. Do not create ZIP backups or dated copies of the code. The transfer service still creates data archives for completed measurements.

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
| `D:\PCL\PCL_Data\` | Staged ZIP files at the root of the Globus source folder |
| `D:\Portable Raman\iHub_Raman\portable_Raman_campaigns\` | Example workflow templates for the dedicated broker |

### USB diagnostics

| Instrument | Device ID in devices.local.json | Windows device and USB ID |
| --- | --- | --- |
| Hamamatsu C15471, firmware 1.03 | spectrometer | Hamamatsu Widerange-RAMAN1 / WinUSB, `0661:294C` |
| KDC101 X | axes.X | APT USB Device, `0403:FAF0` |
| KDC101 Y | axes.Y | APT USB Device, `0403:FAF0` |
| KDC101 Z | axes.Z | APT USB Device, `0403:FAF0` |

Run **01_Check_USB.cmd** while the controller is closed to save a standalone report in `usb_check.json`. Check power, data cables, the USB hub and competing software first. If Device Manager reports a failed driver installation, run **03_Repair_USB.cmd** and verify the administrator prompt. The repair script checks matching USB IDs, package hashes and catalog signatures. Review `driver-results.txt` if repair fails. The controllers use FTDI D2XX through the signed APT USB driver. No COM port selection is needed. The loose Kinesis INF in the old archive targets different IDs.

Windows PowerShell 5.1 hosts the managed Hamamatsu DLL. The x64 Kinesis libraries control motion. The local INTERSECT service `vtech.pcl.raman.station.portable-raman` exchanges commands and status with iHub. Full spectra stay in the session files. Normal startup uses the installed libraries. To reinstall missing vendor files with `prepare.py`, supply a separately obtained authorized archive using `--archive`.

The supplied campaigns use example registration IDs. After a service registration change, export a campaign containing one `Portable_Raman` node with `get_status`, drag the `.icmp` file onto **04_Bind_Campaigns.cmd**, then import the status, start and stop files into the same project's **Project Files**. The remaining template is retired.

## Reference workstation observations

An earlier supervised Z search completed Home and saved 108 coarse frames before cancellation. Offline analysis of those frames found no detection above threshold with the earlier focus algorithms. The search did not confirm focus. Manual sessions at Low and High recorded an initial ON readback after an OFF request, followed by disabled readbacks after a second OFF request. A subsequent Low session recorded two disabled readbacks without a fault. The earlier discrepancy remains unexplained. These records do not verify optical power, successful live autofocus or an end-to-end transfer.

The latest supervised **Home XYZ** check completed X and stopped on Y before Z started. The Y reference input became active again while the controller reported idle. A later manual Home cleared the indication. The cause still needs investigation on site. The updated sequence has not passed a full three-axis retest.
