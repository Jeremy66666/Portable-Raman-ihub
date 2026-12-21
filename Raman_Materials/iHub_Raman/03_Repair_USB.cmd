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
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0drivers.ps1"
if errorlevel 1 echo Driver installation needs attention. See driver-results.txt or Windows Device Manager.
call "%~dp001_Check_USB.cmd"
