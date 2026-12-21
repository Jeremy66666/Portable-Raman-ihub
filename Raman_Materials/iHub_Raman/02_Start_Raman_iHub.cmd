@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "PY=D:\PCL\Raman_Materials\Portable_Raman_Environment\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing Portable Raman Python. See README.md.
    pause
    exit /b 1
)
title PCL Raman - keep open during operation
echo PCL Raman - close the station window to exit. Keep this console open.
"%PY%" -E -s -X utf8 -B station.py
if errorlevel 1 pause
