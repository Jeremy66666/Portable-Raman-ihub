@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if not exist ".env" (
    echo Missing the dedicated Portable Raman credentials.
    exit /b 1
)
rem Do not inherit another project's account or routing from the caller.
set "BROKER_USERNAME="
set "BROKER_PASSWORD="
set "ORCHESTRATOR_API_KEY="
docker network inspect ihub_internal_network --format "{{.Name}}" >nul
if errorlevel 1 (
    echo Start Docker Desktop and the local iHub platform first.
    exit /b 1
)
docker compose --project-name portable-raman --env-file .env --file docker-compose.yml up -d --no-recreate --no-build --pull never --wait --wait-timeout 100 portable-raman-broker portable-raman-orchestrator
if errorlevel 1 exit /b 1
docker compose --project-name portable-raman --env-file .env --file docker-compose.yml ps --format "{{.Name}} {{.Status}} {{.Ports}}"
if errorlevel 1 exit /b 1
docker compose --project-name portable-raman-ui --file "%~dp0..\Portable_Raman_UI\docker-compose.yml" up -d --no-recreate --no-build --pull never --wait --wait-timeout 60 portable-raman-ui
exit /b %errorlevel%
