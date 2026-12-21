"""Hamamatsu USB2 client. Opening a session does not enable the laser.

The supplied wrrusb2a.dll is a managed .NET library. A private Windows
PowerShell 5.1 process hosts the C# adapter and owns the device for one run.
"""
import json
import os
from enum import Enum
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


class Power(Enum):
    """C15471 SDK code, typical mW and specified maximum mW at 25 °C."""
    LOW = (1, 5, 5.75)
    MIDDLE = (2, 25, 28.75)
    HIGH = (3, 50, 57.5)

    @property
    def label(self):
        return f"{self.name.title()} {self.value[1]} mW"

    @property
    def metadata(self):
        return dict(power=self.name, power_code=self.value[0], nominal_mw=self.value[1])

    @classmethod
    def require(cls, power):
        if not isinstance(power, cls):
            raise ValueError("Select Low, Middle or High for one stationary check.")
        return power


class _StoppedWithLaserOff(RuntimeError):
    """The device confirmed OFF even though the point itself failed."""


class _Bridge:
    def __init__(self, dll, mode):
        dll = Path(dll).resolve(strict=True)
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self._messages = Queue()
        self.steps = []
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

    def receive(self, cancel=None, timeout=15, *, supervise=None, manual_stop=None):
        diagnostics = []
        cancelled = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if supervise is not None:
                supervise()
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
            self.steps = message.get("steps") or []
            if "error" in message:
                if message.get("laser_off") is True:
                    if message["error"] == "Capture cancelled":
                        if manual_stop and manual_stop():
                            raise InterruptedError("Manual start cancelled. Final SDK readback OFF.")
                        if cancelled:
                            raise InterruptedError("Acquisition stopped.")
                    raise _StoppedWithLaserOff("Hamamatsu " + message["error"] +
                                               ". Final SDK readback OFF. Verify at the instrument.")
                raise RuntimeError("Hamamatsu " + message["error"])
            if cancelled:
                if message.get("laser_off") is not True and message.get("laser_enabled") is not False:
                    raise RuntimeError("Cancellation without OFF readback. " + _UNKNOWN)
                raise InterruptedError("Acquisition stopped.")
            return message
        self.stop()
        raise TimeoutError("The Hamamatsu SDK timed out.")

    def request(self, command, cancel):
        self.steps = []
        if cancel():
            raise InterruptedError("Acquisition stopped.")
        self._proc.stdin.write(command)
        self._proc.stdin.flush()
        return self.receive(cancel)

    def manual(self, power, cancel, guard, enabled):
        """Keep the same child and USB handle until the final OFF report.

        Closing stdin is the stop signal, even during SDK startup. Continue
        reading stdout after stopping so an OFF failure cannot be discarded.
        """
        self.steps = []
        guard()
        if cancel():
            raise InterruptedError("Stopped before manual enable.")
        self._proc.stdin.write(("MANUAL_" + power.name + "\n").encode("ascii"))
        self._proc.stdin.flush()
        acknowledged = False
        failure = None
        due = None

        def supervise():
            nonlocal due, failure
            if self._proc.stdin.closed:
                return
            if cancel():
                self.stop()
                return
            if due is None or time.monotonic() < due:
                return
            due = None
            try:
                guard()
                if cancel():
                    self.stop()
                    return
                self._proc.stdin.write(b"KEEP\n")
                self._proc.stdin.flush()
            except Exception as exc:
                failure = exc
                self.stop()

        while True:
            message = self.receive(timeout=2.5, supervise=supervise, manual_stop=cancel)
            if message.get("manual_on") is not True:
                if message.get("laser_off") is not True:
                    raise RuntimeError("Manual shutdown was not acknowledged.")
                if failure is not None:
                    raise _StoppedWithLaserOff(f"{failure}. Final SDK readback OFF.") from failure
                if not acknowledged or not cancel():
                    raise _StoppedWithLaserOff("Manual session ended unexpectedly. Final SDK readback OFF.")
                return message
            if (type(message.get("power_code")) is not int
                    or message["power_code"] != power.value[0] or due is not None):
                raise RuntimeError("Invalid manual power acknowledgement.")
            if not acknowledged:
                acknowledged = True
                if not cancel():
                    enabled()
            due = time.monotonic() + .15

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
        self.last_steps = []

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
        except BaseException as error:
            try:
                bridge.close(failed=True)
            except Exception as close_error:
                raise RuntimeError(f"{error}. Shutdown failed. {close_error}. {_UNKNOWN}") from error
            raise
        self._bridge = bridge
        return self

    def verify_off(self):
        """Read the LD enable bit without setting power or taking a frame."""
        self._request(b"VERIFY_OFF\n")

    def stationary_once(self, power, *, spectrum):
        """Single-use local operation. The SDK adapter closes after this request."""
        Power.require(power)
        if type(spectrum) is not bool:
            raise ValueError("Select an enable check or one spectrum.")
        command = ("SHOT_" if spectrum else "CHECK_") + power.name + "\n"
        return self._request(command.encode("ascii"), power)

    def manual_laser(self, power, guard, enabled):
        """The local controller owns the only manual session and its OFF signal."""
        Power.require(power)
        return self._request(None, power, manual=(guard, enabled))

    def _request(self, command, power=None, *, manual=None):
        if self._bridge is None:
            raise RuntimeError("The Hamamatsu spectrometer is not connected.")
        bridge = self._bridge
        try:
            if manual is None:
                message = bridge.request(command, self.cancel)
            else:
                message = bridge.manual(power, self.cancel, *manual)
            if message.get("laser_off") is not True:
                raise RuntimeError("Unexpected laser state")
            if command == b"VERIFY_OFF\n":
                return
            if power is not None:
                if (message.get("enable_readback") is not True or not bridge.steps
                        or type(message.get("power_code")) is not int
                        or message["power_code"] != power.value[0]):
                    raise _StoppedWithLaserOff("Power readback mismatch. Final SDK readback OFF.")
                if manual is not None or command.startswith(b"CHECK_"):
                    return
            pixels = message.get("frame")
            if (not isinstance(pixels, list) or len(pixels) != 2048 or
                    any(type(p) is not int or not 0 <= p <= self.info["saturation"]
                        for p in pixels)):
                raise _StoppedWithLaserOff("Invalid spectrum length or pixel value.")
            return pixels
        except BaseException as error:
            # A failed point retires the process. Never retry an ambiguous exposure.
            self._bridge = None
            try:
                bridge.close(failed=True)
            except Exception as close_error:
                raise RuntimeError(f"{error}. Shutdown failed. {close_error}. {_UNKNOWN}") from error
            if isinstance(error, Exception) and not isinstance(error, (InterruptedError, _StoppedWithLaserOff)):
                raise RuntimeError(f"{str(error).rstrip('.')}. {_UNKNOWN}") from error
            raise
        finally:
            self.last_steps = list(bridge.steps)

    def capture(self, *, dark):
        """Explicit dark=True for a dark frame or dark=False for one LOW shot."""
        if type(dark) is not bool:
            raise ValueError("dark must be a boolean")
        return self._request(b"DARK\n" if dark else b"LOW\n")

    def __exit__(self, exc_type, exc_value, traceback):
        if self._bridge is not None:
            bridge, self._bridge = self._bridge, None
            try:
                bridge.close()
            except Exception as close_error:
                if exc_value is not None:
                    raise RuntimeError(f"{exc_value}. Shutdown failed. {close_error}. {_UNKNOWN}") from exc_value
                raise
