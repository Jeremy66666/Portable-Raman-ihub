"""Run independent driver checks even if another device is missing."""
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

from . import transfer
from .motion import Kinesis
from .spectrometer import probe, Spectrometer
from .workflow import MOTOR, DLL, identity


def inspect():
    result = dict(time=datetime.now().isoformat(timespec="seconds"), axes={}, sensor={}, errors=[])
    try:
        cmd = r"""[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$ErrorActionPreference='Stop'
ConvertTo-Json -Compress -InputObject @(Get-PnpDevice -PresentOnly | Where-Object {$_.InstanceId -match '^USB\\VID_0661&PID_294C|^USB\\VID_0403&PID_FAF0'} |
Select-Object FriendlyName,InstanceId,Status,@{n='Problem';e={[string]$_.Problem}})"""
        command = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        raw = subprocess.check_output([str(command),"-NoProfile","-NonInteractive","-Command",cmd],
                         stderr=subprocess.DEVNULL,timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
        result["windows"] = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        result["windows"] = []
        result["windows_note"] = "Windows PnP query unavailable. Checking vendor APIs directly."
    try:
        found = probe(DLL)
        if found["count"] != 1:
            raise RuntimeError(f"Expected one Raman module, found {found['count']}.")
        with Spectrometer(DLL) as device:
            result["sensor"] = device.info.copy()
            identity(device.info)
    except Exception as e:
        result["errors"].append(f"Raman · {e}")
    try:
        motors = Kinesis(MOTOR)
        result["serials"] = motors.enumerate()
        with motors:
            result["axes"] = motors.status()
    except Exception as e:
        result["errors"].append(f"KDC101 · {e}")
    result["globus"] = transfer.check()
    result["usb_ok"] = not result["errors"] and len(result["axes"]) == 3
    return result


if __name__ == "__main__":
    status = inspect()
    payload = json.dumps(status, ensure_ascii=False, indent=2)
    print(payload)
    Path("usb_check.json").write_text(payload,encoding="utf-8")
    raise SystemExit(0 if status["usb_ok"] else 1)
