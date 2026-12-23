"""Run independent driver checks even if another device is missing."""
import json
import os
import subprocess
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import psutil

from . import transfer
from .motion import Kinesis
from .spectrometer import Spectrometer
from .workflow import MOTOR, DLL, identity


def viewer_running():
    return any((p.info["name"] or "").casefold() == "ramspecview.exe"
               for p in psutil.process_iter(["name"]))


@contextmanager
def _diagnostic_session(*, recovery):
    # OPEN already enumerates and requires exactly one module. A separate PROBE
    # would tear down the driver just before the second initialization.
    with ExitStack() as stack:
        delays = () if recovery else (0.8, 1.6)
        for attempt in range(len(delays) + 1):
            if viewer_running():
                raise RuntimeError("Raman Spectrum Viewer is running. Verify shutdown on site, "
                                   "close the Viewer and select Check USB.")
            try:
                device = stack.enter_context(Spectrometer(DLL))
            except RuntimeError as exc:
                # Only retry a denied initialization, before a device handle exists.
                if str(exc) != "Hamamatsu USB2_initialize rc=3 (usb2Err_notAccess)":
                    raise
                if attempt == len(delays):
                    if recovery:
                        raise
                    raise RuntimeError(f"{exc}. Check USB ownership, then select Check USB.") from exc
                time.sleep(delays[attempt])
            else:
                break
        yield device


def inspect(*, verify_shutdown=False):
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
        with _diagnostic_session(recovery=verify_shutdown) as device:
            result["sensor"] = device.info.copy()
            identity(device.info)
            if verify_shutdown:
                # Independent, read-only samples on a newly opened connection.
                # Any enabled result or SDK error aborts recovery immediately.
                checks = []
                for _ in range(2):
                    time.sleep(.10)
                    device.verify_off()
                    checks.append(dict(utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                                       steps=list(device.last_steps)))
                result["off_checks"] = checks
    except Exception as e:
        result["errors"].append(f"Raman · {e}")
        if verify_shutdown:
            result["usb_ok"] = False
            return result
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
