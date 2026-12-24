@echo off
setlocal DisableDelayedExpansion
title Portable Raman - iHub
if "%~1"=="" echo Starting iHub. Run 00 Open Raman Controller in Project Files when needed.
if /i "%~1"=="test" echo Checking Portable Raman iHub and USB. Leave this window open until the checks finish.
set "APP=%~dp0iHub_Raman"
set "PY=%~dp0Portable_Raman_Environment\Scripts\python.exe"
if not exist "%PY%" (
    echo Check the Portable Raman Python installation next to the launcher.
    goto failed
)
if not exist "%APP%\start_portable.py" (
    echo Portable Raman launcher is missing from %APP%.
    goto failed
)
cd /d "%APP%" || goto failed
if /i "%~1"=="maintenance" (
    "%PY%" -E -s -B -X utf8 start_portable.py --maintenance
) else if /i "%~1"=="test" (
    "%PY%" -E -s -B -X utf8 start_portable.py --no-browser
) else if "%~1"=="" (
    "%PY%" -E -s -B -X utf8 start_portable.py
) else (
    echo Usage: "Start Portable Raman.cmd" [maintenance^|test]
    exit /b 2
)
if not errorlevel 1 exit /b 0
:failed
if "%~1"=="" pause
exit /b 1
