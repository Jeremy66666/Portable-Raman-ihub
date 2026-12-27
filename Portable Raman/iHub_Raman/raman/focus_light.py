"""One locally approved continuous interval for a Z search or fixed-Z XY scan."""
import json
import math
import os
import re
import threading
import time

from .linked_scan import ScanPlan
from .motion import COUNTS_PER_MM, POLL_MS, POSITION_TOLERANCE
from .spectrometer import (FIRST_OFF_QUERY_MS, FOCUS_FINAL as _FINAL, FOCUS_SWEEP_END,
                           Power, clean_manual_off, first_query_timing,
                           low_reset_events, off_history)
from .workflow import check_light_frame, focus_trace_row, save, timestamp, write_tables


# Minimum from SDK ON acknowledgement to the first FRAME request. This is
# part of the existing illumination budget, not a measurement of optical power.
FIRST_FRAME_WAIT_MS = 500


def _enable_events(power):
    code = Power.require(power).value[0]
    return [f"Manual laser {code}", "getLDPowerEnable=0", f"Preset accepted {code}",
            f"getLDPower={code}", "ON command accepted", f"Preset reapplied after ON {code}",
            f"getLDPower={code}", "getLDPowerEnable=1", "Manual control active"]


_RECHECK = "Auto Focus OFF recheck"
_OFF = "OFF command accepted"
_FIRST = "Auto Focus first OFF query"
_INTERRUPTED = "Auto Focus OFF wait interrupted"


def verified_interval(steps, power, expected_frames=None, *, live=False, cancelled=False, sweep_end=False):
    """Verify the actual reviewed preset, detector release, OFF readings and LOW reset."""
    events = [step.partition(" ms ")[2] for step in steps]
    if (not clean_manual_off(steps, power, final_focus=_FINAL in events, sweep_end=sweep_end)
            or events.count("ON command accepted") != 1):
        return False
    count = [e.rsplit(" ", 1)[-1] for e in events if e.startswith("Detector frames completed ")]
    if len(count) != 1 or not count[0].isdecimal():
        return False
    if expected_frames is not None and int(count[0]) != expected_frames:
        return False
    # Require two disabled readings before detector cleanup and a third afterwards.
    off = events.index(_OFF)
    released = events.index("Detector frames completed " + count[0])
    disabled = "getLDPowerEnable=0"
    tail = [disabled]
    # Old files can be inspected, but cannot authorize a completed live search.
    recheck = _RECHECK in events or (live and _FINAL in events) or sweep_end
    if recheck:
        tail.extend([_RECHECK, disabled])
    paired = events.count(_OFF) == 2
    interrupted = cancelled and _INTERRUPTED in events
    prefix = [_OFF, _INTERRUPTED if interrupted else _FIRST] if paired else []
    if not live and not paired and events[off+1:off+2] == ["Pending detector read stopped"]:
        prefix = ["Pending detector read stopped"]
    if (events[off+1:released] != prefix + [disabled, disabled]
            or events[released+1:] != tail + low_reset_events(power)
            or (paired and not recheck)
            or ((sweep_end or (live and _FINAL in events)) and not cancelled and not paired)):
        return False
    if recheck:
        ending = FOCUS_SWEEP_END if sweep_end else _FINAL
        if events.count(_RECHECK) != 1 or events[:off] != _enable_events(power) + [ending]:
            return False
        stamps = [line.partition(" ms ")[0] for line in steps[off:released+4]]
        if not all(t.isdecimal() for t in stamps):
            return False
        times = list(map(int, stamps))
        if times != sorted(times):
            return False
        # The timestamp immediately before getLDPowerEnable is authoritative.
        # A slow USB reply or a later LOW reset cannot satisfy this check.
        if paired and not interrupted and times[2] - times[0] < FIRST_OFF_QUERY_MS:
            return False
        if not paired and not cancelled and times[-2] - times[0] < FIRST_OFF_QUERY_MS:
            return False
    return events[:9] == _enable_events(power) and off >= 9


def verified_low_interval(steps, expected_frames=None):
    """Keep the Low-only check for archived records."""
    return verified_interval(steps, Power.LOW, expected_frames)


def off_summary(steps):
    commands = off_history(steps)
    timing = first_query_timing(commands)
    attempt = 1 if timing else 0
    if not commands or not commands[attempt]["readings"]:
        return ""
    first = commands[attempt]["readings"][0]
    if first["value"] != "1":
        return ""
    delay = timing.get("first_off_reply_ms", first["delay_ms"])
    text = f"SDK read ON at +{delay} ms after first OFF."
    if timing:
        text += f" Second OFF accepted at +{timing['second_off_ack_ms']} ms, first query at +{timing['first_off_query_ms']} ms."
    tail = commands[-1]["readings"]
    if len(commands) > attempt + 1 and tail and all(row["value"] == "0" for row in tail):
        retry = commands[-1]["at_ms"] - commands[0]["at_ms"]
        text += f" OFF retry accepted at +{retry} ms."
        events = [s.partition(" ms ")[2] for s in steps]
        last = len(events) - 1 - events[::-1].index("OFF command accepted")
        reads = events[last+1:last+5]
        if (len(reads) == 4 and reads[2].startswith("Detector frames completed ")
                and reads[:2] + reads[3:] == ["getLDPowerEnable=0"] * 3):
            times = ", ".join(f"+{retry + row['delay_ms']}" for row in tail[:3])
            text += f" 3 SDK OFF readings at {times} ms."
            if len(tail) > 3:
                text += f" {len(tail)-3} additional OFF readings during reset."
        else:
            text += f" {len(tail)} SDK OFF readings including any reset checks."
    return text


class FocusOffReview(RuntimeError):
    """A retry produced OFF readbacks. The hardware lock still requires local recovery."""


OFF_REVIEW = ("Auto Focus stopped during shutdown. Keep the beam enclosed. "
              "If uncertain use hardware shutdown immediately. Verify shutdown on site, then select Verify OFF.")


def saved_repeat_notice(run):
    """Report only a completed spectral repeat. This never authorizes travel or upload."""
    candidate = run.get("fine_candidate") or {}
    repeat = run.get("repeat_evidence") or {}
    z = candidate.get("confirmed_z_mm")
    snr = candidate.get("repeat_snr")
    if (run.get("operation") != "Auto Focus shutdown" or run.get("simulated") is not False
            or run.get("scan_error") or run.get("focus_note") or run.get("unchecked_repeat") is not False
            or run.get("repeat_saved") != 1 or repeat.get("source") != "point_0001.json"
            or repeat.get("phase") != "point" or repeat.get("detected") is not True
            or not all(type(x) in (int, float) and math.isfinite(x) for x in (z, snr))
            or z != repeat.get("z_mm") or snr != repeat.get("snr")):
        return ""
    return f"Spectral repeat passed at Z {z:.5f} mm (SNR {snr:.1f}). Local data only. Z not parked."


def retry_readback_only(steps, record):
    """Recognize an isolated ON readback fault for local review, never clearance."""
    mismatch = "Laser OFF not confirmed after enable check (enable=1)"
    events = [s.partition(" ms ")[2] for s in steps]
    failed = [_OFF, "getLDPowerEnable=1", "ERROR " + mismatch]
    if _FIRST in events:
        failed[1:1] = [_OFF, _FIRST]
    elif events.count(_OFF) == 3:
        second = "Laser OFF not confirmed during shutdown (enable=1)"
        failed += ["OFF command accepted", "getLDPowerEnable=1", "ERROR " + second]
        mismatch += " | cleanup: " + second
    if (record.get("stream_error") != f"Hamamatsu {mismatch}. Final SDK readback OFF. Verify at the instrument."
            or record.get("stop_trigger") or record.get("off_verified") is not False):
        return False
    frames = record.get("frames")
    if len(events) > 9 and events[9] == _FINAL:
        if frames != record.get("frame_limit"):
            return False
        trigger = _FINAL
    else:
        trigger = "Local control ended"
    power = Power.__members__.get(record.get("power", "LOW"))
    if power is None or record.get("power_code", 1) != power.value[0]:
        return False
    # On an error the adapter reports steps after restoring custom timing.
    timing = ["getLDPowerEnable=0"] * 2 if record.get("integration_ms", 100) != 100 else []
    return (type(frames) is int and frames > 0 and events == _enable_events(power) + [trigger] + failed + [
        "OFF command accepted", "getLDPowerEnable=0", "getLDPowerEnable=0",
        f"Detector frames completed {frames}", "getLDPowerEnable=0"] + low_reset_events(power) + timing)


def export_recovered_focus(root, original):
    """After local Verify OFF, recover data only. Never resume a hardware job."""
    pending = json.loads(original)
    sid = pending.get("session_id")
    if (pending.get("operation") != "Auto Focus" or not isinstance(sid, str)
            or not re.fullmatch(r"raman_\d{8}_\d{6}_[a-f0-9]{8}", sid)):
        return ""
    folder = root / sid
    run = json.loads((folder / "incomplete.json").read_bytes())
    light = run["illumination"]
    notice = saved_repeat_notice(run)
    if (not notice or run["status"] != "FAILED" or not run["shutdown_error"]
            or any(light.get(k) != v for k, v in pending.items())
            or not retry_readback_only(run["laser_steps"], light)
            or not light.get("stop_at_final_frame")):
        return ""
    def load(name, phase, index=None):
        data = json.loads((folder / name).read_bytes())
        if (data["session_id"] != sid or data["simulated"] is not False
                or data["integration_ms"] != light["integration_ms"] or len(data["counts"]) != 2048
                or (phase and (data["phase"] != phase or data["power"] != light["power"]
                               or data["stream_frame"] != index))):
            raise ValueError(f"Check the recorded frame {name}.")
        return data
    coarse, count = run["coarse_saved"], light["frames"]
    if not (coarse == run["coarse_planned"] and 5 <= coarse <= 501
            and run["fine_saved"] == 11 and count == coarse + 12):
        raise ValueError("Incomplete search records.")
    dark = load("dark.json", None)
    point = load("point_0001.json", "point", count)
    repeat = focus_trace_row("point_0001.json", point)
    if (repeat != run["repeat_evidence"] or point["confirmation"]["confirmed"] is not True
            or len(dark["shift_cm_1"]) != 2048 or dark["laser"] != "OFF"):
        raise ValueError("Check the repeat and dark reference.")
    trace = []
    for i in range(1, count):
        name = f"focus_{i:04d}.json"
        trace.append(focus_trace_row(name, load(name, "coarse" if i <= coarse else "fine", i)))
    output = root / "_review" / sid
    output.mkdir(parents=True, exist_ok=True)
    write_tables(output, trace + [repeat], dark["shift_cm_1"], dark["counts"], [point])
    return f"{notice} Review CSVs in _review/{sid}. No upload."


class FocusLight:
    """Single use. The scan thread alone reads Kinesis, the stream thread alone owns the SDK."""

    def __init__(self, folder, plan, cancel, ui_alive, report):
        self.folder, self.plan, self.cancel = folder, plan, cancel
        self.xy = isinstance(plan, ScanPlan)
        self.label = plan.label if self.xy else "Auto Focus"
        self.held_counts = {}
        self.ui_alive, self.report = ui_alive, report
        self.marker = folder.parent / "laser_checks" / "manual_pending.json"
        self.end = threading.Event()
        self.finish_sweep = threading.Event()
        self.enabled = threading.Event()
        self.wanted = threading.Event()
        self.received = threading.Event()
        self.worker = self.failure = self.pixels = None
        self.last_position = self.last_reply = 0.
        self._on_at = None
        self.deadline = None
        self.acquiring = False
        self.count = 0
        self.focus_final_index = plan.exposure_count
        self.record = dict(operation=plan.operation if self.xy else "Auto Focus",
                           session_id=folder.name, **plan.preset.metadata,
                           mode=plan.illumination_mode, integration_ms=plan.integration_ms, optical_output_verified=False,
                           frame_limit=plan.exposure_count, off_verified=False,
                           watchdog_s=plan.light_timeout_s, first_frame_wait_ms=FIRST_FRAME_WAIT_MS)

    def stopping(self):
        return self.cancel.is_set() or self.end.is_set()

    def arrived(self, axis, measured_mm):
        """Only a completed, commanded move can replace a stationary XY reference."""
        if not self.xy or axis not in ("X", "Y"):
            raise RuntimeError("Unexpected XY arrival.")
        self.held_counts[axis] = round(measured_mm * COUNTS_PER_MM)

    def observe(self, rows, *, active=None, baseline=None, target=None):
        """Only the commanded axis may move while the stream is open."""
        if self.stopping():
            raise InterruptedError(f"{self.label} stopped.")
        if not self.acquiring and self.enabled.is_set() and time.monotonic() - self.last_reply >= .8:
            raise RuntimeError(f"No recent SDK heartbeat. {self.label} motion stopped.")
        if self.xy and active not in (None, "X", "Y"):
            raise RuntimeError("Only reviewed XY motion is allowed.")
        for axis in "XYZ":
            row = rows[axis]
            if (not 0 <= row["age_ms"] < 2 * POLL_MS or row["status_bits"] & 0x2c3
                    or not row["homed"] or not row["enabled"] or row["issues"]
                    or (axis != (active if self.xy else "Z") and row["moving"])):
                raise RuntimeError(f"{self.label} lost valid {axis} feedback.")
            if self.xy:
                lo, hi = self.plan.limits[axis]
                count = row["counts"]
                if not lo <= count / COUNTS_PER_MM <= hi:
                    raise RuntimeError(f"{axis} outside reviewed scan limits.")
                if axis != active:
                    # Keep the original stationary reference between steps so
                    # slow drift cannot accumulate through repeated snapshots.
                    reference = self.held_counts.setdefault(axis, count)
                    if abs(count - reference) > 5:
                        raise RuntimeError(f"Unexpected {axis} movement during XY scan.")
                else:
                    before = baseline[axis]["counts"]
                    end = round(target * COUNTS_PER_MM)
                    margin = POSITION_TOLERANCE + abs(baseline[axis]["backlash_counts"])
                    if not min(before, end) - margin <= count <= max(before, end) + margin:
                        raise RuntimeError(f"{axis} left the reviewed segment.")
        if not self.xy and not 0 <= rows["Z"]["counts"] <= self.plan.last_count:
            raise RuntimeError("Z outside the reviewed Auto Focus range.")
        self.last_position = time.monotonic()

    def guard(self):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError(f"{self.label} illumination watchdog expired.")
        if not self.ui_alive():
            raise RuntimeError(f"{self.label} lost the local control window.")
        if time.monotonic() - self.last_position >= .8:
            raise RuntimeError(f"{self.label} lost fresh stage feedback.")

    # These callbacks run on the stream worker. No motor, UI or disk access here.
    def _enabled(self):
        self._on_at = self.last_reply = time.monotonic()
        self.record["sdk_on_utc"] = timestamp()
        self.enabled.set()

    def request(self):
        self.last_reply = time.monotonic()
        if self.wanted.is_set() and not self.stopping():
            self.wanted.clear()
            if self.count == 0:
                self.record["first_frame_request_after_on_ms"] = int((self.last_reply - self._on_at) * 1000)
            return self.count + 1
        return None

    def receive(self, index, pixels, info):
        if index != self.count + 1 or index > self.plan.exposure_count or self.received.is_set():
            raise RuntimeError(f"Out-of-sequence {self.label} frame.")
        check_light_frame(pixels, info, fixed_xy=self.xy, label=self.label)
        self.last_reply = time.monotonic()
        self.count = index
        self.pixels = pixels
        self.received.set()

    def note_stop(self, reason, error):
        # The SDK can report a second failure while responding to a local stop.
        self.record.setdefault("stop_trigger", str(error))
        self.cancel.set()

    def _stream(self, sensor, owner):
        try:
            # Share the validated SDK heartbeat protocol, never the GUI's manual
            # session, wheel permissions, integration time or selected power.
            with owner:
                sensor.manual_laser(self.plan.preset, self.guard, self._enabled, self)
                cancelled = self.cancel.is_set()
                expected = None if cancelled else self.count
                sweep_end = self.finish_sweep.is_set()
                if cancelled and sweep_end:
                    # Stop may have closed stdin before the sweep request was sent.
                    sweep_end = any(s.endswith(" ms " + FOCUS_SWEEP_END) for s in sensor.last_steps)
                if not self.enabled.is_set() or not verified_interval(
                        sensor.last_steps, self.plan.preset, expected, live=True,
                        cancelled=cancelled, sweep_end=sweep_end):
                    raise RuntimeError(f"Incomplete {self.label} ON/OFF readback or frame count mismatch.")
                if expected == self.focus_final_index and not any(
                        s.endswith(" ms " + _FINAL) for s in sensor.last_steps):
                    raise RuntimeError(f"Missing final {self.label} frame stop record.")
                self.record["sdk_off_utc"] = timestamp()
        except BaseException as error:
            self.failure = error
            self.cancel.set()

    def _await(self, event, poll, timeout):
        deadline = time.monotonic() + timeout
        while not event.wait(.06):
            if time.monotonic() >= deadline:
                self.end.set()
                raise TimeoutError(f"{self.label} detector response timed out.")
            if self.stopping():
                raise InterruptedError(f"{self.label} stopped.")
            poll()
        if self.stopping():
            raise InterruptedError(f"{self.label} stopped.")
        poll()

    def _wait_before_first_frame(self, poll):
        # Keep the stage stationary and the SDK exchanging KEEP messages.
        # Leave acquiring false so the heartbeat check also covers this wait.
        ready_at = self._on_at + FIRST_FRAME_WAIT_MS / 1000
        while True:
            if self.stopping():
                raise InterruptedError(f"{self.label} stopped before first frame.")
            self.guard()
            remaining = ready_at - time.monotonic()
            if remaining <= 0:
                return
            if not self.end.wait(min(.06, remaining)):
                poll()

    def capture(self, sensor, device, poll):
        """Request a fresh frame only after the motion worker has confirmed arrival."""
        if self.stopping() or self.count >= self.plan.exposure_count:
            raise InterruptedError(f"{self.label} stopped before capture.")
        if self.worker is None:
            ms = self.plan.integration_ms
            if sensor.info["exposure_us"] != ms * 1000 or sensor.info["cycle_us"] != (ms + 100) * 1000:
                raise RuntimeError(f"Unexpected {self.label} detector timing.")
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
                                               name="raman-focus")
                self.worker.start()
            except Exception:
                self.worker = None
                owner.close()
                raise
            self._await(self.enabled, poll, 2.5)
            self.report(message=f"{self.label} · SDK ON · Continuous {self.plan.settings_label} · "
                                f"First frame in ≥{FIRST_FRAME_WAIT_MS} ms · Optical output unverified.")
            self._wait_before_first_frame(poll)
        self.guard()
        self.pixels = None
        self.received.clear()
        self.acquiring = True
        self.wanted.set()
        self._await(self.received, poll, 8. + (self.plan.integration_ms - 100) / 1000)
        self.acquiring = False
        if self.count == 1:
            elapsed = self.record["first_frame_request_after_on_ms"]
            self.report(message=f"{self.label} · First frame requested +{elapsed} ms after SDK ON.")
        return self.pixels

    def shutdown(self, sensor, *, unconfirmed=False):
        """End the stream before return travel, export or any recovery attempt."""
        # A negative focus decision is a planned end only between complete
        # sweeps. A rejected repeat already used FRAME_LAST. Abort always wins.
        if (unconfirmed and not self.xy and not self.stopping() and not self.acquiring
                and self.count in (self.plan.intervals + 1, self.focus_final_index - 1)):
            self.finish_sweep.set()
        else:
            self.end.set()
        if self.worker is None:
            return
        self.worker.join(timeout=4.)
        self.end.set()
        if self.worker.is_alive():
            self.cancel.set()
            raise RuntimeError("SDK shutdown timed out. OFF unconfirmed. Use hardware shutdown immediately.")
        final_stop = any(s.endswith(" ms " + _FINAL) for s in sensor.last_steps)
        self.record.update(frames=self.count, off_history=off_history(sensor.last_steps),
                           stop_at_final_frame=final_stop)
        if self.finish_sweep.is_set():
            self.record["sweep_end_requested"] = True
        timing = first_query_timing(self.record["off_history"])
        self.record.update(timing)
        if (not self.xy and final_stop and self.count == self.focus_final_index and self.pixels is not None
                and not (self.folder / "point_0001.json").exists()
                and not (self.folder / "rejected_repeat.json").exists()):
            # Preserve a returned frame even if the shutdown fault interrupted
            # the stage check. Never count it as a validated measurement.
            save(self.folder / "unchecked_repeat.json", dict(counts=self.pixels,
                 session_id=self.folder.name, position_verified=False, confirmed=False,
                 **self.plan.preset.metadata, integration_ms=self.plan.integration_ms))
        if self.failure is not None:
            self.record["stream_error"] = str(self.failure)
            if (not self.xy and retry_readback_only(sensor.last_steps, self.record)
                    and self.marker.read_bytes() == self.original):
                raise FocusOffReview(f"{OFF_REVIEW} {off_summary(sensor.last_steps)}") from self.failure
        try:
            if self.failure is not None:
                raise RuntimeError(f"{self.label} stream stopped. {self.failure}") from self.failure
            if "sdk_off_utc" not in self.record or self.marker.read_bytes() != self.original:
                raise RuntimeError(f"{self.label} shutdown record incomplete or changed.")
            note = ""
            if timing:
                reads = self.record["off_history"][1]["readings"]
                recheck = timing["second_off_ack_ms"] + reads[3]["delay_ms"]
                self.record["off_recheck_reply_ms"] = recheck
                note = (f" Second OFF accepted at +{timing['second_off_ack_ms']} ms."
                        f" First query +{timing['first_off_query_ms']} ms,"
                        f" OFF reply +{timing['first_off_reply_ms']} ms,"
                        f" fourth OFF +{recheck} ms.")
            self.record.update(off_verified=True, laser_steps=sensor.last_steps)
            save(self.folder / "illumination.json", self.record)
            self.marker.unlink()
        except Exception as exc:
            raise RuntimeError(f"{self.label} shutdown needs verification. {exc}") from exc
        self.report(message=f"{self.label} · SDK OFF confirmed.{note} Verify shutdown at the instrument.")
