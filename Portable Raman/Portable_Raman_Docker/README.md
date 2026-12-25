# Portable Raman Docker services

For one silicon sample, connect `auto_focus` → `calibration` → `line_scan` or `grid_scan` → `globus_transfer` in one task group. Calibration receives the confirmed focus session and passes its ID and the applied calibration ID to the scan. Only the scan folder transfers. For separate samples, keep Calibration before Auto Focus. Direct Auto Focus scans, transfers and model connections still work. The orchestrator binds IDs for each run without rewriting saved projects.

The dedicated orchestrator can also connect a successful Auto Focus or Globus Transfer output to one or more **Machine Learning** nodes in the same task group. Each directly connected model uses the same upstream session ID. For standalone inference enter the completed folder name in `session_id`. No model opens a controller, starts an acquisition or initiates an upload.

Use the installed folder `D:\Portable Raman\Portable_Raman_Docker`. Start Docker Desktop and the existing local iHub platform first. Run **Start_Services.cmd** to start or check only the Portable Raman broker, orchestrator and project UI. The command uses the cached images, waits for all three health checks and keeps running containers in place. The dedicated services restart with Docker unless explicitly stopped.

| Component | Endpoint | Purpose |
| --- | --- | --- |
| Windows station | `127.0.0.1:5673` | AMQP 0-9-1, root virtual host |
| iHub broker registration | `portable-raman-broker:5672` | Same dedicated RabbitMQ instance from Docker |
| iHub campaign runner | `http://portable-raman-orchestrator:8000` | Private HTTP endpoint from Docker |
| Health probe | `/v1/healthcheck` | Confirms the HTTP service responds |

The Compose project is `portable-raman`. The containers join the existing external network `ihub_internal_network` for access from iHub. RabbitMQ publishes only the loopback AMQP port on Windows. Management listens on loopback inside the broker container. The orchestrator publishes no host ports. Both images are pinned to the locally available digests used by this installation.

Keep [raman_campaign.py](raman_campaign.py) beside [docker-compose.yml](docker-compose.yml). Compose mounts it read-only in the dedicated orchestrator and starts it with one production worker. For a direct **Auto Focus → Globus Transfer** connection in one task group, it maps the completed search's `session_id` to the transfer input for that run. The saved campaign stays unchanged. The transfer waits for verification before returning its result to Text.

The Windows instrument controller owns the USB devices. **Start_Services.cmd** does not open a device or submit work. Confirm end-to-end communication in [portable_Raman](http://localhost:8080/hub/project/00000000-0000-4000-8000-000000000001) using **00 Open Raman Controller**. The controller must be running and connected to the dedicated broker.

## Prepare the local environment

1. The site must already have a working iHub platform with the external Docker network `ihub_internal_network`, the two images pinned in [the Compose file](docker-compose.yml) and the [project UI image](../Portable_Raman_UI/README.md). The startup script uses local images only.
2. In a private deployment copy, create `.env` from [.env.example](.env.example). Keep `BROKER_USERNAME=portable_raman`. Use separate, randomly generated single-line values for the broker password and orchestrator API key. Use unquoted alphanumeric values for compatibility with both Compose and the Windows configuration reader. Restrict the file to the station operator and SYSTEM.
3. Register a dedicated AMQP 0-9-1 broker on the root virtual host in iHub using the Docker endpoints above. Set the orchestrator URL and API key in the private registration. Associate the broker with the correct private project and record its iHub ID. Use the same password for the service account. Enable automatic connection on the station's registration.
4. After validating the UI image and project route, run `Start_Services.cmd`. The controller connects over loopback. The orchestration container reaches RabbitMQ through Docker DNS.

## Stop the dedicated services

For routine shutdown, save open work and use [Stop Portable Raman.cmd](../Stop%20Portable%20Raman.cmd) in the parent directory. See the [operator guide](../iHub_Raman/README.md#stop-the-station) for shutdown checks. The script verifies the Compose project, service name, working directory and container ID before stopping each service. After moving an existing installation, check the Compose working-directory labels. Containers with old labels must be recreated from the new directory with the original project names, credentials and broker volume. Leave shared iHub infrastructure running.

## Storage and maintenance

The dedicated `.env` lives only in the installed folder and is restricted to the current Windows user and SYSTEM. It defines `BROKER_USERNAME`, `BROKER_PASSWORD` and `ORCHESTRATOR_API_KEY`. Keep these values private. The Windows station and iHub registrations must match the installed service settings. Docker administrators can inspect container settings. Avoid pasting resolved Compose configuration or container environment output into reports.

Broker state is in the dedicated Docker volume `portable-raman-broker-data`, managed by Docker Desktop. The orchestrator holds active runs in memory. The existing iHub project and Windows acquisition files are stored separately. Before stopping any services, confirm the instrument and campaigns are idle. From this folder, the following commands inspect or stop just this pair.

```powershell
docker compose --project-name portable-raman --env-file .env --file docker-compose.yml ps
docker compose --project-name portable-raman --env-file .env --file docker-compose.yml stop
```

The base iHub stop command controls its own Compose project. Leave its shared network in place while this pair is running.
