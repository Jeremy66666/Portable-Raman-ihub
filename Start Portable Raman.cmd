@echo off
setlocal DisableDelayedExpansion
title Portable Raman Launcher
set "APP=D:\PCL\Raman_Materials\iHub_Raman"
set "PY=D:\PCL\Raman_Materials\Portable_Raman_Environment\Scripts\python.exe"
if not exist "%PY%" (
    echo Portable Raman Python is missing from D:\PCL\Raman_Materials.
    goto failed
)
if not exist "%APP%\start_portable.py" (
    echo Portable Raman launcher is missing from %APP%.
    goto failed
)
cd /d "%APP%" || goto failed
if /i "%~1"=="test" (
    "%PY%" -E -s -B -X utf8 start_portable.py --no-browser
) else (
    "%PY%" -E -s -B -X utf8 start_portable.py
)
if not errorlevel 1 exit /b 0
:failed
if /i not "%~1"=="test" pause
exit /b 1
