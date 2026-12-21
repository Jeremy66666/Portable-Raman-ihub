# Previous Qt workflow for Portable Raman and INTERSECT

For the current Portable Raman controller, iHub project and one-click launcher, see the [main README](../README.md). This guide covers the earlier Qt bridge, its MQTT broker and its PCA-SVM classifier.

**Stopping a scan or exiting the Python service does not switch off the laser.** The operator controls laser power and dark-spectrum acquisition locally in Qt. Closing the Python service also leaves any active Qt scan running.

## What the bridge does

The bridge uses `intersect-sdk==0.9.3`. The ORNL architecture repository describes the design. The bridge generates a separate copy of the Qt application, leaving `laser_test/main.cpp`, the original CMake files, device sources, executables, models and earlier measurements unchanged.

- The INTERSECT client can query status, start or cancel a `1d-x`, `1d-y` or `2d` scan and retrieve pages of SVM predictions.
- The generated application keeps the existing Qt buttons and scan logic. Qt and Python exchange JSON files in a local directory. This needs no driver changes or extra networking library in Qt.
- Qt preserves the order of point acquisition, atomic file saves and motor acknowledgements. Python classifies spectra in the background using the saved scaler, PCA transform and SVM for pure samples. The service never trains a model.
- The bridge checks for duplicate request IDs, enforces start deadlines, identifies each Qt instance and writes a record to disk before execution. It never automatically repeats a physical action whose outcome is uncertain.

The operator must enable remote scans locally. Remote clients cannot set laser power, move axes arbitrarily or change scan limits and step sizes. The original `1d-x` and `1d-y` routines home the axis and acquire 13 points from 0 to 24 mm at 2 mm intervals. The `2d` routine uses the original Z and XY paths.

## Files and outputs

| File | Purpose |
| --- | --- |
| `service.py` | INTERSECT service and request models |
| `client.py` | Client for the instrument computer or a second computer |
| `controller.py` | Scan session binding, background inference and paginated results |
| `qt_client.py` | Client for the local JSON exchange directory |
| `svm_predictor.py` | Preprocessing and inference for pure samples |
| `prepare_qt.py` and `qt_bridge_members.inc` | Check source insertion points and generate the extended Qt copy |
| `build_qt.cmd` and `start_qt.cmd` | Build and start the separate Qt application |
| `config.json` | Local settings and credentials. Keep this file out of version control. |
| `config.example.json` | Configuration template |
| `compose.yaml` and `enabled_plugins` | Local RabbitMQ configuration for MQTT 5 |
| `replay.py` | Replay saved per-point JSON files without opening any devices |
| `test_bridge.py` and `test_mock_integration.py` | Inference and hardware-free integration tests |

The hardware build uses `generated/` for generated source and `build_qt/bin/` for binaries. The mock build uses `generated_mock/` and `build_mock/bin/`. New scans go to `build_qt/bin/scan_sessions/`, classification results to `runtime/results/<session_id>/` and replay output to `runtime/replay.json`. All paths are relative to this directory. The bridge leaves earlier scans intact.

## Original workstation setup

The original installation used an isolated `.venv` for the SDK and inference dependencies. Both Qt builds used Qt 6.6.3 and MSVC 2019. The hardware build used the existing `handshake_v2/backend/SampleApl.exe` and the original motor executable in the user's Downloads directory. It shared `controller.lock` with the original Qt controller to prevent simultaneous access to the instrument. The generator recorded the source file hashes in `generated/source_manifest.json`.

The SDK service and schema checks, replay of a historical 13-point scan, preprocessing consistency checks and mock Qt integration can all run without hardware. A simulation cannot establish that the live hardware or the complete broker connection works.

## First run on one computer

From the repository root, open PowerShell and enter the bridge directory. Use the same directory for each additional PowerShell window in this guide.

```powershell
Set-Location .\intersect_bridge
```

### 1. Configure the model and dark reference

If `config.json` is missing, copy `config.example.json` to `config.json`. Edit the local copy.

- Set `model_dir` to a trusted directory of saved model files. The original configuration used the `pure` branch of `_PCA_SVM_r6g20260922_results`.
- Set `dark_file` to a complete dark spectrum for this experiment. **The template points to a historical dark spectrum from September 21, 2026. Use it only for replay. Before live acquisition, provide a dark spectrum that matches the measurement settings.**
- Replace `CHANGE_ME` in `intersect.brokers[0].password` with the broker password.

The service loads the model and dark reference once at startup. Restart it after changing either file. Each bound session records SHA-256 hashes of both inputs to avoid mixing versions within a session.

The model score does not estimate classification accuracy. Background or low-scoring spectra return `UNKNOWN`. Low-quality or saturated spectra return `REJECTED`. The bridge sends small JSON payloads directly in messages, so an SDK warning that MinIO is unavailable is expected.

Run the following checks without hardware. The replay command assumes the original scan directory is available locally.

```powershell
.\.venv\Scripts\python.exe service.py --check
.\.venv\Scripts\python.exe replay.py '..\build\Desktop_Qt_6_6_3_MSVC2019_64bit-Debug\scan_sessions\1d_y_scan_20260921_152840_289'
```

### 2. Start the broker

If you have access to an MQTT 5 broker, configure its address in `config.json`. Otherwise, install and start Docker Desktop. The original workstation check did not find Docker on `PATH`. Once Docker is available, run the following commands.

```powershell
$env:RAMAN_BROKER_PASSWORD = (Get-Content -LiteralPath .\config.json -Raw | ConvertFrom-Json).intersect.brokers[0].password
docker compose up -d
```

Compose binds port 1883 to loopback by default. Replace the example password before starting the broker.

### 3. Open the Qt bridge

Close the original Qt controller first. **The next command starts the real Raman backend.** The original development tests did not run this command.

```powershell
.\start_qt.cmd
```

Check the instrument locally. Follow the laboratory procedure for laser operation and dark-reference acquisition. When you are ready to accept remote scans, select **Enable remote scans (existing travel paths)**. This option starts unchecked and resets each time Qt restarts.

### 4. Start the Python service

In a second PowerShell window, run the service and leave it running.

```powershell
.\.venv\Scripts\python.exe service.py
```

If the network connection drops, Qt can continue scanning and saving locally. After reconnecting, check status and results before deciding whether to retry a request. Do not submit a new scan simply because the connection dropped.

### 5. Use the client

Open a third PowerShell window. Check status before sending a scan request.

```powershell
.\.venv\Scripts\python.exe client.py status
```

The following example requests a physical Y-axis scan on the hardware build.

```powershell
.\.venv\Scripts\python.exe client.py start-scan --mode 1d-y --request-id experiment-001
```

A successful response includes `session_id`. It confirms that Qt accepted the request. The scan may still be running. Replace `SESSION_ID` below with the returned value.

```powershell
.\.venv\Scripts\python.exe client.py status
.\.venv\Scripts\python.exe client.py results SESSION_ID
```

To cancel that scan, use a separate request ID.

```powershell
.\.venv\Scripts\python.exe client.py cancel-scan SESSION_ID --request-id cancel-001
```

Each results page contains at most 50 points. Pass the previous response's `next_after_point` value to `--after-point`. For example, if the value is 50, run the following command.

```powershell
.\.venv\Scripts\python.exe client.py results SESSION_ID --after-point 50
```

If a start request times out, check status or retry with the **same** `--request-id` and arguments. The bridge returns the existing response without starting another scan. A new Qt instance ignores unexecuted commands left by an earlier instance.

Acquisition can be `completed` while classification is still running. Check `analyzed_points`, `last_completed_point` and `analysis_error`. The bridge automatically analyzes scans successfully submitted and bound through INTERSECT. Use `replay.py` for scans started independently with the local Qt buttons.

## Use a second computer

Copy `client.py`, `common.py` and a client configuration file to the second computer. Install the same version of `intersect-sdk`. The client only needs the `intersect` section of the configuration. Omit local paths, Qt, model files and vendor DLLs.

Both computers must use the same `hierarchy` and connect to the same broker. For the included Compose setup, bind the port to the instrument computer's specific LAN address instead of `127.0.0.1` and limit firewall access to the laboratory network. The example uses plaintext MQTT on the laboratory LAN. Use TLS or a controlled VPN on untrusted networks.

## Rebuild and test

On a new workstation, create the environment and install the dependencies.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Adjust the workstation-specific Qt and Visual Studio paths in `build_qt.cmd` before building.

```powershell
.\build_qt.cmd
.\build_qt.cmd --mock
.\.venv\Scripts\python.exe -m unittest test_bridge -v
.\.venv\Scripts\python.exe test_mock_integration.py
```

The mock integration test launches only the program in `build_mock`, which uses no vendor SDK. It never starts the hardware build. The generator reads the original source without editing it. If a source change makes an insertion point missing or ambiguous, generation stops. Review the changed source before updating the generator.

## Known limitations

- This version supports PCA-SVM classification of pure samples. It has no CNN, Transformer, mixture identification or adaptive point selection.
- The original scan paths, acquisition timeouts and local laser controls remain in effect.
- Keep the Qt file exchange directory local. Use INTERSECT for communication between computers.
- A status heartbeat older than 10 seconds produces an offline or uncertain state. **This does not confirm that the motors have stopped.**
- Configure a usable model and dark reference before starting the service. The service refuses to start if the model is unavailable.
- The original bridge still requires on-site verification of the hardware build, broker container and communication between two computers.

## Official references

- [ORNL INTERSECT architecture](https://github.com/ORNL/intersect-architecture)
- [INTERSECT Python SDK](https://github.com/INTERSECT-SDK/python-sdk)
- [Python SDK hello world example](https://intersect-python-sdk.readthedocs.io/en/latest/examples/hello-world.html)
