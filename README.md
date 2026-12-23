# Portable-Raman-ihub

Control a Hamamatsu C15471 Raman spectrometer and three Thorlabs KDC101 stages from a Windows desktop or an INTERSECT iHub campaign. The station focuses at each XY point, saves spectra locally and can transfer completed live runs to Globus.

**On the configured workstation**, double-click [Start Portable Raman.cmd](Portable%20Raman/Start%20Portable%20Raman.cmd). The launcher checks Docker and the project route, connects the controller to the dedicated broker and opens the iHub project. A second launch reuses the running controller. Use **01 Raman Status** to check the iHub connection. The controller checks USB separately on first launch unless Raman Spectrum Viewer is open or a shutdown fault is pending.

**To close the station**, save your campaign, finish active tasks and verify laser shutdown at the instrument. Double-click [Stop Portable Raman.cmd](Portable%20Raman/Stop%20Portable%20Raman.cmd). The controller must be idle. The script stops only the Portable Raman project UI, orchestrator and broker. Shared iHub services, EBL, Docker Desktop and Globus stay running.

**Auto Focus** keeps X and Y fixed, homes Z and takes a dark reference. One continuous Low session covers the approved Z search. A qualifying coarse peak leads to a fine sweep and a supported fine candidate requires an independent repeat. If the evidence is insufficient, the station reports **Focus unconfirmed**, saves the data locally and skips automatic return and upload. **Calibration** uses a separate silicon reference to correct the Raman shift axis. See the [operator guide](Portable%20Raman/iHub_Raman/README.md) for the [selection criteria and shutdown checks](Portable%20Raman/iHub_Raman/README.md#how-autofocus-and-saving-work).

**Arm Laser** runs a local preflight for supervised manual use. **Laser ON** and **Laser OFF** control emission. Use **Monitor** for live spectra or **Single Scan** to save a frame. The power selector applies only to manual control. Auto Focus and scans use Low. If a shutdown check fails, follow the lab shutdown procedure. **Verify OFF** checks the device state after local clearance. Software readback alone cannot verify physical shutdown.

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

The desktop normally checks USB at startup. On a configured workstation, run `"Start Portable Raman.cmd" maintenance` from Command Prompt in `D:\Portable Raman` to start the services and controller without automatic USB, browser or Globus startup. Use `"Stop Portable Raman.cmd" check` for read-only software status. Use `station.py --wait-for-usb` for a maintenance launch that waits for local USB inspection. The **02 Raman Simulation** campaign is retired. The service rejects that request without starting any hardware action.

## How the station works

| Component | Responsibility |
| --- | --- |
| [Windows controller](Portable%20Raman/iHub_Raman/station.py) | Owns USB access, displays spectra, checks motion limits and prompts for local approval. |
| [Acquisition workflow](Portable%20Raman/iHub_Raman/raman/workflow.py) | Acquires a dark reference, performs coarse and fine Z searches at each XY point, and records an independent final spectrum. |
| [INTERSECT service](Portable%20Raman/iHub_Raman/raman/ihub.py) | Provides `get_status`, `start_scan` and `stop_scan` through `Portable_Raman`. Manual laser control is local only. |
| [Docker Compose](Portable%20Raman/Portable_Raman_Docker/docker-compose.yml) | Runs the dedicated RabbitMQ broker and campaign orchestrator on the existing iHub network. |
| [Project UI](Portable%20Raman/Portable_Raman_UI/README.md) | Limits the Launcher and Campaign instrument list to Portable Raman in the designated project. The server and broker enforce access permissions. |
| [Globus transfer](Portable%20Raman/iHub_Raman/raman/transfer.py) | Packages each completed live session for VT ARC Projects under `/pcl_photonics/raman_workflows/`. Simulations stay local. |

The desktop runs on Windows so the vendor USB APIs stay on the instrument computer. The web project shares the platform login, database, network and reverse proxy. The project has its own broker, campaign orchestrator and UI service.

## Configure a workstation

The [Portable Raman](Portable%20Raman/) folder mirrors `D:\Portable Raman`, alongside `D:\PCL`. Work in a separate deployment directory and preserve any existing local configuration. Keep private device mappings and credentials out of Git.

1. **Windows environment.** Copy [Portable Raman](Portable%20Raman/) to `D:\Portable Raman`. Keep both launchers beside `iHub_Raman`. From that folder, run `py -3.14 -m venv Portable_Raman_Environment` using 64-bit Python, then `.\Portable_Raman_Environment\Scripts\python.exe -m pip install -r requirements.lock.txt`. The scripts resolve paths from their own folder. Recreate the environment at its final location if the installation moves.
2. **Local devices.** Obtain the authorized instrument archive and drivers separately. Review [prepare.py](Portable%20Raman/iHub_Raman/prepare.py) for the expected archive layout and checksum checks. The signed Thorlabs APT driver package for the optional repair tool must be supplied separately under `iHub_Raman\vendor\drivers\APT`. Copy [devices.example.json](Portable%20Raman/Portable_Raman_Config/devices.example.json) to `devices.local.json` in the same directory. Verify the spectrometer and each KDC101 by serial number. Optional actuator labels record the physical cable pairing. Leaving the file absent keeps real devices unassigned. Check the Z825B scale, Z Home profile and installed geometry against the [operator guide](Portable%20Raman/iHub_Raman/README.md) before using any motion control.
3. **Messaging.** Follow the [Docker guide](Portable%20Raman/Portable_Raman_Docker/README.md). Configure the local broker and orchestrator registration. Copy [ihub.example.json](Portable%20Raman/Portable_Raman_Config/ihub.example.json) to `ihub.local.json`. Confirm the broker access restrictions before setting `restricted_broker_access_confirmed` to `true`.
4. **Project routing.** The public templates use a placeholder project UUID and example campaign bindings. Check the project path in [start_services.py](Portable%20Raman/iHub_Raman/raman/start_services.py) and verify the broker and service IDs in [hub_health.py](Portable%20Raman/iHub_Raman/raman/hub_health.py). Their defaults are 2 and 16. Follow the [project UI guide](Portable%20Raman/Portable_Raman_UI/README.md) to substitute the site's project UUID, build the matching UI image and check the scoped Nginx route. Review the platform paths and Compose ownership checks in [start_services.py](Portable%20Raman/iHub_Raman/raman/start_services.py).
5. **Campaigns.** Register the service, then export a campaign containing one `Portable_Raman` status task. Drop the exported file onto `04_Bind_Campaigns.cmd` and import the status, start and stop templates into the private project. Verify communication with **01 Raman Status**.
6. **Transfers.** Configure Globus Connect Personal and the staging folder `D:\PCL\PCL_Data`. Copy [globus.example.json](Portable%20Raman/Portable_Raman_Config/globus.example.json) to `globus.local.json`. Fill in the local collection and native application IDs. Use **Globus Login** on the station. Check the transfer receipt and Globus task status when validating an upload.

## Before live operation

**Home and Manual Move control physical stages.** A live run moves hardware and emits laser light. Only trained operators should use the live controls. Follow the [operator guide](Portable%20Raman/iHub_Raman/README.md) and local lab procedure. Verify the installed stage models, scale, direction, clearance, limits and laser safeguards before motion or exposure. A remote start requires an approved local plan and a one-time code.

The installed station passed a maintenance start, broker status query, shutdown, cold restart and repeated shutdown without accessing USB. Earlier workstation checks covered USB detection, broker connectivity, the desktop display and offline processing of saved measurements. End-to-end Globus transfer still requires validation.

**Home XYZ** passed a full hardware test on December 23, 2026. All three axes reported `Homed` and settled within one encoder count of zero with their reference switches clear.

**Auto Focus hardware check, December 23, 2026.** With X and Y fixed, the station homed Z and acquired 64 coarse spectra over a requested 0–2.5 mm interval. The strongest response at 2.064 mm reached an SNR of 5.74, below the threshold of 6. The run ended with `FOCUS_UNCONFIRMED`. The SDK recorded one Low enable and three disabled readings after one OFF request. This run did not exercise fine selection, the independent repeat, shutdown at the final repeat or manual laser operation. Optical output was not measured independently. See the [workstation observations](Portable%20Raman/iHub_Raman/README.md#reference-workstation-observations).

## Earlier Qt and model workflow

The [previous Qt guide](README-Qt.md), [INTERSECT bridge](intersect_bridge/README.md), motor sources and model artifacts remain available at their original paths. The new controller runs independently of the Qt build and PCA-SVM models. The original copy manifest and dependency snapshots describe [the earlier source snapshot](https://github.com/Jeremy66666/Portable-Raman-ihub/tree/9ea4e081f64b9d21afea3afc0a82909de5d442cd). See [third-party origins](THIRD_PARTY_ORIGINS.json) and the licenses in [third_party](third_party/).
