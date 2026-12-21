@echo off
setlocal DisableDelayedExpansion
title Stop Portable Raman
set "APP=%~dp0iHub_Raman"
set "PY=%~dp0Portable_Raman_Environment\Scripts\python.exe"
if not exist "%PY%" goto missing
if not exist "%APP%\stop_portable.py" goto missing
cd /d "%APP%" || goto missing
if /i "%~1"=="check" (
    "%PY%" -E -s -B -X utf8 stop_portable.py --check
) else if "%~1"=="" (
    "%PY%" -E -s -B -X utf8 stop_portable.py
) else (
    echo Usage: "Stop Portable Raman.cmd" [check]
    exit /b 2
)
if errorlevel 1 goto failed
exit /b 0
:missing
echo Check the Portable Raman folder and Python installation.
:failed
if "%~1"=="" pause
exit /b 1
