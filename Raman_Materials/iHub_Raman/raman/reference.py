"""Local stationary checks. Never request stage motion."""
from pathlib import Path
import time

from .motion import Kinesis, SERIALS, POLL_MS
from .silicon import analyze
from .spectrometer import Power, Spectrometer
from .workflow import AXIS, DLL, MOTOR, identity, save, timestamp


def stationary(rows, expected=None):
    if set(rows) != set(SERIALS):
        raise RuntimeError("Check all three controllers before taking a reference.")
    counts = {}
    for axis, number in SERIALS.items():
        row = rows[axis]
        if (row["serial"] != number or row["model"].upper() != "KDC101"
                or not row["enabled"] or row["moving"] or row["faults"]
                or (row["status_bits"] & 3) or row["age_ms"] >= 2 * POLL_MS):
            raise RuntimeError(f"Check the {axis} controller. Fresh, stationary feedback is required.")
        counts[axis] = row["counts"]
        if expected is not None and abs(counts[axis] - expected[axis]) > 5:
            raise RuntimeError(f"{axis} position changed. Check the setup before any further exposure.")
    return counts


def manual_laser(folder: Path, expected, deadline, cancel, power, ui_alive, enabled):
    """Local manual control. Only the operator can authorize a new session."""
    Power.require(power)
    folder.mkdir(parents=True, exist_ok=False)
    record = dict(operation=f"Manual {power.name} laser", simulated=False,
                  optical_output_verified=False, reviewed_counts=expected, **power.metadata)
    sensor = Spectrometer(DLL, cancel.is_set)
    try:
        with Kinesis(MOTOR, cancel=cancel) as stage, sensor:
            identity(sensor.info)
            record["instrument_at_open"] = sensor.info
            counts = stationary(stage.status(), expected)
            record["before_counts"] = counts
            if cancel.is_set():
                raise InterruptedError("Manual enable cancelled.")
            if time.monotonic() >= deadline:
                raise RuntimeError("Confirmation expired before manual enable.")
            def guard():
                stationary(stage.status(), counts)
                if "enabled_readback_utc" not in record and time.monotonic() >= deadline:
                    raise RuntimeError("Local approval expired before enable.")
                if not ui_alive():
                    raise RuntimeError("Local control window unavailable.")
            def notify():
                record["enabled_readback_utc"] = timestamp()
                enabled()
            # A crash must leave an unresolved session, even before the first ON readback.
            save(folder.parent / "manual_pending.json", dict(session_id=folder.name,
                 utc=timestamp(), **power.metadata))
            record["started_utc"] = timestamp()
            sensor.manual_laser(power, guard, notify)
            record.update(finished_utc=timestamp(), enable_readback=True,
                          laser_off_readback=True, laser_steps=sensor.last_steps)
            if power is Power.LOW:
                record["low_enable_readback"] = True
            final_rows = stage.status()
            record["after_counts"] = stationary(final_rows, counts)
            checked_at = time.monotonic()
    except Exception as error:
        record.update(utc=timestamp(), reason=str(error), laser_steps=sensor.last_steps)
        try:
            save(folder / "incomplete.json", record)
        except Exception as write_error:
            raise RuntimeError(f"{error}. Could not save diagnostics. {write_error}") from error
        raise
    save(folder / "readback.json", record)
    return final_rows, checked_at


def measure(folder: Path, expected, deadline, cancel, report, power=Power.LOW):
    """Called by the local operator after a time-limited confirmation. No retry."""
    Power.require(power)
    def guard():
        if cancel.is_set():
            raise InterruptedError("Reference check cancelled.")
        if time.monotonic() >= deadline:
            raise RuntimeError("Confirmation expired. Check the setup and review again.")

    guard()
    folder.mkdir(parents=True, exist_ok=False)
    sensor = Spectrometer(DLL, cancel.is_set)
    counts = expected
    operation = "Stationary preflight"
    try:
        with Kinesis(MOTOR, cancel=cancel) as stage, sensor:
            identity(sensor.info)
            counts = stationary(stage.status(), expected)
            guard()
            operation = "Stationary dark"
            baseline = sensor.capture(dark=True)
            save(folder / "dark.json", dict(utc=timestamp(), phase="dark", simulated=False,
                 instrument=sensor.info, shift_cm_1=AXIS, counts=baseline))
            if max(baseline) >= sensor.info["saturation"]:
                raise RuntimeError("Dark frame saturated. No light frame requested.")
            report(message=f"Dark saved. Checking position before one {power.label} exposure.")
            rows = stage.status()
            counts = stationary(rows, expected)
            guard()
            operation = f"Stationary {power.name}"
            started = timestamp()
            raw = (sensor.capture(dark=False) if power is Power.LOW
                   else sensor.stationary_once(power, spectrum=True))
            finished = timestamp()
            operation = "Position and shutdown checks"
            stationary(stage.status(), counts)
        if cancel.is_set():
            raise InterruptedError("Stopped. Verify the instrument.")
    except Exception as error:
        try:
            save(folder / "incomplete.json", dict(utc=timestamp(), operation=operation,
                 **power.metadata, simulated=False, reason=str(error), stage_counts=counts,
                 laser_steps=sensor.last_steps))
        except Exception as write_error:
            raise RuntimeError(f"{error}. Could not save diagnostics. {write_error}") from error
        raise
    frame = dict(phase="stationary", simulated=False, utc=finished, started_utc=started,
                 counts=raw, shift_cm_1=AXIS, stage_counts=counts,
                 homed={a: row["homed"] for a, row in rows.items()},
                 instrument=sensor.info, **power.metadata, laser_off_readback=True, laser_steps=sensor.last_steps)
    save(folder / "stationary.json", frame)
    result = analyze(AXIS, raw, baseline, sensor.info["saturation"])
    save(folder / "screening.json", dict(**result, **power.metadata, axis_source="Legacy Qt scale",
                                        autofocus=False, simulated=False))
    return frame, result
