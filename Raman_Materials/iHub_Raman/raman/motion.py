"""KDC101 via the x64 Kinesis C API. A single worker owns the three controllers.

Opening starts readback only. Home is an explicit single-axis request. No
enabling, setting changes or automatic retries. Coordinates are absolute
controller counts from the established zero.
"""

import ctypes as c
import math
import os
import threading
import time
from functools import partial
from pathlib import Path

from .devices import SERIALS


# RamanAutofocusTest.cpp and line_scan_plan.h for this particular apparatus.
# Verify the *stages* and this scale locally before enabling movement.
COUNTS_PER_MM = 34700
# Outermost historical commands, not the physical or safe travel of a stage.
# In particular 20 mm was a single old positioning move, not a focus target.
LEGACY_MAX_MM = {"X": 24.0, "Y": 24.0, "Z": 20.0}
UNSET_STAGE_LIMITS = (-2147483648, 2147483647)
POLL_MS = 100
STALE_MS = 750
POSITION_TOLERANCE = 35  # counts, about 1 um at the legacy scale


class MotionError(RuntimeError):
    pass


def _load(dll_dir):
    if os.name != "nt" or c.sizeof(c.c_void_p) != 8:
        raise MotionError("Kinesis requires Windows x64 and 64-bit Python.")
    root = Path(dll_dir).resolve()
    # Signatures from Thorlabs.MotionControl.KCube.DCServo.h (__cdecl).
    s, i, b, rc = c.c_char_p, c.c_int32, c.c_bool, c.c_short
    word, dword = c.c_uint16, c.c_uint32
    w, d = c.POINTER(word), c.POINTER(dword)
    signatures = {
        "TLI_BuildDeviceList": (rc,),
        "TLI_GetDeviceListByTypeExt": (rc, s, dword, i),
        "CC_Open": (rc, s),
        "CC_Close": (None, s),
        "CC_StartPolling": (b, s, i),
        "CC_StopPolling": (None, s),
        "CC_EnableLastMsgTimer": (None, s, b, i),
        "CC_TimeSinceLastMsgReceived": (b, s, c.POINTER(c.c_int64)),
        "CC_GetHardwareInfo": (rc, s, s, dword, w, w, s, dword, d, w, w),
        "CC_RequestSettings": (rc, s),
        "CC_GetStageAxisMinPos": (i, s),
        "CC_GetStageAxisMaxPos": (i, s),
        "CC_GetMotorTravelMode": (i, s),
        "CC_GetMotorParamsExt": (rc, s, *([c.POINTER(c.c_double)] * 3)),
        "CC_GetBacklash": (i, s),
        "CC_GetPosition": (i, s),
        "CC_GetStatusBits": (dword, s),
        "CC_ClearMessageQueue": (None, s),
        "CC_MessageQueueSize": (i, s),
        "CC_GetNextMessage": (b, s, w, w, d),
        "CC_CanHome": (b, s),
        "CC_Home": (rc, s),
        "CC_MoveToPosition": (rc, s, i),
        "CC_StopImmediate": (rc, s),
    }
    try:
        with os.add_dll_directory(str(root)):
            ftdi = root / "ftd2xx.dll"
            driver = c.CDLL(str(ftdi)) if ftdi.is_file() else None
            dll = c.CDLL(str(root / "Thorlabs.MotionControl.KCube.DCServo.dll"))
            dll._ftdi = driver
        for name, (result, *args) in signatures.items():
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = result, args
        return dll
    except (OSError, AttributeError) as exc:
        raise MotionError(
            f"Could not load Kinesis from {root}. Check DCServo, DeviceManager, "
            f"the x64 FTDI driver and the x64 VC++ runtime. {exc}"
        ) from exc


def _ok(result, action):
    if result != 0:
        raise MotionError(f"{action} failed with Kinesis error {result}.")


def _number(value):
    if (type(value) not in (int, float) or not 0 <= value <= 2147483647
            or not math.isfinite(value)):
        raise MotionError(f"Expected a finite number between 0 and 2147483647. Received {value!r}.")
    return float(value)


def _axis_limits(axis, pair):
    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
        raise MotionError(f"Set the {axis} limits as [minimum, maximum] in mm.")
    lo, hi = map(_number, pair)
    if lo >= hi:
        raise MotionError(f"The {axis} lower limit must be below the upper limit.")
    if hi > LEGACY_MAX_MM[axis]:
        raise MotionError(f"The {axis} software limits exceed the legacy range of 0 to {LEGACY_MAX_MM[axis]:g} mm.")
    return lo, hi


def _limits(limits):
    if limits is None:
        return {}
    if not isinstance(limits, dict) or limits.keys() != SERIALS.keys():
        raise MotionError("Specify safe travel limits in mm for X, Y and Z.")
    return {a: _axis_limits(a, pair) for a, pair in limits.items()}


def _target_counts(axis, row, mm, limits):
    target = round(mm * COUNTS_PER_MM)
    lo, hi = limits
    if not (lo <= mm <= hi and lo <= target / COUNTS_PER_MM <= hi):
        raise MotionError(f"The {axis} target is outside the safe travel limits.")
    if target != row["counts"]:
        # Do not change the user's backlash configuration. Allow for its excursion.
        margin = abs(row["backlash_counts"])
        if (target - margin) / COUNTS_PER_MM < lo or (target + margin) / COUNTS_PER_MM > hi:
            raise MotionError(f"The {axis} backlash compensation could exceed the safe travel limits.")
    return target


class Kinesis:
    """One active move at a time. Cancel from another thread via cancel.set()."""

    def __init__(self, dll_dir, limits=None, cancel=None, timeout=30.0):
        self._limits = _limits(limits)
        self.cancel = cancel if cancel is not None else threading.Event()
        self.timeout = _number(timeout)
        if self.timeout <= 0:
            raise MotionError("The motion timeout must be positive.")
        self._dll = _load(dll_dir)
        self._opened = {}
        self._polling = set()
        self._models = {}
        self._params = {}
        self._fault = False

    def enumerate(self):
        """Only discover type 27 controllers. Never open or move one here."""
        if self._opened:
            raise MotionError("Close this app's motor connections before listing devices.")
        buf = c.create_string_buffer(4096)
        _ok(self._dll.TLI_BuildDeviceList(), "TLI_BuildDeviceList")
        _ok(self._dll.TLI_GetDeviceListByTypeExt(buf, len(buf), 27),
            "TLI_GetDeviceListByTypeExt")
        return [x.strip() for x in buf.value.decode("ascii").split(",") if x.strip()]

    def _model(self, serial):
        model, notes = c.create_string_buffer(32), c.create_string_buffer(128)
        kind, channels, hw, mod = (c.c_uint16() for _ in range(4))
        fw = c.c_uint32()
        _ok(self._dll.CC_GetHardwareInfo(
            serial, model, len(model), c.byref(kind), c.byref(channels),
            notes, len(notes), c.byref(fw), c.byref(hw), c.byref(mod)),
            f"{serial.decode()} CC_GetHardwareInfo")
        return model.value.decode("ascii", "replace").strip()

    def _motor_params(self, serial):
        """Read the SDK's conversion parameters. These do not identify a stage."""
        steps, gear, pitch = (c.c_double() for _ in range(3))
        rc = self._dll.CC_GetMotorParamsExt(serial, c.byref(steps), c.byref(gear),
                                             c.byref(pitch))
        # An uninitialized DLL profile can return success with garbage doubles.
        # Broad sanity checks for these linear stages, not calibration data.
        invalid = {"result": rc, "counts_per_unit": None, "reason": "invalid_parameters"}
        if rc or not (1 <= steps.value <= 1e7 and 0.01 <= gear.value <= 1e4
                      and 1e-4 <= pitch.value <= 1e3):
            return invalid
        scale = steps.value * gear.value / pitch.value
        if not 1 < scale <= 1e7:
            return invalid
        return dict(result=rc, steps_per_rev=steps.value, gearbox_ratio=gear.value,
                    pitch=pitch.value, counts_per_unit=scale)

    def _wait(self, seconds=0):
        if self.cancel.wait(seconds):
            raise MotionError("Motor operation canceled.")

    def connect(self):
        found = self.enumerate()
        missing = [f"{a}={s}" for a, s in SERIALS.items() if found.count(s) != 1]
        if missing:
            raise MotionError(f"Missing or duplicate KDC101 serial numbers ({', '.join(missing)}). "
                              "Check the FTDI driver and close other apps using the controllers.")
        try:
            for axis, number in SERIALS.items():
                self._wait()
                serial = number.encode("ascii")
                _ok(self._dll.CC_Open(serial), f"{axis} {number} CC_Open")
                self._opened[axis] = serial
                self._dll.CC_EnableLastMsgTimer(serial, True, STALE_MS)
                if not self._dll.CC_StartPolling(serial, POLL_MS):
                    raise MotionError(f"Could not start position polling for {axis} ({number}).")
                self._polling.add(axis)
                _ok(self._dll.CC_RequestSettings(serial), f"{axis} CC_RequestSettings")
            self._wait(1.0)  # asynchronous settings and initial status replies
            for axis, serial in self._opened.items():
                self._models[axis] = self._model(serial)
            self.status()
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        errors = []
        for axis, serial in reversed(list(self._opened.items())):
            try:
                if axis in self._polling:
                    self._dll.CC_StopPolling(serial)
            except Exception as exc:
                errors.append(str(exc))
            try:
                self._dll.CC_Close(serial)
            except Exception as exc:
                errors.append(str(exc))
        self._opened.clear()
        self._polling.clear()
        self._models.clear()
        self._params.clear()
        if errors:
            raise MotionError("Failed to close motor connections. " + ", ".join(errors))

    __enter__ = connect

    def __exit__(self, *args):
        self.close()

    def _read(self, axis, serial):
        dll = self._dll
        age = c.c_int64()
        if (not dll.CC_TimeSinceLastMsgReceived(serial, c.byref(age))
                or not 0 <= age.value <= STALE_MS):
            raise MotionError(f"The {axis} controller timed out. Check power and USB connections.")
        bits = dll.CC_GetStatusBits(serial)
        count = dll.CC_GetPosition(serial)
        low = dll.CC_GetStageAxisMinPos(serial)
        high = dll.CC_GetStageAxisMaxPos(serial)
        model = self._models[axis]
        mode = dll.CC_GetMotorTravelMode(serial)
        homed, enabled = bool(bits & 0x400), bool(bits & 0x80000000)
        moving = bool(bits & 0x2F0)  # includes jog and homing
        issues = []
        warnings = []
        if model.upper() != "KDC101":
            issues.append(f"Unexpected controller model {model!r}.")
        if mode != 1:  # 0 unconfigured in DLL, 1 linear, 2 rotational
            issues.append("Linear travel mode is unconfirmed.")
        # Never ask Kinesis for conversion parameters without a usable profile.
        # Invalidate the cache if the profile changes or disappears.
        configured = (UNSET_STAGE_LIMITS[0] < low < high < UNSET_STAGE_LIMITS[1])
        if configured and low <= count <= high and mode == 1 and model.upper() == "KDC101":
            if axis not in self._params or self._params[axis][:2] != (low, high):
                self._params[axis] = (low, high, self._motor_params(serial))
            params = self._params[axis][2].copy()
        else:
            self._params.pop(axis, None)
            params = {"result": None, "counts_per_unit": None, "reason": "no_valid_profile"}
        scale = params["counts_per_unit"]
        if scale is None:
            warnings.append("No valid SDK scale. Verify the legacy calibration of 34700 counts/mm on the stage.")
        elif not math.isclose(scale, COUNTS_PER_MM, abs_tol=0.5):
            issues.append(f"The SDK scale of {scale:g} counts/mm differs from the legacy calibration of {COUNTS_PER_MM} counts/mm.")
        if not enabled:
            issues.append("Axis is disabled.")
        # KDC101 status flags in the Thorlabs APT Communications Protocol, p. 126.
        if bits & 0x40004000:  # P_MOT_SB_ERROR or P_MOT_SB_POSITIONERROR
            issues.append(f"Controller error (0x{bits:08X}).")
        # Homing cannot use the old position as a datum. These diagnostics,
        # unlike homing status and position limits, always block an action.
        faults = issues.copy()
        if not homed:
            issues.append("Axis has not been homed.")
        if bits & 3:
            issues.append("A hardware limit switch is active.")
        # Kinesis can expose the full signed integer range before any explicit
        # stage profile is loaded. This says nothing about mechanical clearance.
        if (low, high) == UNSET_STAGE_LIMITS:
            warnings.append("Controller travel limits are unset. Verify the software limits for all three axes on site.")
            if not self._limits:
                issues.append("Read-only mode. Set software travel limits for all three axes.")
        elif not configured or not low <= count <= high:
            issues.append("Invalid controller travel limits or position outside those limits.")
        if self._limits:
            lo, hi = self._limits[axis]
            if configured and not low / COUNTS_PER_MM <= lo < hi <= high / COUNTS_PER_MM:
                issues.append("Software limits exceed the controller travel limits.")
            if not lo <= count / COUNTS_PER_MM <= hi:
                issues.append("Current position is outside the safe travel limits.")
        return dict(serial=serial.decode(), model=model, counts=count, mm=count / COUNTS_PER_MM,
                    status_bits=bits, homed=homed, enabled=enabled, moving=moving,
                    stage_min_counts=low, stage_max_counts=high, controller_limits_set=configured,
                    min_mm=low / COUNTS_PER_MM if configured else None,
                    max_mm=high / COUNTS_PER_MM if configured else None,
                    software_limits_mm=self._limits.get(axis), warnings=warnings,
                    sdk_motor_params=params, counts_per_mm=COUNTS_PER_MM,
                    backlash_counts=dll.CC_GetBacklash(serial), travel_mode=mode,
                    ready=not (moving or issues or self._fault), issues=issues, faults=faults, age_ms=age.value)

    def status(self):
        if self._models.keys() != SERIALS.keys():
            raise MotionError("Connect all three axes first.")
        return {axis: self._read(axis, serial) for axis, serial in self._opened.items()}

    def positions(self):
        return {a: row["mm"] for a, row in self.status().items()}

    def _check(self, active=None):
        if self._fault:
            raise MotionError("The previous move failed. Verify the position and homing status on site before reconnecting.")
        if not self._limits:
            raise MotionError("Read-only mode. Set software travel limits for all three axes.")
        self._wait()
        rows = self.status()
        for axis, row in rows.items():
            if row["issues"]:
                raise MotionError(axis + " axis. " + " ".join(row["issues"]))
            if row["moving"] and axis != active:
                raise MotionError(f"The {axis} axis is still moving.")
        return rows

    def check_ready(self):
        """Check all current positions and both sets of limits before scanning."""
        return self._check()

    def _manual_check(self, axis, limits=None, *, baseline=None, active=None):
        """Require fresh feedback on all axes, allowing unreferenced idle peers."""
        if self._fault:
            raise MotionError("The previous move failed. Check the stages before reconnecting.")
        if self._limits:
            raise MotionError("Close the scan session before using manual controls.")
        self._wait()
        rows = self.status()
        for name, row in rows.items():
            if row["faults"]:
                raise MotionError(name + " axis. " + " ".join(row["faults"]))
            if active is None and row["age_ms"] >= 2 * POLL_MS:
                raise MotionError(f"The {name} controller feedback is stale.")
            if row["moving"] and name != active:
                raise MotionError(f"The {name} axis is still moving.")
            if name != axis and baseline is not None:
                if abs(row["counts"] - baseline[name]["counts"]) > 5:
                    raise MotionError(f"Unexpected movement on the {name} axis.")
            # A single switch can engage while seeking the home reference.
            switches = row["status_bits"] & 3
            if switches and (switches == 3 or name != active or limits is not None):
                raise MotionError(f"A hardware limit switch is active on {name}.")

        row = rows[axis]
        bounds = row["stage_min_counts"], row["stage_max_counts"]
        if not row["controller_limits_set"] and bounds != UNSET_STAGE_LIMITS:
            raise MotionError(f"Invalid controller travel limits on {axis}.")
        bits = row["status_bits"]
        if bits & 0xC0 or (limits is not None and bits & 0x200):
            raise MotionError(f"Unexpected jog or home operation on {axis}.")
        if limits is None:
            if not bounds[0] <= 0 <= bounds[1]:
                raise MotionError(f"The {axis} controller travel limits exclude zero.")
            if baseline is not None and active is None and not bounds[0] <= row["counts"] <= bounds[1]:
                raise MotionError(f"The {axis} home position is outside the controller travel limits.")
        else:
            if not row["homed"]:
                raise MotionError(f"Home {axis} before moving it.")
            if bits & 0xC:
                raise MotionError(f"Controller software limit active on {axis}. Check the stage settings.")
            lo, hi = limits
            if row["controller_limits_set"] and not row["min_mm"] <= lo < hi <= row["max_mm"]:
                raise MotionError(f"The {axis} software limits exceed the controller travel limits.")
            if not lo <= row["mm"] <= hi:
                raise MotionError(f"The current {axis} position is outside the safe travel limits.")
        return rows

    def home(self, axis, *, progress=None):
        """Run one controller-defined home cycle after local clearance confirmation."""
        if axis not in SERIALS:
            raise MotionError("Unknown axis.")
        rows = self._manual_check(axis)
        if not self._dll.CC_CanHome(self._opened[axis]):
            raise MotionError(f"The {axis} controller does not support homing.")
        check = partial(self._manual_check, axis, baseline=rows)
        return self._execute(axis, 0, check, home=True, progress=progress)

    def manual_move(self, axis, target_mm, limits, expected_counts, *, progress=None):
        """Position one referenced axis from the operator's confirmed readback."""
        if axis not in SERIALS:
            raise MotionError("Unknown axis.")
        limits = _axis_limits(axis, limits)
        mm = _number(target_mm)
        rows = self._manual_check(axis, limits)
        row = rows[axis]
        if type(expected_counts) is not int or abs(expected_counts - row["counts"]) > 2:
            raise MotionError(f"The {axis} position changed. Refresh and confirm the move again.")
        target = _target_counts(axis, row, mm, limits)
        distance = abs(target - row["counts"])
        if not distance or (target - row["counts"]) * (target - expected_counts) <= 0:
            raise MotionError(f"The {axis} step is too small for the current encoder reading.")
        check = partial(self._manual_check, axis, limits, baseline=rows)
        return self._execute(axis, target, check, progress=progress,
                             tolerance=min(POSITION_TOLERANCE, distance - 1))

    def _completed(self, serial, expected_id=1):
        dll = self._dll
        mt, mi, data = c.c_uint16(), c.c_uint16(), c.c_uint32()
        done = False
        for _ in range(min(64, dll.CC_MessageQueueSize(serial))):
            if not dll.CC_GetNextMessage(serial, c.byref(mt), c.byref(mi), c.byref(data)):
                break
            if mt.value == 2:
                if mi.value == expected_id:
                    done = True
                elif mi.value in (0, 1, 2, 3):
                    raise MotionError(f"Unexpected motor message (2,{mi.value}). Move interrupted.")
        return done

    def move(self, axis, mm):
        """Move one axis absolutely. Return measured mm only after confirmed arrival."""
        if axis not in SERIALS:
            raise MotionError("Unknown axis.")
        mm = _number(mm)
        row = self.check_ready()[axis]
        target = _target_counts(axis, row, mm, self._limits[axis])
        if target == row["counts"]:
            return row["mm"]
        return self._execute(axis, target, self._check)[axis]["mm"]

    def _execute(self, axis, target, check, *, home=False, progress=None,
                 tolerance=POSITION_TOLERANCE):
        """Issue one command and require both a matching event and position feedback."""
        serial = self._opened[axis]
        self._dll.CC_ClearMessageQueue(serial)
        deadline = time.monotonic() + self.timeout
        action = "homing" if home else "move"
        next_update = 0
        self._wait()
        try:
            if home:
                _ok(self._dll.CC_Home(serial), f"{axis} CC_Home")
            else:
                _ok(self._dll.CC_MoveToPosition(serial, target), f"{axis} CC_MoveToPosition")
            while True:
                self._wait(0.02)
                if time.monotonic() >= deadline:
                    raise MotionError(f"The {axis} {action} timed out.")
                rows = check(active=axis)
                if progress and time.monotonic() >= next_update:
                    progress(rows)
                    next_update = time.monotonic() + POLL_MS / 1000
                if self._completed(serial, 0 if home else 1):
                    break
            # A completion message alone does not establish position.
            self._wait(2 * POLL_MS / 1000)
            rows = check()
            first = rows[axis]["counts"]
            if home:
                # Allow motor shaft relaxation. Require a second stationary
                # reading from a subsequent polling interval close to zero.
                self._wait(2 * POLL_MS / 1000)
                rows = check()
                if not rows[axis]["homed"] or abs(rows[axis]["counts"] - first) > 5:
                    raise MotionError(f"Missing or unstable {axis} home reference.")
            final = rows[axis]
            if (final["age_ms"] >= 2 * POLL_MS
                    or abs(final["counts"] - target) > tolerance):
                raise MotionError(f"Could not confirm the {axis} position. Target {target} counts, measured {final['counts']}.")
            if progress:
                progress(rows)
            return rows
        except BaseException as failure:
            self._fault = True
            try:
                _ok(self._dll.CC_StopImmediate(serial), f"{axis} CC_StopImmediate")
                time.sleep(2 * POLL_MS / 1000)
                stopped = self._read(axis, serial)
                if stopped["moving"] or stopped["age_ms"] >= 2 * POLL_MS:
                    raise MotionError("No recent feedback confirming the axis has stopped.")
            except Exception as stop_error:
                raise MotionError(f"{failure} Could not confirm the {axis} axis stopped. Check the stage immediately. {stop_error}") from failure
            raise
