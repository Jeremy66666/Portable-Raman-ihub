@echo off
setlocal
"%~dp0..\Machine_Learning\.venv\Scripts\python.exe" -I -B -X utf8 "%~dp0sync_session.py" latest
if errorlevel 1 (
    echo Sync failed. Check the session and the iHub Jupyter server.
    pause
    exit /b 1
)
echo Synced to local iHub only. Set SESSION_ID = "latest" in Raman_ML_Analysis.ipynb and run its code cell.
pause
