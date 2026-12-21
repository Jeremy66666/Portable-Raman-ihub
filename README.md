# Portable-Raman-ihub

Control a Hamamatsu C15471 Raman spectrometer and three Thorlabs KDC101 stages from a Windows desktop or an INTERSECT iHub campaign. The station focuses at each XY point, saves spectra locally and can transfer completed live runs to Globus.

**On the configured workstation**, double-click [Start Portable Raman.cmd](Start%20Portable%20Raman.cmd). The launcher checks Docker and the project route, connects the controller to the dedicated broker and opens the iHub project. A second launch reuses the running controller. Use **01 Raman Status** to check the connection.

**Auto Focus** holds X and Y fixed, homes Z and searches the operator-approved Z interval. Choose **Broadband** for general samples or **Silicon (520.7 cm⁻¹)** for a silicon reference. It refines the strongest interior response, repeats the measurement and returns to zero on success. **Scan Setup** has a separate signal selector for line and grid scans.

**Laser ON** and **Laser OFF** control a local, supervised manual session. The power selector applies only to manual control. Auto Focus and scans use Low. If a shutdown check fails, follow the lab shutdown procedure. **Verify OFF** checks the device state after local clearance. Software readback alone cannot verify physical shutdown.

[Operator guide](Raman_Materials/iHub_Raman/README.md) · [Controller source](Raman_Materials/iHub_Raman/) · [Campaigns](Raman_Materials/iHub_Raman/portable_Raman_campaigns/) · [Docker services](Raman_Materials/Portable_Raman_Docker/) · [iHub project UI](Raman_Materials/Portable_Raman_UI/)

## Check a new checkout

Use 64-bit Windows, Python 3.14 with Tcl/Tk, and PowerShell. These commands check imports, the device configuration reader and the private mapping defaults without starting a scan. The launcher also requires a configured PCL iHub platform and authorized local vendor libraries.

```powershell
git clone https://github.com/Jeremy66666/Portable-Raman-ihub.git
Set-Location .\Portable-Raman-ihub\Raman_Materials
py -3.14 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
Set-Location .\iHub_Raman
& ..\.venv\Scripts\python.exe -E -s -B -X utf8 -c "import station, raman.workflow, raman.ihub"
& ..\.venv\Scripts\python.exe -E -s -B -X utf8 -m unittest tests.test_devices -v
```

The desktop normally checks USB at startup. Use `station.py --wait-for-usb` for a maintenance launch that waits for local USB inspection. The **02 Raman Simulation** campaign is retired. The service rejects that request without starting any hardware action.

## How the station works

| Component | Responsibility |
| --- | --- |
| [Windows controller](Raman_Materials/iHub_Raman/station.py) | Owns USB access, displays spectra, checks motion limits and prompts for local approval. |
| [Acquisition workflow](Raman_Materials/iHub_Raman/raman/workflow.py) | Acquires a dark reference, performs coarse and fine Z searches at each XY point, and records an independent final spectrum. |
| [INTERSECT service](Raman_Materials/iHub_Raman/raman/ihub.py) | Provides `get_status`, `start_scan` and `stop_scan` through `Portable_Raman`. Manual laser control is local only. |
| [Docker Compose](Raman_Materials/Portable_Raman_Docker/docker-compose.yml) | Runs the dedicated RabbitMQ broker and campaign orchestrator on the existing iHub network. |
| [Project UI](Raman_Materials/Portable_Raman_UI/README.md) | Limits the Launcher and Campaign instrument list to Portable Raman in the designated project. The server and broker enforce access permissions. |
| [Globus transfer](Raman_Materials/iHub_Raman/raman/transfer.py) | Packages each completed live session for VT ARC Projects under `/pcl_photonics/raman_workflows/`. Simulations stay local. |

The desktop runs on Windows so the vendor USB APIs stay on the instrument computer. The web project shares the platform login, database, network and reverse proxy. The project has its own broker, campaign orchestrator and UI service.

## Configure a workstation

The source mirrors the deployment under `D:\PCL`. Work in a separate deployment directory and preserve any existing local configuration. Keep private device mappings and credentials out of Git.

1. **Windows environment.** Put the launcher under `D:\PCL` and the contents of [Raman_Materials](Raman_Materials/) under `D:\PCL\Raman_Materials`. Create a dedicated Python 3.14 x64 virtual environment named `Portable_Raman_Environment` there. Install [the pinned requirements](Raman_Materials/requirements.lock.txt) with its Python interpreter. The launchers use `Portable_Raman_Environment\Scripts\python.exe` and `pythonw.exe`.
2. **Local devices.** Obtain the authorized instrument archive and drivers separately. Review [prepare.py](Raman_Materials/iHub_Raman/prepare.py) for the expected archive layout and checksum checks. The signed Thorlabs APT driver package for the optional repair tool must be supplied separately under `iHub_Raman\vendor\drivers\APT`. Copy [devices.example.json](Raman_Materials/Portable_Raman_Config/devices.example.json) to `devices.local.json` in the same directory. Verify the spectrometer and each KDC101 by serial number. Optional actuator labels record the physical cable pairing. Leaving the file absent keeps real devices unassigned. Check the Z825B scale, Z Home profile and installed geometry against the [operator guide](Raman_Materials/iHub_Raman/README.md) before using any motion control.
3. **Messaging.** Follow the [Docker guide](Raman_Materials/Portable_Raman_Docker/README.md). Configure the local broker and orchestrator registration. Copy [ihub.example.json](Raman_Materials/Portable_Raman_Config/ihub.example.json) to `ihub.local.json`. Confirm the broker access restrictions before setting `restricted_broker_access_confirmed` to `true`.
4. **Project routing.** The public templates use a placeholder project UUID, broker ID 2 and example campaign bindings. Follow the [project UI guide](Raman_Materials/Portable_Raman_UI/README.md) to substitute the site's project UUID, build the matching UI image and check the scoped Nginx route. Review the platform paths and Compose ownership checks in [start_services.py](Raman_Materials/iHub_Raman/raman/start_services.py).
5. **Campaigns.** Register the service, then export a campaign containing one `Portable_Raman` status task. Drop the exported file onto `04_Bind_Campaigns.cmd` and import the status, start and stop templates into the private project. Verify communication with **01 Raman Status**.
6. **Transfers.** Configure Globus Connect Personal and the staging folder `D:\PCL\PCL_Data`. Copy [globus.example.json](Raman_Materials/Portable_Raman_Config/globus.example.json) to `globus.local.json`. Fill in the local collection and native application IDs. Use **Globus Login** on the station. Check the transfer receipt and Globus task status when validating an upload.

## Before live operation

**Home and Manual Move control physical stages.** A live run moves hardware and emits laser light. Only trained operators should use the live controls. Follow the [operator guide](Raman_Materials/iHub_Raman/README.md) and local lab procedure. Verify the installed stage models, scale, direction, clearance, limits and laser safeguards before motion or exposure. A remote start requires an approved local plan and a one-time code.

Workstation checks covered USB detection, broker connectivity, the desktop display and offline processing of saved measurements. A supervised search ended before confirming focus. Live autofocus, optical output and end-to-end Globus transfer still require independent validation.

## Earlier Qt and model workflow

The [previous Qt guide](README-Qt.md), [INTERSECT bridge](intersect_bridge/README.md), motor sources and model artifacts remain available at their original paths. The new controller runs independently of the Qt build and PCA-SVM models. The original copy manifest and dependency snapshots describe [the earlier source snapshot](https://github.com/Jeremy66666/Portable-Raman-ihub/tree/9ea4e081f64b9d21afea3afc0a82909de5d442cd). See [third-party origins](THIRD_PARTY_ORIGINS.json) and the licenses in [third_party](third_party/).
