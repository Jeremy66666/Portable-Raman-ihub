@echo off
setlocal DisableDelayedExpansion
title Raman Intelligence Lab
if not defined RAMAN_ROOT set "RAMAN_ROOT=%~dp0.."
set "PY=%RAMAN_ROOT%\Machine_Learning\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo The Raman ML Python environment is missing.
    goto failed
)
set "OPTION="
if /i "%~1"=="--no-browser" set "OPTION=--no-browser"
"%PY%" -I -B -X utf8 "%~dp0launch.py" %OPTION%
if not errorlevel 1 exit /b 0
:failed
if "%~1"=="" pause
exit /b 1
