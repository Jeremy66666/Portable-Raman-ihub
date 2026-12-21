# Portable Raman iHub display

This overlay applies to the local PCL build of iHub 0.118.10. It changes the Launcher and the Campaign editor in the browser. The iHub server, the message broker credentials and local instrument approval remain responsible for access control.

The project `00000000-0000-4000-8000-000000000001` shows the dedicated broker's `Portable_Raman` capability and `portable-raman` service. The editor selects the dedicated broker when opening an empty campaign, including an empty draft originally associated with broker 1. A nonempty campaign keeps its saved association. Rebind such a file explicitly if the instrument moves. Other projects keep their existing broker choices and omit the newly dedicated broker. Generic document tools, campaign inputs and renderers stay available.

## Configure the project in a deployment copy

The UUID ending in `0001` is a non-production example. Use the UUID of your private Portable Raman project in the following files. Leave the separate test sentinel ending in `0002` unchanged.

- `../iHub_Raman/raman/start_services.py` supplies the project URL for the launcher and controller.
- `patch-ui.cjs` embeds the project ID into the scoped filters.
- `project-location.conf` matches the project URL and its assets.
- `docker-compose.yml` checks for the same UUID in a generated asset.

The example uses broker ID 2. Rebuild with your own dedicated numeric broker ID whenever it changes. Keep the original iHub broker in place. The UI image requires the exact PCL base image and scripts described below. The public source omits the private base image and cached bundles.

## Build

From the parent directory, use the dedicated broker's numeric iHub ID. For ID 2 the command is

```powershell
docker build --pull=false --build-arg BROKER_ID=2 -t pcl-ihub-ui:0.118.10-portable-raman.1 Portable_Raman_UI
```

Keep the original image `pcl-ihub-ui:0.118.10-menu.2-meep.4892223` locally. The build checks the hashes of 3 original scripts and 8 project route files. It verifies both the Portable and PCL selection rules, tests stale blank and nonempty campaigns, parses all transformed JavaScript, checks the route references, assigns fresh asset URLs and verifies the resulting files. A mismatch stops the build. Review the overlay against the new upstream UI before changing any expected hashes.

Add `--progress=plain` to the build command to read the three generated filenames. For an offline check against an extracted base image, run `node patch-ui.cjs --check <path-to-.next> 2` from this folder with the actual broker ID. Each output line maps an original filename to a versioned script. Update the three names in `project-location.conf` in that order, without the `.js` suffix. Use the first generated script including its suffix in the Compose health check. The committed example filenames correspond to the example UUID and broker ID 2.

Back up the existing Nginx template. Insert only the marked project location inside the existing iHub server block with the platform's proxy variables. Check location priority against existing routes, render the platform template and validate with `nginx -t` before a graceful reload. Check the project response for the header `X-Portable-Raman-UI: 1`.

## Verify a rollout

1. Start the dedicated UI with `docker compose up -d --wait` here. Leave the original ihub-ui and the PCL image in place. Refresh open browser tabs after deployment.
2. Open the private project. Check that **Browse capabilities** lists one entry, **Portable_Raman**. Confirm the broker shown in a new Campaign is **Portable Raman Broker**. Inside a task group, use **+** and confirm the only instrument is **PORTABLE RAMAN**.
3. Open the original PCL project and verify the original EBL and ALD entries and the original broker remain available.
4. Use **01 Raman Status** and **02 Raman Simulation** to verify communication without moving equipment or uploading data.

## Installed routing

The dedicated service `portable-raman-ui` has no published host port. After site setup, the Nginx template in `D:\PCL\PCL_iHub_Local\platform\apps\backend\nginx_dev\default.conf` contains one marked location matching this project ID and its three versioned JavaScript assets. The original /hub handler, project list, PCL routes and API continue to use the existing services. The scoped rule requests a full document on entry from other projects to avoid reusing a previously loaded Campaign editor. Dynamic DNS keeps the base site independent of this container's startup order.

To roll back the display change, remove only the marked Portable Raman location, render the configuration with the existing Nginx template script, check it with `nginx -t` and reload Nginx gracefully. Compare against your own pre-deployment backup and keep unrelated changes. Keep the dedicated UI available until old browser tabs have refreshed. The project files and dedicated broker can stay in place.

When upgrading the base UI, verify the source hashes, regenerate the project assets and update the three hashed filenames in the route and UI health check. Recheck both projects before releasing the new version.
