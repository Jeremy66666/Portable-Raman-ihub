@echo off
setlocal
set "pythonExe=D:\PCL\Raman_Materials\Portable_Raman_Environment\Scripts\python.exe"
if not exist "%pythonExe%" (
    echo Missing Portable Raman Python. See README.md.
    pause
    exit /b 1
)
if "%~1"=="" (
    "%pythonExe%" -I -B -X utf8 "%~dp0bind_campaigns.py"
) else (
    "%pythonExe%" -I -B -X utf8 "%~dp0bind_campaigns.py" "%~f1"
)
set "result=%errorlevel%"
pause
exit /b %result%
