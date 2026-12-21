# Portable-Raman-ihub

Control a Hamamatsu C15471 Raman spectrometer and three Thorlabs KDC101 stages from a Windows desktop or an INTERSECT iHub campaign. The station focuses at each XY point, saves spectra locally and can transfer completed live runs to Globus.

**On the configured workstation**, double-click [Start Portable Raman.cmd](Start%20Portable%20Raman.cmd). The launcher checks Docker and the project route, connects the controller to the dedicated broker and opens the iHub project. A second launch reuses the running controller. Select **Simulate 2x2** to try the workflow. The Windows application uses regular Times New Roman and a blue spectrum trace on a grayscale interface.

**On a new computer**, start with the offline test below. The launcher assumes an installed PCL iHub platform, local vendor libraries and private configuration. Those dependencies are outside this repository.

[Operator guide](Raman_Materials/iHub_Raman/README.md) · [Controller source](Raman_Materials/iHub_Raman/) · [Campaigns](Raman_Materials/iHub_Raman/portable_Raman_campaigns/) · [Docker services](Raman_Materials/Portable_Raman_Docker/) · [iHub project UI](Raman_Materials/Portable_Raman_UI/)

## Try a software-only scan

Use 64-bit Windows, Python 3.14 with Tcl/Tk, and PowerShell. These commands run from a fresh checkout. The first test uses synthetic spectra and a temporary directory. It requires no USB devices, broker, vendor DLLs or Globus account.

```powershell
git clone https://github.com/Jeremy66666/Portable-Raman-ihub.git
Set-Location .\Portable-Raman-ihub\Raman_Materials
py -3.14 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
Set-Location .\iHub_Raman
& ..\.venv\Scripts\python.exe -E -s -B -X utf8 -m unittest tests.test_workflow.WorkflowTests.test_full_simulation_and_trajectory -v
& ..\.venv\Scripts\python.exe -E -s -B -X utf8 -m unittest discover -v
```

Expect four XY positions, forty focus frames and four final spectra. The peaks at 1002 and 1580 cm⁻¹ are synthetic. The vendor signature test skips when the private DLL is absent. The desktop application performs a USB status check on startup, so use the commands above when you need a fully offline check.

## How the station works

| Component | Responsibility |
| --- | --- |
| [Windows controller](Raman_Materials/iHub_Raman/station.py) | Owns USB access, displays spectra, checks motion limits and prompts for local approval. |
| [Acquisition workflow](Raman_Materials/iHub_Raman/raman/workflow.py) | Acquires a dark reference, performs coarse and fine Z searches at each XY point, and records an independent final spectrum. |
| [INTERSECT service](Raman_Materials/iHub_Raman/raman/ihub.py) | Provides `get_status`, `simulate`, `start_scan` and `stop_scan` through `Portable_Raman`. |
| [Docker Compose](Raman_Materials/Portable_Raman_Docker/docker-compose.yml) | Runs the dedicated RabbitMQ broker and campaign orchestrator on the existing iHub network. |
| [Project UI](Raman_Materials/Portable_Raman_UI/README.md) | Limits the Launcher and Campaign instrument list to Portable Raman in the designated project. The server and broker enforce access permissions. |
| [Globus transfer](Raman_Materials/iHub_Raman/raman/transfer.py) | Packages each completed live session for VT ARC Projects under `/pcl_photonics/raman_workflows/`. Simulations stay local. |

The desktop runs on Windows so the vendor USB APIs stay on the instrument computer. The web project shares the platform login, database, network and reverse proxy. The project has its own broker, campaign orchestrator and UI service.

## Configure a workstation

The source mirrors the deployment under `D:\PCL`. Work in a separate deployment directory and preserve any existing local configuration. Keep private device mappings and credentials out of Git.

1. **Windows environment.** Put the launcher under `D:\PCL` and the contents of [Raman_Materials](Raman_Materials/) under `D:\PCL\Raman_Materials`. Create a dedicated Python 3.14 x64 virtual environment named `Portable_Raman_Environment` there. Install [the pinned requirements](Raman_Materials/requirements.lock.txt) with its Python interpreter. The launchers use `Portable_Raman_Environment\Scripts\python.exe` and `pythonw.exe`.
2. **Local devices.** Obtain the authorized instrument archive and drivers separately. Review [prepare.py](Raman_Materials/iHub_Raman/prepare.py) for the expected archive layout and checksum checks. The signed Thorlabs APT driver package for the optional repair tool must be supplied separately under `iHub_Raman\vendor\drivers\APT`. Copy [devices.example.json](Raman_Materials/Portable_Raman_Config/devices.example.json) to `devices.local.json` in the same directory. Verify the spectrometer and each axis by serial number. Leaving the file absent keeps real devices unassigned.
3. **Messaging.** Follow the [Docker guide](Raman_Materials/Portable_Raman_Docker/README.md). Configure the local broker and orchestrator registration. Copy [ihub.example.json](Raman_Materials/Portable_Raman_Config/ihub.example.json) to `ihub.local.json`. Confirm the broker access restrictions before setting `restricted_broker_access_confirmed` to `true`.
4. **Project routing.** The public templates use a placeholder project UUID, broker ID 2 and example campaign bindings. Follow the [project UI guide](Raman_Materials/Portable_Raman_UI/README.md) to substitute the site's project UUID, build the matching UI image and check the scoped Nginx route. Review the platform paths and Compose ownership checks in [start_services.py](Raman_Materials/iHub_Raman/raman/start_services.py).
5. **Campaigns.** Register the service, then export a campaign containing one `Portable_Raman` status task. Drop the exported file onto `04_Bind_Campaigns.cmd` and import the four generated templates into the private project. Check **01 Raman Status**, run **02 Raman Simulation** for one iteration and check status again. Expect `SIMULATED` and 4/4 points.
6. **Transfers.** Configure Globus Connect Personal and the staging folder `D:\PCL\PCL_Data`. Copy [globus.example.json](Raman_Materials/Portable_Raman_Config/globus.example.json) to `globus.local.json`. Fill in the local collection and native application IDs. Use **Globus Login** on the station. Check the transfer receipt and Globus task status when validating an upload.

## Before live operation

**Home and Manual Move always control physical stages**, even if a simulated plot is visible. A live run moves hardware and emits laser light. Only trained operators should use the live controls. Follow the [operator guide](Raman_Materials/iHub_Raman/README.md) and local lab procedure. Verify the installed stage models, scale, direction, clearance, limits and laser safeguards before motion or exposure. A remote start requires an approved local plan and a one-time code.

The workstation checks covered USB detection, broker connectivity, the desktop display and simulation. Live alignment, physical autofocus and a complete Globus upload require separate supervised validation.

## Earlier Qt and model workflow

The [previous Qt guide](README-Qt.md), [INTERSECT bridge](intersect_bridge/README.md), motor sources and model artifacts remain available at their original paths. The new controller runs independently of the Qt build and PCA-SVM models. The original copy manifest and dependency snapshots describe [the earlier source snapshot](https://github.com/Jeremy66666/Portable-Raman-ihub/tree/9ea4e081f64b9d21afea3afc0a82909de5d442cd). See [third-party origins](THIRD_PARTY_ORIGINS.json) and the licenses in [third_party](third_party/).
