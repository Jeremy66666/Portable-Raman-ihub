"""Hamamatsu USB2 client. Opening a session does not enable the laser.

The supplied wrrusb2a.dll is a managed .NET library. A private Windows
PowerShell 5.1 process hosts the C# adapter and owns the device for one run.
"""
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
import time


_HOST = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$dll = $env:RAMAN_SDK_PATH
[void][Reflection.Assembly]::LoadFrom($dll)
Add-Type -Path $env:RAMAN_BRIDGE_PATH -ReferencedAssemblies $dll,System.dll,System.Web.Extensions.dll,System.Windows.Forms.dll
[Hamamatsu]::Run($env:RAMAN_MODE)
"""
_SOURCE = Path(__file__).resolve().with_name("Hamamatsu.cs")
_UNKNOWN = "Laser OFF is unconfirmed. Check the laser and interlocks immediately under the lab procedure."


class _StoppedWithLaserOff(RuntimeError):
    """The device confirmed OFF even though the point itself failed."""


class _Bridge:
    def __init__(self, dll, mode):
        dll = Path(dll).resolve(strict=True)
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self._messages = Queue()
        self._proc = subprocess.Popen(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _HOST],
            env=dict(os.environ, RAMAN_SDK_PATH=str(dll), RAMAN_BRIDGE_PATH=str(_SOURCE),
                     RAMAN_MODE=mode),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        try:
            with self._proc.stdout as pipe:
                for line in pipe:
                    self._messages.put(line.decode("utf-8", errors="replace").strip())
        finally:
            self._messages.put(None)

    def stop(self):
        # The adapter watches EOF even during capture. Do not kill a driver
        # process in its cleanup code, especially if a USB call is blocking.
        if not self._proc.stdin.closed:
            try:
                self._proc.stdin.close()
            except BrokenPipeError:
                pass

    def receive(self, cancel=None, timeout=15):
        diagnostics = []
        cancelled = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancel and not cancelled and cancel():
                cancelled = True
                self.stop()
            try:
                line = self._messages.get(timeout=0.05)
            except Empty:
                continue
            if line is None:
                raise RuntimeError("The Hamamatsu SDK process exited. " + " ".join(diagnostics)[-1500:])
            if not line.startswith("RAMAN "):
                diagnostics.append(line)
                continue
            message = json.loads(line[6:])
            if "error" in message:
                if message.get("laser_off") is True:
                    if cancelled and message["error"] == "Capture cancelled":
                        raise InterruptedError("Acquisition stopped.")
                    raise _StoppedWithLaserOff("Hamamatsu " + message["error"])
                raise RuntimeError("Hamamatsu " + message["error"])
            if cancelled:
                raise InterruptedError("Acquisition stopped.")
            return message
        self.stop()
        raise TimeoutError("The Hamamatsu SDK timed out.")

    def request(self, dark, cancel):
        if cancel():
            raise InterruptedError("Acquisition stopped.")
        self._proc.stdin.write(b"DARK\n" if dark else b"LOW\n")
        self._proc.stdin.flush()
        return self.receive(cancel)

    def close(self, failed=False):
        self.stop()
        try:
            if not failed and self.receive(timeout=6).get("closed") is not True:
                raise RuntimeError("The Hamamatsu SDK did not confirm shutdown.")
        finally:
            try:
                self._proc.wait(timeout=6)
            except subprocess.TimeoutExpired as error:
                raise TimeoutError("The SDK process is still running. " + _UNKNOWN) from error
            self._reader.join(timeout=1)


def _once(dll, mode):
    bridge = _Bridge(dll, mode)
    try:
        message = bridge.receive()
    except BaseException:
        bridge.close(failed=True)
        raise
    bridge.close()
    return message


def probe(dll):
    """Initialize and list connected modules, without USB2_open or any setter."""
    return _once(dll, "PROBE")


def check_sdk(dll):
    """Compile the bridge and inspect the assembly without invoking USB APIs."""
    return _once(dll, "CHECK")


class Spectrometer:
    """Serial, one-request-at-a-time access. Use only as a context manager."""

    def __init__(self, dll, cancel=lambda: False):
        self.dll = dll
        self.cancel = cancel
        self._bridge = None
        self.info = {}

    def __enter__(self):
        if self._bridge is not None:
            raise RuntimeError("The Hamamatsu spectrometer is already connected.")
        bridge = _Bridge(self.dll, "OPEN")
        try:
            info = bridge.receive(self.cancel)
            if info.get("laser_enabled") is not False:
                raise RuntimeError("Connection refused. The laser may already be on. " + _UNKNOWN)
            self.info = {key: value.rstrip("\0 \t\r\n") if isinstance(value, str) else value
                         for key, value in info.items()}
        except BaseException:
            bridge.close(failed=True)
            raise
        self._bridge = bridge
        return self

    def capture(self, *, dark):
        """Explicit dark=True for a dark frame or dark=False for one LOW shot."""
        if type(dark) is not bool:
            raise ValueError("dark must be a boolean")
        if self._bridge is None:
            raise RuntimeError("The Hamamatsu spectrometer is not connected.")
        try:
            message = self._bridge.request(dark, self.cancel)
            if message.get("laser_off") is not True:
                raise RuntimeError("Unexpected laser state")
            pixels = message.get("frame")
            if (not isinstance(pixels, list) or len(pixels) != 2048 or
                    any(type(p) is not int or not 0 <= p <= self.info["saturation"]
                        for p in pixels)):
                raise _StoppedWithLaserOff("Invalid spectrum length or pixel value.")
            return pixels
        except BaseException as error:
            # A failed point retires the process. Never retry an ambiguous exposure.
            bridge, self._bridge = self._bridge, None
            bridge.close(failed=True)
            if isinstance(error, Exception) and not isinstance(error, (InterruptedError, _StoppedWithLaserOff)):
                raise RuntimeError(f"{str(error).rstrip('.')}. {_UNKNOWN}") from error
            raise

    def __exit__(self, exc_type, exc_value, traceback):
        if self._bridge is not None:
            bridge, self._bridge = self._bridge, None
            bridge.close()
