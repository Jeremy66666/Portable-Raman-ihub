# Portable Raman Docker services

Use the installed folder `D:\Portable Raman\Portable_Raman_Docker`. Start Docker Desktop and the existing local iHub platform first. Run **Start_Services.cmd** to start or check only the Portable Raman broker, orchestrator and project UI. The command uses the cached images, waits for all three health checks and keeps running containers in place. The dedicated services restart with Docker unless explicitly stopped.

| Component | Endpoint | Purpose |
| --- | --- | --- |
| Windows station | `127.0.0.1:5673` | AMQP 0-9-1, root virtual host |
| iHub broker registration | `portable-raman-broker:5672` | Same dedicated RabbitMQ instance from Docker |
| iHub campaign runner | `http://portable-raman-orchestrator:8000` | Private HTTP endpoint from Docker |
| Health probe | `/v1/healthcheck` | Confirms the HTTP service responds |

The Compose project is `portable-raman`. The containers join the existing external network `ihub_internal_network` for access from iHub. RabbitMQ publishes only the loopback AMQP port on Windows. Management listens on loopback inside the broker container. The orchestrator publishes no host ports. Both images are pinned to the locally available digests used by this installation.

Keep [raman_campaign.py](raman_campaign.py) beside [docker-compose.yml](docker-compose.yml). Compose mounts it read-only in the dedicated orchestrator and starts it with one production worker. For a direct **Auto Focus → Globus Transfer** connection in one task group, it maps the completed search's `session_id` to the transfer input for that run. The saved campaign stays unchanged. The transfer waits for verification before returning its result to Text.

The Windows instrument controller owns the USB devices. **Start_Services.cmd** does not open a device or submit work. Confirm end-to-end communication in [portable_Raman](http://localhost:8080/hub/project/40141b93-9f9a-4925-91e1-b34b93fc10b5) using **00 Open Raman Controller**. The controller must be running and connected to the dedicated broker.

## Storage and maintenance

The dedicated `.env` lives only in the installed folder and is restricted to the current Windows user and SYSTEM. It defines `BROKER_USERNAME`, `BROKER_PASSWORD` and `ORCHESTRATOR_API_KEY`. Keep these values private. The Windows station and iHub registrations must match the installed service settings. Docker administrators can inspect container settings. Avoid pasting resolved Compose configuration or container environment output into reports.

Broker state is in the dedicated Docker volume `portable-raman-broker-data`, managed by Docker Desktop. The orchestrator holds active runs in memory. The existing iHub project and Windows acquisition files are stored separately. Before stopping any services, confirm the instrument and campaigns are idle. From this folder, the following commands inspect or stop just this pair.

```powershell
docker compose --project-name portable-raman --env-file .env --file docker-compose.yml ps
docker compose --project-name portable-raman --env-file .env --file docker-compose.yml stop
```

The base iHub stop command controls its own Compose project. Leave its shared network in place while this pair is running.

The dedicated orchestrator can also connect a successful Auto Focus or Globus Transfer output to one or more **Machine Learning** nodes in the same task group. Each directly connected model uses the same upstream session ID. For standalone inference enter the completed folder name in `session_id`. No model opens a controller, starts an acquisition or initiates an upload.
