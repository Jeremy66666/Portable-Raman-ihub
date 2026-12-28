# Portable-Raman-ihub

The Windows controller operates a Hamamatsu C15471 Raman spectrometer and three Thorlabs KDC101 stages. INTERSECT iHub can show the controller, open Auto Focus settings, request a Globus transfer of saved results to VT ARC and [run local PCA-SVM, CNN or Transformer inference](Portable%20Raman/Machine_Learning/README.md) on completed measurements.

**On the configured workstation**, double-click [Start Portable Raman.cmd](Portable%20Raman/Start%20Portable%20Raman.cmd). The launcher opens iHub and keeps the Windows station in the background. In **Project Files**, double-click a campaign and click **Run campaign** once. Opening the focus settings leaves USB idle.

- **00 Open Raman Controller** (`open_controller`) shows or restores the main window. Closing an idle, fault-free window hides it and leaves the service online. The controller's **Auto Focus** button checks USB before opening the settings.
- **01 Auto Focus** (`auto_focus`) opens the same settings directly. After verifying shutdown at the instrument, select **Check USB** in the dialog. Enter the [search settings](Portable%20Raman/iHub_Raman/README.md#auto-focus-with-fixed-x-and-y), select **Review live search...** and verify the plan under the lab SOP. Only then select **SOP verified · Start Auto Focus** with the reviewed preset and integration in the controller footer.
- **02 Globus Transfer** (`globus_transfer`) opens the [measurement picker](Portable%20Raman/iHub_Raman/README.md#globus-transfer-and-recovery) when idle. With an exact `session_id`, it starts or resumes that transfer and waits for verification.
- **03 Auto Focus and Transfer** connects **Auto Focus → Globus Transfer → Text**. Leave the inputs blank. After focus confirmation, SDK shutdown checks and local saving, the next node transfers that session's files to `/pcl_photonics/Portable-Raman/<session_id>/` on VT ARC. Auto Focus on its own and scans started from the controller save locally only.
- **04 Line** and **05 Grid** add [optional silicon calibration and a scan at the confirmed focus](Portable%20Raman/iHub_Raman/README.md#scan-after-auto-focus). The two templates calibrate a separate reference first. For one silicon plane, connect **Auto Focus → Calibration → Line or Grid Scan** instead. Choose power, integration, signed spacing and point counts locally. A line supports 1–100 points along X or Y. A grid supports 2–100 points per axis and up to 400 points in total. Connect Globus Transfer after the scan to deliver its completed folder. Enter an optional **Scan name** to name the saved folder. A blank name keeps automatic naming.
- **[06 Raman Pure Model Comparison](Portable%20Raman/iHub_Raman/portable_Raman_campaigns/06%20Raman%20Pure%20Model%20Comparison.icmp)** compares PCA-SVM, CNN and Transformer on calibrated High 300 ms scans of R6G, methylene blue or DI water. Replace `@reference` with a scan folder name for a new measurement. The default replays training data. [Model files and setup](Portable%20Raman/Machine_Learning/README.md) are local to the workstation.
- **[07 Raman Training Pipeline](Portable%20Raman/Machine_Learning/README.md)** reviews the V2.2 and pure-sample baseline runs, analyzes up to three scans or fits a separate V2.2 candidate. The portable template requires local binding.
- **[Raman Intelligence Lab](Portable%20Raman/Raman_Intelligence_Lab/README.md)** includes the Windows lab and the [read-only web viewer](Portable%20Raman/Raman_Intelligence_Lab/hosted/). Measurements, fitted models and login credentials are excluded.
- **[07 Raman Model Comparison](Portable%20Raman/iHub_Raman/NEURAL_V2.md)** is an older three-node template. Its individual model calls now use the same pure-sample classifiers as 06.
- **[08 Raman Preprocessing and QC](Portable%20Raman/iHub_Raman/PREPROCESS_08.md)** displays raw and normalized spectra and writes a local HTML report and CSV exports for all points.
- **[Raman ML Analysis](Portable%20Raman/Raman_Notebook/README.md)** runs the earlier four-model baseline comparison in an optional iHub Jupyter kernel. The notebook reads a synchronized snapshot.

**Auto Focus** stays active through local review and acquisition. Use the local controller to start and monitor runs and request **Stop**. For a successful linked run, **Text → Preview** shows the confirmed Z, **Globus SUCCEEDED**, the destination and the task ID. Opening the standalone transfer picker sends no files.

**To close the station**, save your campaign, finish active tasks and verify laser shutdown at the instrument. Double-click [Stop Portable Raman.cmd](Portable%20Raman/Stop%20Portable%20Raman.cmd). The controller must be idle. The script stops only the Portable Raman project UI, orchestrator and broker. Shared iHub services, EBL, Docker Desktop and Globus stay running.

**Auto Focus** keeps X and Y fixed, homes Z and takes a dark reference. Choose Low, Medium or High and set the per-frame integration alongside the Z range. The chosen preset remains on throughout the approved search, including motion. A qualifying coarse peak leads to a fine sweep and a supported fine candidate requires an independent repeat. After a successful repeat and SDK shutdown, Z stays at the confirmed focus. If the evidence is insufficient, the station reports **Focus unconfirmed**, saves the data locally and skips automatic return and upload. **Calibration** uses a separate silicon reference to correct the Raman shift axis. See the [operator guide](Portable%20Raman/iHub_Raman/README.md) for the [selection criteria and shutdown checks](Portable%20Raman/iHub_Raman/README.md#how-autofocus-and-saving-work).

**Arm Laser** runs a local preflight for supervised manual use. **Laser ON** and **Laser OFF** control emission. Use **Monitor** for live spectra or **Single Scan** to save a frame. The toolbar power selector applies to manual control. Auto Focus, 1D and Grid each have their own power and integration settings, initially Low and 100 ms. Fixed-height scans use one continuous laser interval, including XY moves between samples, and save one frame per point. Each run requires local approval of the illuminated path and dose. If a shutdown check fails, follow the lab shutdown procedure. **Verify OFF** checks the device state after local clearance. Software readback alone cannot verify physical shutdown.

[Operator guide](Portable%20Raman/iHub_Raman/README.md) · [Controller source](Portable%20Raman/iHub_Raman/) · [Campaigns](Portable%20Raman/iHub_Raman/portable_Raman_campaigns/) · [Docker services](Portable%20Raman/Portable_Raman_Docker/) · [iHub project UI](Portable%20Raman/Portable_Raman_UI/)

## Check a new checkout

Use 64-bit Windows, Python 3.14 with Tcl/Tk, and PowerShell. These commands check imports, the device configuration reader and the private mapping defaults without starting a scan. The launcher also requires a configured PCL iHub platform and authorized local vendor libraries.

```powershell
git clone https://github.com/Jeremy66666/Portable-Raman-ihub.git
Set-Location -LiteralPath '.\Portable-Raman-ihub\Portable Raman'
py -3.14 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
Set-Location .\iHub_Raman
& ..\.venv\Scripts\python.exe -E -s -B -X utf8 -c "import station, raman.workflow, raman.ihub"
& ..\.venv\Scripts\python.exe -E -s -B -X utf8 -m unittest tests.test_devices -v
```

On a configured workstation, run `"Start Portable Raman.cmd" maintenance` from Command Prompt in `D:\Portable Raman` to show the controller without automatic USB, browser or Globus startup. Use `"Stop Portable Raman.cmd" check` for read-only software status. [verify_ihub.py](Portable%20Raman/iHub_Raman/verify_ihub.py) checks only the service heartbeat and endpoint schema on the broker. Normal iHub startup leaves USB idle. The explicit `"Start Portable Raman.cmd" test` diagnostic checks real devices.

## How the station works

| Component | Responsibility |
| --- | --- |
| [Windows controller](Portable%20Raman/iHub_Raman/station.py) | Owns USB access, displays spectra, checks motion limits and prompts for local approval. |
| [Acquisition workflow](Portable%20Raman/iHub_Raman/raman/workflow.py) | Acquires a dark reference, performs coarse and fine Z searches at each XY point, and records an independent final spectrum. |
| [INTERSECT service](Portable%20Raman/iHub_Raman/raman/ihub.py) | Provides controller, calibration, focus and scan requests through `Portable_Raman`. `Globus_Transfer` and `Machine_Learning` consume saved results. All instrument controls stay on the Windows desktop. |
| [Docker Compose](Portable%20Raman/Portable_Raman_Docker/docker-compose.yml) | Runs the dedicated RabbitMQ broker and campaign orchestrator on the existing iHub network. |
| [Project UI](Portable%20Raman/Portable_Raman_UI/README.md) | Limits the Launcher and Campaign instrument list to Portable Raman in the designated project. The server and broker enforce access permissions. |
| [Globus transfer](Portable%20Raman/iHub_Raman/raman/transfer.py) | Sends the selected measurement files to a session folder under `/pcl_photonics/Portable-Raman/` and verifies delivery. Simulations stay local. |

The desktop runs on Windows so the vendor USB APIs stay on the instrument computer. The web project shares the platform login, database, network and reverse proxy. The project has its own broker, campaign orchestrator and UI service.

## Configure a workstation

The [Portable Raman](Portable%20Raman/) folder mirrors `D:\Portable Raman`, alongside `D:\PCL`. Work in a separate deployment directory and preserve any existing local configuration. Keep private device mappings and credentials out of Git.

1. **Windows environment.** Copy [Portable Raman](Portable%20Raman/) to `D:\Portable Raman`. Keep both launchers beside `iHub_Raman`. From that folder, run `py -3.14 -m venv Portable_Raman_Environment` using 64-bit Python, then `.\Portable_Raman_Environment\Scripts\python.exe -m pip install -r requirements.lock.txt`. The scripts resolve paths from their own folder. Recreate the environment at its final location if the installation moves.
2. **Local devices.** Obtain the authorized instrument archive and drivers separately. Review [prepare.py](Portable%20Raman/iHub_Raman/prepare.py) for the expected archive layout and checksum checks. The signed Thorlabs APT driver package for the optional repair tool must be supplied separately under `iHub_Raman\vendor\drivers\APT`. Copy [devices.example.json](Portable%20Raman/Portable_Raman_Config/devices.example.json) to `devices.local.json` in the same directory. Verify the spectrometer and each KDC101 by serial number. Optional actuator labels record the physical cable pairing. Leaving the file absent keeps real devices unassigned. Check the Z825B scale, Z Home profile and installed geometry against the [operator guide](Portable%20Raman/iHub_Raman/README.md) before using any motion control.
3. **Messaging.** Follow the [Docker guide](Portable%20Raman/Portable_Raman_Docker/README.md). Configure the local broker and orchestrator registration. Copy [ihub.example.json](Portable%20Raman/Portable_Raman_Config/ihub.example.json) to `ihub.local.json`. Confirm the broker access restrictions before setting `restricted_broker_access_confirmed` to `true`.
4. **Project routing.** The public templates use a placeholder project UUID and example campaign bindings. Check the project path in [start_services.py](Portable%20Raman/iHub_Raman/raman/start_services.py) and verify the broker and service IDs in [hub_health.py](Portable%20Raman/iHub_Raman/raman/hub_health.py). Their defaults are 2 and 16. Follow the [project UI guide](Portable%20Raman/Portable_Raman_UI/README.md) to substitute the site's project UUID, build the matching UI image and check the scoped Nginx route. Review the platform paths and Compose ownership checks in [start_services.py](Portable%20Raman/iHub_Raman/raman/start_services.py).
5. **Campaigns.** Register the service, then export a campaign containing one fresh `Portable_Raman` task and one `Globus_Transfer` task. Drop the exported file onto `04_Bind_Campaigns.cmd` and import the desired templates into the private project. The full registration generates 00–05. Check for local edits before replacing older templates. Leave the transfer session ID blank for linked runs.
6. **Transfers.** Configure Globus Connect Personal and the staging folder `D:\PCL\PCL_Data`. Copy [globus.example.json](Portable%20Raman/Portable_Raman_Config/globus.example.json) to `globus.local.json`. Set the local collection ID and the trusted PCL image ID from `docker inspect --format "{{.Image}}" pcl-globus-transfer`. The station uses the existing PCL CLI volume `pcl-jw-chat_jw_cli`. Restrict access to operators authorized to use that shared identity. Select **Check Globus** to verify access. See [transfer and recovery](Portable%20Raman/iHub_Raman/README.md#globus-transfer-and-recovery) for details.

## Before live operation

**Home and Manual Move control physical stages.** A live run moves hardware and emits laser light. Only trained operators should use the live controls. Follow the [operator guide](Portable%20Raman/iHub_Raman/README.md) and local lab procedure. Verify the installed stage models, scale, direction, clearance, limits and laser safeguards before motion or exposure. Approve and start Auto Focus, grid and line scans at the instrument.

The installed station passed a maintenance start, broker status query, shutdown, cold restart and repeated shutdown without accessing USB. Earlier workstation checks covered USB detection, broker connectivity, the desktop display and offline processing of saved measurements.

**Globus restart check, December 23, 2026.** After restarting the Raman controller, broker, orchestrator and UI, **Check Globus** verified both collection paths using the existing PCL login. The deployed transfer code sent a 77-byte diagnostic file to the VT ARC `Portable-Raman/_checks/` folder without a sign-in prompt. Globus reported one file transferred, zero skipped and checksum verification enabled. The remote filename and size matched. This check did not restart Windows or run a new acquisition.

**Home XYZ** passed a full hardware test on December 23, 2026. All three axes reported `Homed` and settled within one encoder count of zero with their reference switches clear.

**Auto Focus hardware check, December 23, 2026.** With X and Y fixed, the station homed Z and acquired 64 coarse spectra over a requested 0–2.5 mm interval. The strongest response at 2.064 mm reached an SNR of 5.74, below the threshold of 6. The run ended with `FOCUS_UNCONFIRMED`. The SDK recorded one Low enable and three disabled readings after one OFF request. This run did not exercise fine selection, the independent repeat, shutdown at the final repeat or manual laser operation. Optical output was not measured independently. See the [workstation observations](Portable%20Raman/iHub_Raman/README.md#reference-workstation-observations).

## Earlier Qt and model workflow

The [previous Qt guide](README-Qt.md), [INTERSECT bridge](intersect_bridge/README.md), motor sources and model artifacts remain available at their original paths. The new controller runs independently of the Qt build and PCA-SVM models. The original copy manifest and dependency snapshots describe [the earlier source snapshot](https://github.com/Jeremy66666/Portable-Raman-ihub/tree/9ea4e081f64b9d21afea3afc0a82909de5d442cd). See [third-party origins](THIRD_PARTY_ORIGINS.json) and the licenses in [third_party](third_party/).
