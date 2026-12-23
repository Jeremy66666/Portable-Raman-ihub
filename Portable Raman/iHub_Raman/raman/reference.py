"""Local acquisition guards. Never request stage motion."""
from pathlib import Path
import time

from .motion import Kinesis, SERIALS, POLL_MS, software_limits
from .spectrometer import Power, Spectrometer
from .workflow import DLL, MOTOR, identity, save, timestamp


def _healthy_counts(rows):
    if set(rows) != set(SERIALS):
        raise RuntimeError("Check all three controllers before taking a reference.")
    counts = {}
    for axis, number in SERIALS.items():
        row = rows[axis]
        if row["serial"] != number or row["model"].upper() != "KDC101" or not row["enabled"] or row["faults"]:
            raise RuntimeError(f"Check the {axis} controller and drive status.")
        if not 0 <= row["age_ms"] < 2 * POLL_MS:
            raise RuntimeError(f"{axis} feedback stale ({row['age_ms']} ms). Check USB.")
        if row["status_bits"] & 3:
            raise RuntimeError(f"{axis} controller hardware limit active.")
        counts[axis] = row["counts"]
    return counts


def stationary(rows, expected=None):
    counts = _healthy_counts(rows)
    for axis, row in rows.items():
        if row["moving"] or (expected is not None and abs(counts[axis] - expected[axis]) > 5):
            raise RuntimeError(f"{axis} position changed or still moving.")
    return counts


def read_manual_position(cancel):
    """Refresh all three encoders for the local XYZ review without initiating motion."""
    with Kinesis(MOTOR, cancel=cancel) as stage, Spectrometer(DLL, cancel.is_set) as sensor:
        identity(sensor.info)
        sensor.verify_off()
        first = stationary(stage.status())
        if cancel.wait(2 * POLL_MS / 1000):
            raise InterruptedError("Position check cancelled.")
        rows = stage.status()
        stationary(rows, first)
        sensor.verify_off()
        checked = time.monotonic()
    return rows, sensor.info.copy(), checked


def calibration_pair(folder, expected, deadline, cancel, ui_alive, marker):
    """One locally approved dark/Low pair at fixed encoders. No motion or retry."""
    folder.mkdir(parents=True, exist_ok=False)
    sensor = Spectrometer(DLL, cancel.is_set)
    record = dict(operation="Stationary calibration", simulated=False, reviewed_counts=expected,
                  optical_output_verified=False, **Power.LOW.metadata)
    def guard():
        if cancel.is_set():
            raise InterruptedError("Calibration stopped.")
        if time.monotonic() >= deadline or not ui_alive():
            raise RuntimeError("Local calibration confirmation expired or window unavailable.")
        rows = stage.status()
        if software_limits(rows):
            raise RuntimeError("Check the stage limits before calibration.")
        stationary(rows, expected)
        return rows
    try:
        with Kinesis(MOTOR, cancel=cancel) as stage, sensor:
            identity(sensor.info)
            record["instrument"] = sensor.info
            guard()
            sensor.verify_off()
            dark = sensor.capture(dark=True)
            if max(dark) >= sensor.info["saturation"]:
                raise RuntimeError("Dark frame saturated. No light frame requested.")
            record["dark_counts"] = dark
            record["utc"] = timestamp()
            guard()
            # An unverified shutdown, including loss of the station, must use
            # the same persistent OFF recovery path as manual operation.
            marker.parent.mkdir(parents=True, exist_ok=True)
            if marker.exists():
                raise RuntimeError("Unresolved laser session. Check shutdown.")
            save(marker, dict(session_id=folder.name, utc=timestamp(), operation="Calibration",
                              **Power.LOW.metadata))
            guard()
            raw = sensor.stationary_once(Power.LOW, spectrum=True)
            record.update(counts=raw, laser_off_readback=True, laser_steps=sensor.last_steps)
            rows = stage.status()
            record["after_counts"] = stationary(rows, expected)
            if software_limits(rows):
                raise RuntimeError("Stage limit changed during calibration.")
            checked = time.monotonic()
        marker.unlink()
        if cancel.is_set():
            raise InterruptedError("Calibration stopped.")
        return record, rows, checked
    except Exception as exc:
        save(folder/"incomplete.json", dict(record, reason=str(exc), laser_steps=sensor.last_steps))
        raise


def manual_laser(folder: Path, expected, deadline, cancel, power, ui_alive, enabled, frames):
    """Local manual control. Only the operator can authorize a new session."""
    Power.require(power)
    folder.mkdir(parents=True, exist_ok=False)
    record = dict(operation=f"Manual {power.name} laser", simulated=False,
                  optical_output_verified=False, reviewed_counts=expected, **power.metadata,
                  mode="manual_xyz", motor_commands=False, integration_ms=frames.integration_ms,
                  monitor_session=False)
    rejected_rows = None
    def log_rejection():
        if rejected_rows is not None:
            keys = ("counts", "homed", "moving", "age_ms", "status_bits", "faults", "issues")
            record["rejected_axes"] = {a:{k:row.get(k) for k in keys} for a,row in rejected_rows.items()}
    sensor = Spectrometer(DLL, cancel.is_set)
    try:
        with Kinesis(MOTOR, cancel=cancel) as stage, sensor:
            identity(sensor.info)
            if frames.wheel is None:
                raise RuntimeError("Manual XYZ limits are required.")
            sensor.configure_integration(frames.integration_ms)
            record["instrument_at_open"] = sensor.info.copy()
            initial = stage.status()
            counts = stationary(initial, expected)
            frames.observe(initial, fixed=True)
            record.update(limits_mm=frames.wheel.plan.bounds(), local_wheel_review=True)
            record["before_counts"] = counts
            if cancel.is_set():
                raise InterruptedError("Manual enable cancelled.")
            if time.monotonic() >= deadline:
                raise RuntimeError("Confirmation expired before manual enable.")
            def guard():
                nonlocal rejected_rows
                if "enabled_readback_utc" not in record and time.monotonic() >= deadline:
                    raise RuntimeError("Local approval expired before enable.")
                if not ui_alive():
                    raise RuntimeError("Local control window unavailable.")
                rows = stage.status()
                try:
                    frames.observe(rows, fixed="enabled_readback_utc" not in record)
                except Exception:
                    # Preserve only the rejected sample. Do no I/O before OFF.
                    rejected_rows = rows
                    raise
            def notify():
                record["enabled_readback_utc"] = timestamp()
                enabled()
            # A cancelled USB open must not create an unresolved emission marker.
            # The stream checks again after the marker, before the first ON command.
            if cancel.is_set() or not ui_alive():
                raise InterruptedError("Manual start cancelled before enable.")
            # A crash must leave an unresolved session, even before the first ON readback.
            save(folder.parent / "manual_pending.json", dict(session_id=folder.name,
                 utc=timestamp(), **power.metadata))
            record["started_utc"] = timestamp()
            sensor.manual_laser(power, guard, notify, frames)
            record["detector_frames"] = frames.count
            record["stop_trigger"] = frames.stop_trigger
            record.update(finished_utc=timestamp(), enable_readback=True,
                          laser_off_readback=True, laser_steps=sensor.last_steps)
            if power is Power.LOW:
                record["low_enable_readback"] = True
            final_rows = stage.status()
            frames.observe(final_rows)
            record["after_counts"] = {a:r["counts"] for a,r in final_rows.items()}
            record["moving_after_off"] = [a for a,r in final_rows.items() if r["moving"]]
            checked_at = time.monotonic()
    except Exception as error:
        record.update(utc=timestamp(), reason=str(error), laser_steps=sensor.last_steps,
                      detector_frames=frames.count, stop_trigger=frames.stop_trigger)
        log_rejection()
        try:
            save(folder / "incomplete.json", record)
        except Exception as write_error:
            raise RuntimeError(f"{error}. Could not save diagnostics. {write_error}") from error
        raise
    # Both device context managers have now verified their normal cleanup.
    save(folder / "readback.json", record)
    return final_rows, checked_at
