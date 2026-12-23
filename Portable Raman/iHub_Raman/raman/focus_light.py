"""One locally approved, supervised LOW interval for a fixed-XY Z search."""
import json
import os
import threading
import time

from .motion import POLL_MS
from .spectrometer import Power, clean_manual_off
from .workflow import save, timestamp


def verified_low_interval(steps, expected_frames=None):
    """Require one LOW enable, a streaming session and clean OFF evidence in order."""
    if not clean_manual_off(steps, Power.LOW):
        return False
    events = [step.partition(" ms ")[2] for step in steps]
    if events.count("ON command accepted") != 1:
        return False
    count = [e.rsplit(" ", 1)[-1] for e in events if e.startswith("Detector frames completed ")]
    if len(count) != 1 or not count[0].isdecimal():
        return False
    if expected_frames is not None and int(count[0]) != expected_frames:
        return False
    # Require two disabled readings before detector cleanup and a third afterwards.
    off = events.index("OFF command accepted")
    released = events.index("Detector frames completed " + count[0])
    if (events[off+1:released].count("getLDPowerEnable=0") != 2
            or events[released+1:] != ["getLDPowerEnable=0"]):
        return False
    ordered = iter(events)
    return all(event in ordered for event in (
        "getLDPowerEnable=0", "Preset accepted 1", "getLDPower=1", "ON command accepted",
        "Preset reapplied after ON 1", "getLDPower=1", "getLDPowerEnable=1",
        "Manual control active", "OFF command accepted", "getLDPowerEnable=0", "getLDPowerEnable=0"))


def off_history(steps):
    """Summarize evidence for the operator. Never use this to unlock a session."""
    commands = []
    for line in steps:
        if not isinstance(line, str):
            continue
        ms, _, event = line.partition(" ms ")
        if not ms.isdecimal():
            continue
        if event == "OFF command accepted":
            commands.append(dict(at_ms=int(ms), readings=[]))
        elif commands and event.startswith("getLDPowerEnable="):
            last = commands[-1]
            last["readings"].append(dict(delay_ms=int(ms)-last["at_ms"], value=event.split("=")[-1]))
    return commands


def off_summary(steps):
    commands = off_history(steps)
    if not commands or not commands[0]["readings"]:
        return ""
    first = commands[0]["readings"][0]
    if first["value"] != "1":
        return ""
    text = f"SDK still ON {first['delay_ms']} ms after first OFF."
    tail = commands[-1]["readings"]
    if len(commands) > 1 and tail and all(row["value"] == "0" for row in tail):
        text += f" Retry followed by {len(tail)} SDK OFF readings."
    return text


class FocusOffReview(RuntimeError):
    """A retry produced OFF readbacks. The hardware lock still requires local recovery."""


OFF_REVIEW = ("Auto Focus · First OFF read ON. Retry read OFF three times. "
              "Keep the beam enclosed. If uncertain use hardware shutdown immediately. "
              "Verify shutdown on site, then select Verify OFF.")


def retry_readback_only(steps, record):
    """Recognize one recorded shutdown signature for display only, never clearance."""
    mismatch = "Laser OFF not confirmed after enable check (enable=1)"
    if (record.get("stream_error") != f"Hamamatsu {mismatch}. Final SDK readback OFF. Verify at the instrument."
            or record.get("stop_trigger") or record.get("off_verified") is not False):
        return False
    frames = record.get("frames")
    events = [s.partition(" ms ")[2] for s in steps]
    if len(events) > 9 and events[9] == "Auto Focus final frame acquired":
        if frames != record.get("frame_limit"):
            return False
        trigger = "Auto Focus final frame acquired"
    else:
        trigger = "Local control ended"
    return (type(frames) is int and frames > 0 and events == [
        "Manual laser 1", "getLDPowerEnable=0", "Preset accepted 1", "getLDPower=1",
        "ON command accepted", "Preset reapplied after ON 1", "getLDPower=1",
        "getLDPowerEnable=1", "Manual control active", trigger,
        "OFF command accepted", "getLDPowerEnable=1", "ERROR " + mismatch,
        "OFF command accepted", "getLDPowerEnable=0", "getLDPowerEnable=0",
        f"Detector frames completed {frames}", "getLDPowerEnable=0"])


class FocusLight:
    """Single use. The scan thread alone reads Kinesis, the stream thread alone owns the SDK."""

    def __init__(self, folder, plan, cancel, ui_alive, report):
        self.folder, self.plan, self.cancel = folder, plan, cancel
        self.ui_alive, self.report = ui_alive, report
        self.marker = folder.parent / "laser_checks" / "manual_pending.json"
        self.end = threading.Event()
        self.enabled = threading.Event()
        self.wanted = threading.Event()
        self.received = threading.Event()
        self.worker = self.failure = self.pixels = None
        self.last_position = self.last_reply = 0.
        self.deadline = None
        self.acquiring = False
        self.count = 0
        self.focus_final_index = plan.exposure_count
        self.record = dict(operation="Auto Focus", session_id=folder.name, **Power.LOW.metadata,
                           mode="continuous_low", integration_ms=100, optical_output_verified=False,
                           frame_limit=plan.exposure_count, off_verified=False,
                           watchdog_s=plan.light_timeout_s)

    def stopping(self):
        return self.cancel.is_set() or self.end.is_set()

    def observe(self, rows):
        # Kinesis already checks limits, backlash, homing and fixed X/Y on every poll.
        if self.stopping():
            raise InterruptedError("Auto Focus stopped.")
        if not self.acquiring and self.enabled.is_set() and time.monotonic() - self.last_reply >= .8:
            raise RuntimeError("No recent SDK heartbeat. Auto Focus motion stopped.")
        for axis, row in rows.items():
            if (not 0 <= row["age_ms"] < 2 * POLL_MS or row["status_bits"] & 0x2c3
                    or not row["homed"] or not row["enabled"] or row["issues"]
                    or (axis != "Z" and row["moving"])):
                raise RuntimeError(f"Auto Focus lost valid {axis} feedback.")
        if not 0 <= rows["Z"]["counts"] <= self.plan.last_count:
            raise RuntimeError("Z outside the reviewed Auto Focus range.")
        self.last_position = time.monotonic()

    def guard(self):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError("Auto Focus illumination watchdog expired.")
        if not self.ui_alive():
            raise RuntimeError("Auto Focus lost the local control window.")
        if time.monotonic() - self.last_position >= .8:
            raise RuntimeError("Auto Focus lost fresh stage feedback.")

    # These callbacks run on the stream worker. No motor, UI or disk access here.
    def _enabled(self):
        self.last_reply = time.monotonic()
        self.record["sdk_on_utc"] = timestamp()
        self.enabled.set()

    def request(self):
        self.last_reply = time.monotonic()
        if self.wanted.is_set():
            self.wanted.clear()
            return self.count + 1
        return None

    def receive(self, index, pixels, info):
        if index != self.count + 1 or index > self.plan.exposure_count or self.received.is_set():
            raise RuntimeError("Out-of-sequence Auto Focus frame.")
        if max(pixels) >= info["saturation"]:
            raise RuntimeError("Spectrum saturated. Auto Focus stopped.")
        self.last_reply = time.monotonic()
        self.count = index
        self.pixels = pixels
        self.received.set()

    def note_stop(self, reason, error):
        self.cancel.set()
        self.record["stop_trigger"] = str(error)

    def _stream(self, sensor, owner):
        try:
            # Share the validated SDK heartbeat protocol, never the GUI's manual
            # session, wheel permissions, integration time or selected power.
            with owner:
                sensor.manual_laser(Power.LOW, self.guard, self._enabled, self)
                expected = None if self.cancel.is_set() else self.count
                if not self.enabled.is_set() or not verified_low_interval(sensor.last_steps, expected):
                    raise RuntimeError("Incomplete Auto Focus ON/OFF readback or frame count mismatch.")
                if expected == self.focus_final_index and not any(
                        s.endswith(" ms Auto Focus final frame acquired") for s in sensor.last_steps):
                    raise RuntimeError("Missing final Auto Focus frame stop record.")
                self.record["sdk_off_utc"] = timestamp()
        except BaseException as error:
            self.failure = error
            self.cancel.set()

    def _await(self, event, poll, timeout):
        deadline = time.monotonic() + timeout
        while not event.wait(.06):
            if time.monotonic() >= deadline:
                self.end.set()
                raise TimeoutError("Auto Focus detector response timed out.")
            if self.stopping():
                raise InterruptedError("Auto Focus stopped.")
            poll()
        if self.stopping():
            raise InterruptedError("Auto Focus stopped.")
        poll()

    def capture(self, sensor, device, poll):
        """Request a fresh frame only after the motion worker has confirmed arrival."""
        if self.stopping() or self.count >= self.plan.exposure_count:
            raise InterruptedError("Auto Focus stopped before capture.")
        if self.worker is None:
            if sensor.info["exposure_us"] != 100000 or sensor.info["cycle_us"] != 200000:
                raise RuntimeError("Unexpected Auto Focus detector timing.")
            sensor.verify_off()
            poll()
            self.guard()
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.record["requested_utc"] = timestamp()
            self.original = json.dumps(self.record).encode("utf-8")
            with self.marker.open("xb") as pending:
                pending.write(self.original)
                pending.flush()
                os.fsync(pending.fileno())
            poll()
            self.guard()
            self.deadline = time.monotonic() + self.plan.light_timeout_s
            # Transfer cleanup as well as I/O. A stalled SDK must never be closed
            # from the motion thread while another thread is using its handle.
            owner = device.pop_all()
            try:
                self.worker = threading.Thread(target=self._stream, args=(sensor, owner),
                                               name="raman-focus-low")
                self.worker.start()
            except Exception:
                self.worker = None
                owner.close()
                raise
            self._await(self.enabled, poll, 2.5)
            self.report(message="Auto Focus · SDK ON · Continuous Low · Optical output unverified.")
        self.guard()
        self.pixels = None
        self.received.clear()
        self.acquiring = True
        self.wanted.set()
        self._await(self.received, poll, 8.)
        self.acquiring = False
        return self.pixels

    def shutdown(self, sensor):
        """End the stream before return travel, export or any recovery attempt."""
        self.end.set()
        if self.worker is None:
            return
        self.worker.join(timeout=4.)
        if self.worker.is_alive():
            self.cancel.set()
            raise RuntimeError("SDK shutdown timed out. OFF unconfirmed. Use hardware shutdown immediately.")
        final_stop = any(s.endswith(" ms Auto Focus final frame acquired") for s in sensor.last_steps)
        self.record.update(frames=self.count, off_history=off_history(sensor.last_steps),
                           stop_at_final_frame=final_stop)
        if (final_stop and self.count == self.focus_final_index and self.pixels is not None
                and not (self.folder / "point_0001.json").exists()
                and not (self.folder / "rejected_repeat.json").exists()):
            # Preserve a returned frame even if the shutdown fault interrupted
            # the stage check. Never count it as a validated measurement.
            save(self.folder / "unchecked_repeat.json", dict(counts=self.pixels,
                 session_id=self.folder.name, position_verified=False, confirmed=False))
        if self.failure is not None:
            self.record["stream_error"] = str(self.failure)
            if (retry_readback_only(sensor.last_steps, self.record)
                    and self.marker.read_bytes() == self.original):
                raise FocusOffReview(OFF_REVIEW) from self.failure
        try:
            if self.failure is not None:
                raise RuntimeError(f"Auto Focus stream stopped. {self.failure}") from self.failure
            if "sdk_off_utc" not in self.record or self.marker.read_bytes() != self.original:
                raise RuntimeError("Auto Focus shutdown record incomplete or changed.")
            self.record.update(off_verified=True, laser_steps=sensor.last_steps)
            save(self.folder / "illumination.json", self.record)
            self.marker.unlink()
        except Exception as exc:
            raise RuntimeError(f"Auto Focus shutdown needs verification. {exc}") from exc
        self.report(message="Auto Focus · SDK OFF confirmed. Verify shutdown at the instrument.")
