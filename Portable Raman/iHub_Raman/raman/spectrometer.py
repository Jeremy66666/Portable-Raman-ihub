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

from .devices import SPECTROMETER


_HOST = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$dll = $env:RAMAN_SDK_PATH
[void][Reflection.Assembly]::LoadFrom($dll)
Add-Type -Path $env:RAMAN_BRIDGE_PATH -ReferencedAssemblies $dll,System.dll,System.Web.Extensions.dll,System.Windows.Forms.dll
[Hamamatsu]::Run($env:RAMAN_MODE)
"""
_SOURCE = Path(__file__).resolve().with_name("HamamatsuManual.cs")
_UNKNOWN = "Laser OFF is unconfirmed. Check the laser and interlocks immediately under the lab procedure."


def validate_integration(ms):
    """RamanSpectrumViewer §5-3. Accept only whole milliseconds."""
    if isinstance(ms, str):
        ms = ms.strip()
        if ms.isascii() and ms.isdecimal() and len(ms) <= 5:
            ms = int(ms)
    if type(ms) is not int or not 100 <= ms <= 10000:
        raise ValueError("Integration time must be a whole number from 100 to 10000 ms.")
    return ms


class Power(Enum):
    """C15471 SDK code, typical mW and specified maximum mW at 25 °C."""
    LOW = (1, 5, 5.75)
    MIDDLE = (2, 25, 28.75)
    HIGH = (3, 50, 57.5)

    @property
    def label(self):
        return "Medium" if self is Power.MIDDLE else self.name.title()

    @property
    def metadata(self):
        return dict(power=self.name, power_code=self.value[0], nominal_mw=self.value[1])

    @classmethod
    def require(cls, power):
        if not isinstance(power, cls):
            raise ValueError("Select Low, Medium or High.")
        return power


def clean_manual_off(steps, power, *, final_focus=False):
    """Require an uninterrupted OFF sequence in addition to a successful SDK reply."""
    events = [s.partition(" ms ")[2] for s in steps]
    off = "OFF command accepted"
    if off not in events or any(e.startswith("ERROR") for e in events):
        return False
    index = events.index(off)
    # A planned pair precedes all reads. A resend after any reading is a fault.
    paired = (final_focus and index > 0 and events[index-1] == "Auto Focus final frame acquired"
              and events[index+1:index+2] == [off])
    if events.count(off) != (2 if paired else 1):
        return False
    tail = events[index+1:]
    reads = [e for e in tail if e.startswith("getLDPowerEnable=")]
    return (len(reads) >= 2 and all(e == "getLDPowerEnable=0" for e in reads)
            and (power is Power.LOW or
                 ("getLDPower=1" in tail and tail[-1] == "LOW restored while disabled")))


class _StoppedWithLaserOff(RuntimeError):
    """The device confirmed OFF even though the point itself failed."""


class _Bridge:
    def __init__(self, dll, mode):
        dll = Path(dll).resolve(strict=True)
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self._messages = Queue()
        self.last_stage = "opening SDK"
        self.timed_out = False
        self.steps = []
        self._proc = subprocess.Popen(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _HOST],
            env=dict(os.environ, RAMAN_SDK_PATH=str(dll), RAMAN_BRIDGE_PATH=str(_SOURCE),
                     RAMAN_MODE=mode, RAMAN_SENSOR_SERIAL=SPECTROMETER),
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
            # Progress is never an acknowledgment and cannot extend a deadline.
            if line.startswith("RAMAN_WAIT "):
                self.last_stage = line.split(" ", 1)[1]
                continue
            if not line.startswith("RAMAN "):
                diagnostics.append(line)
                continue
            message = json.loads(line[6:])
            if "steps" in message:
                self.last_stage = "SDK response received"
                self.steps = message.get("steps") or []
            elif message.get("manual_on") is True:
                self.last_stage = "capture in progress" if message.get("capturing") else "between captures"
                self.steps = ["Live SDK heartbeat. Shutdown not yet confirmed."]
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
        self.timed_out = True
        raise TimeoutError(f"SDK timed out (PID {self._proc.pid}, last report: {self.last_stage}).")

    def request(self, command, cancel, *, timeout=15):
        self.steps = []
        if cancel():
            raise InterruptedError("Acquisition stopped.")
        self._proc.stdin.write(command)
        self._proc.stdin.flush()
        return self.receive(cancel, timeout=timeout)

    def stream(self, power, cancel, guard, enabled, frames, info):
        """Keep the same child and USB handle until the final OFF report.

        Closing stdin is the stop signal, even during SDK startup. Continue
        reading stdout after stopping so an OFF failure cannot be discarded.
        """
        self.steps = []
        guard()
        if cancel():
            raise InterruptedError("Stopped before manual enable.")
        final_index = getattr(frames, "focus_final_index", None)
        terminal_received = False
        dark = power is None
        if final_index is not None:
            plan = frames.plan.validate()
            if (type(final_index) is not int or final_index != plan.exposure_count
                    or power is not plan.preset or info["exposure_us"] != plan.integration_ms * 1000
                    or info["cycle_us"] != (plan.integration_ms + 100) * 1000):
                raise RuntimeError("Auto Focus preset, timing or frame budget changed.")
            command = f"FOCUS_{power.name} {plan.integration_ms} {final_index}"
        else:
            command = "PREVIEW_DARK" if dark else "MANUAL_" + Power.require(power).name
        self._proc.stdin.write((command + "\n").encode("ascii"))
        self._proc.stdin.flush()
        acknowledged = False
        pending = None
        failure = None
        due = None

        def fail(exc):
            nonlocal failure
            # Signal OFF before recording diagnostics. A later SDK exception
            # may bypass the normal return path, so keep the cause separately.
            self.stop()
            if failure is None:
                failure = exc
                if not dark:
                    frames.note_stop("supervision", exc)

        def supervise():
            nonlocal due, pending
            if self._proc.stdin.closed:
                return
            if cancel():
                self.stop()
                return
            if due is None:
                # Poll position while an SDK reply is in flight, including
                # startup. KEEP or FRAME here would be an early command.
                try:
                    guard()
                    if cancel():
                        self.stop()
                except Exception as exc:
                    fail(exc)
                return
            if time.monotonic() < due:
                return
            due = None
            try:
                guard()
                if cancel():
                    self.stop()
                    return
                reply = b"KEEP\n"
                if pending is None:
                    pending = frames.request()
                    if pending is not None:
                        if final_index is not None and (type(pending) is not int or not 1 <= pending <= final_index):
                            raise RuntimeError("Invalid Auto Focus frame number.")
                        reply = b"FRAME_LAST\n" if pending == final_index else b"FRAME\n"
                if cancel():
                    self.stop()
                    return
                if reply in (b"FRAME\n", b"FRAME_LAST\n"):
                    self.last_stage = "frame requested"
                self._proc.stdin.write(reply)
                self._proc.stdin.flush()
            except Exception as exc:
                fail(exc)

        while True:
            message = self.receive(timeout=2.5, supervise=supervise, manual_stop=cancel)
            if final_index is not None and ("focus_frame" in message or message.get("manual_on") is True):
                if (type(message.get("focus_limit")) is not int or message["focus_limit"] != final_index
                        or type(message.get("integration_ms")) is not int
                        or message["integration_ms"] != plan.integration_ms):
                    raise RuntimeError("Auto Focus timing or frame budget readback mismatch.")
            if "focus_frame" in message:
                pixels = message["focus_frame"]
                if (not acknowledged or terminal_received or final_index is None or pending != final_index
                        or message.get("laser_off") is not True or type(message.get("power_code")) is not int
                        or message["power_code"] != power.value[0]
                        or not isinstance(pixels, list) or len(pixels) != 2048
                        or any(type(p) is not int or not 0 <= p <= info["saturation"] for p in pixels)):
                    raise RuntimeError("Unexpected final Auto Focus frame.")
                # The SDK has stopped. Consume its separate shutdown report even
                # when cancellation, a guard or the final spectrum rejects this frame.
                self.stop()
                terminal_received = True
                if failure is None and not cancel():
                    try:
                        guard()
                        if not cancel():
                            frames.receive(pending, pixels, info)
                    except Exception as exc:
                        fail(exc)
                pending = None
                continue
            if message.get("dark_preview" if dark else "manual_on") is not True:
                if message.get("laser_off") is not True or (
                        dark and message.get("dark_preview_done") is not True):
                    raise RuntimeError("Manual shutdown was not acknowledged.")
                if not dark and not clean_manual_off(message.get("steps") or [], power,
                                                     final_focus=terminal_received):
                    raise RuntimeError("Incomplete manual shutdown verification.")
                if failure is not None:
                    raise _StoppedWithLaserOff(f"{str(failure).rstrip('.')}. Final SDK readback OFF.") from failure
                if not acknowledged or not (cancel() or terminal_received):
                    raise _StoppedWithLaserOff("Manual session ended unexpectedly. Final SDK readback OFF.")
                return message
            if (type(message.get("power_code")) is not int
                    or message["power_code"] != (0 if dark else power.value[0])
                    or message.get("manual_on") is not (not dark)
                    or message.get("dark_preview") is not dark or due is not None):
                raise RuntimeError("Invalid detector session acknowledgement.")
            pixels = message.get("frame")
            if message.get("capturing") is not (pending is not None and pixels is None):
                raise RuntimeError("Unexpected detector capture state.")
            if pixels is not None:
                if (pending is None or pending == final_index or not isinstance(pixels, list) or len(pixels) != 2048
                        or any(type(p) is not int or not 0 <= p <= info["saturation"] for p in pixels)):
                    raise RuntimeError("Invalid live detector frame.")
                if failure is None and not cancel():
                    try:
                        guard()
                        if not cancel():
                            frames.receive(pending, pixels, info)
                    except Exception as exc:
                        fail(exc)
                pending = None
            if not acknowledged:
                acknowledged = True
                if failure is None and not self._proc.stdin.closed and not cancel():
                    try:
                        # The approval's encoder snapshot remains binding
                        # until this check succeeds. Never publish ON first.
                        guard()
                        if not cancel():
                            enabled()
                        else:
                            self.stop()
                    except Exception as exc:
                        fail(exc)
            # Shorter supervision interval for externally adjusted axes.
            due = time.monotonic() + (.045 if getattr(frames, "wheel", None) else .15)

    def close(self, failed=False):
        self.stop()
        try:
            if not failed and self.receive(timeout=6).get("closed") is not True:
                raise RuntimeError("The Hamamatsu SDK did not confirm shutdown.")
        finally:
            try:
                # An unanswered command already consumed its deadline. Surface
                # the fault promptly. The reader and SDK lease stay with the child.
                self._proc.wait(timeout=0.25 if self.timed_out else 6)
            except subprocess.TimeoutExpired as error:
                raise TimeoutError(f"SDK PID {self._proc.pid} still running. " + _UNKNOWN) from error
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
                detail = f"{str(error).rstrip('.')}. Shutdown failed. {close_error}"
                if _UNKNOWN not in detail:
                    detail = f"{detail.rstrip('.')}. {_UNKNOWN}"
                raise RuntimeError(detail) from error
            raise
        self._bridge = bridge
        return self

    def verify_off(self):
        """Read the LD enable bit without setting power or taking a frame."""
        self._request(b"VERIFY_OFF\n")

    def configure_integration(self, ms):
        """Configure detector timing while disabled. Verify both SDK values."""
        ms = validate_integration(ms)
        self._request(f"INTEGRATION_MS {ms}\n".encode("ascii"), integration=ms)

    def stationary_once(self, power, *, spectrum):
        """Single-use local operation. The SDK adapter closes after this request."""
        Power.require(power)
        if type(spectrum) is not bool:
            raise ValueError("Select an enable check or one spectrum.")
        command = ("SHOT_" if spectrum else "CHECK_") + power.name + "\n"
        return self._request(command.encode("ascii"), power)

    def preview_dark(self, guard, frames):
        """Exercise detector readout without sending any laser setter."""
        return self._request(None, manual=(guard, lambda: None, frames, self.info))

    def manual_laser(self, power, guard, enabled, frames):
        """The local controller owns the only manual session and its OFF signal."""
        Power.require(power)
        return self._request(None, power, manual=(guard, enabled, frames, self.info))

    def _request(self, command, power=None, *, manual=None, integration=None):
        if self._bridge is None:
            raise RuntimeError("The Hamamatsu spectrometer is not connected.")
        bridge = self._bridge
        try:
            if command == b"DARK\n":
                # Only standalone dark frames block here. Live acquisition
                # keeps its independent short heartbeat even at 10 seconds.
                extra = max(0, self.info.get("exposure_us", 100000) - 100000) / 1000000
                message = bridge.request(command, self.cancel, timeout=15 + extra)
            elif manual is None:
                message = bridge.request(command, self.cancel)
            else:
                message = bridge.stream(power, self.cancel, *manual)
            if message.get("laser_off") is not True:
                raise RuntimeError("Unexpected laser state")
            if integration is not None:
                times = dict(exposure_us=integration * 1000, cycle_us=(integration + 100) * 1000)
                if any(type(message.get(k)) is not int or message[k] != v for k, v in times.items()):
                    raise _StoppedWithLaserOff("Integration or cycle not verified. Final SDK readback OFF.")
                self.info.update(times)
                return
            if manual is not None and power is None and message.get("dark_preview_done") is True:
                return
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
                detail = f"{str(error).rstrip('.')}. Shutdown failed. {close_error}"
                if _UNKNOWN not in detail:
                    detail = f"{detail.rstrip('.')}. {_UNKNOWN}"
                raise RuntimeError(detail) from error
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
