"""KDC101 via the x64 Kinesis C API. A single worker owns the three controllers.

Opening starts readback only. Each Home moves only one axis at a time. No
enabling, setting changes or automatic retries. Coordinates are absolute
controller counts from the established zero.
"""

import ctypes as c
import math
import os
import threading
import time
from collections import deque
from functools import partial
from pathlib import Path
from .kdc_readback import read_configuration


# Controller rear labels and Z825B cable labels on this specific station.
# Thorlabs APT Host-Controller Communications Protocol, issue 44.1, p. 36.
SERIALS = {"X": "27266528", "Y": "27266445", "Z": "27266446"}
ACTUATOR_SERIALS = {"X": "174727", "Y": "174729", "Z": "174849"}
ACTUATOR_MODEL = "Z825B"
COUNTS_PER_MM = 34554.96
# Outermost historical commands, not the physical or safe travel of a stage.
# In particular 20 mm was a single old positioning move, not a focus target.
LEGACY_MAX_MM = {"X": 24.0, "Y": 24.0, "Z": 20.0}
UNSET_STAGE_LIMITS = (-2147483648, 2147483647)
POLL_MS = 100
STALE_MS = 750
POSITION_TOLERANCE = 35  # counts, about 1 um of actuator travel
# The Qt worker uses five counts for stability. Apply the same small window
# to the signed Z Home residual, never to a requested travel boundary.
Z_HOME_TOLERANCE = 5
Z_REVIEW_ONLY = "Small negative Z residual. Review Z Home before a search."
READ_ONLY = "Read-only mode. Set software travel limits for all three axes."
UNREFERENCED = "Axis has not been homed."
# KDC101 27266446 feedback from the station's Dec 21 preflight. This is
# a settings fingerprint, never an instruction to write motor parameters.
Z_HOME_PROFILE = dict(home_direction=2, home_switch=1, home_velocity=772970,
                      home_offset=10366, cw_hardware=2, ccw_hardware=2)
# The lower bound observed after LimitUpdated + Homed on this Z controller.
# The upper field is still unset and must never be converted to travel in mm.
Z_REFERENCE_BOUNDS = (-Z_HOME_PROFILE["home_offset"], UNSET_STAGE_LIMITS[1])
# Verified reference input on this station's three KDC101 controllers.
HOME_CONTACT = 0x01


class MotionError(RuntimeError):
    pass


def at_z_home(row):
    """Check a stationary zero readback while preserving the signed encoder value."""
    return (row["serial"] == SERIALS["Z"] and row["homed"] and not row["moving"]
            and not row["status_bits"] & 3 and not row["faults"]
            and 0 <= row["age_ms"] < 2 * POLL_MS
            and abs(row["counts"]) <= Z_HOME_TOLERANCE
            and math.isclose(row["mm"] * COUNTS_PER_MM, row["counts"], abs_tol=1e-6))


class _HomeFeedback:
    """Keep the winning event and the rejected sample, without I/O during motion."""

    def __init__(self):
        self.started = time.monotonic()
        self.samples = deque(maxlen=128)
        self.summary = {"completion_received": False}
        self.saw_seek = False
        self.contact_counts = self.highest = self.clear_count = None
        self.return_interrupted = False
        self.saw_return = False
        self.recontacts = 0
        self.idle_position = None
        self.released = False

    def note(self, phase, row=None):
        elapsed = round((time.monotonic() - self.started) * 1000)
        item = dict(elapsed_ms=elapsed, phase=phase)
        if phase == "CC_Home accepted":
            self.summary["accepted_ms"] = elapsed
        if phase == "Homed (2,0)":
            self.summary.update(completion_received=True, completion_ms=elapsed)
        if row is not None:
            bits = row["status_bits"]
            count = row["counts"]
            item.update(counts=count, status_hex=f"0x{bits:08X}", age_ms=row["age_ms"],
                        bounds_counts=[row["stage_min_counts"], row["stage_max_counts"]],
                        homing=bool(bits & 0x200), homed=row["homed"], moving=row["moving"],
                        contacts=bits & 3, software_flags=bits & 12)
            self.summary["minimum_counts"] = min(count, self.summary.get("minimum_counts", count))
            self.summary["max_age_ms"] = max(row["age_ms"], self.summary.get("max_age_ms", 0))
            if bits & 3:
                self.summary.setdefault("first_contact", item)
            if phase == "seeking" and self.samples:
                previous = self.samples[-1]
                if (previous.get("status_hex") == item["status_hex"]
                        and previous["phase"] == phase and elapsed - previous["elapsed_ms"] < POLL_MS
                        and row["age_ms"] < 2 * POLL_MS):
                    return
        self.samples.append(item)

    def observe(self, axis, row, phase):
        """Check only for abnormal feedback. Only the Homed event ends a seek."""
        bits, count = row["status_bits"], row["counts"]
        if not 0 <= row["age_ms"] < 2 * POLL_MS:
            self.note("rejected", row)
            raise MotionError(f"The {axis} controller feedback is stale.")
        seeking = phase == "seeking" and not self.summary["completion_received"]
        if seeking and bits & 0x200 and not row["homed"]:
            self.saw_seek = True
        returning = seeking and (bits & 0x2F0) == 0x220 and not row["homed"]
        if returning and self.contact_counts is not None and count > self.contact_counts + 5:
            self.saw_return = True
        # KDC101 can drop both motion bits at the switch before the offset
        # move. Only Homed ends this command. An idle poll is not Stopped.
        idle = seeking and not row["moving"] and not row["homed"]
        if not idle or not self.saw_return:
            self.idle_position = None
        elif self.idle_position is None:
            self.idle_position = count
        elif abs(count - self.idle_position) > 5:
            self.return_interrupted = True
        if bits & 3:
            if (not seeking or not self.saw_seek or row["homed"] or self.released
                    or (bits & 3) != HOME_CONTACT):
                self.note("rejected", row)
                raise MotionError(f"Unexpected {axis} limit contact during Home "
                                  f"({count} counts, flags 0x{bits:08X}).")
            if self.contact_counts is None:
                self.contact_counts = self.highest = count
            # Never reset the original travel budget on a change of contact.
            if (count < self.contact_counts - POSITION_TOLERANCE
                    or (self.highest > self.contact_counts + 5 and count < self.highest - 5)
                    or count - self.contact_counts >= Z_HOME_PROFILE["home_offset"]):
                self.note("rejected", row)
                raise MotionError(f"Unexpected {axis} travel with the Home switch active.")
            if self.clear_count is not None or self.recontacts:
                # Repeated samples at the same edge do not extend the travel
                # budget. Reject reversals, other inputs and changed settings.
                cfg = row["controller_configuration"]
                at_edge = (self.saw_return and abs(count - self.highest) <= 5
                           and (self.clear_count is None or abs(count - self.clear_count) <= 5))
                advancing = returning and (self.clear_count is None or count > self.highest + 5)
                expected = advancing or (at_edge and (idle or returning))
                if (self.return_interrupted or not expected
                        or row["serial"] != SERIALS[axis] or row["faults"] or not row["enabled"]
                        or software_limit_blocks(row) or "error" in cfg
                        or any(cfg.get(k) != v for k, v in Z_HOME_PROFILE.items())):
                    self.note("rejected", row)
                    raise MotionError(f"Unexpected {axis} Home switch or return feedback "
                                      f"({count} counts, flags 0x{bits:08X}).")
                if self.clear_count is not None:
                    self.recontacts += 1
                    self.summary["reference_recontacts"] = self.recontacts
                    if idle:
                        self.summary["idle_recontact"] = dict(last_clear_counts=self.clear_count,
                                                              active_counts=count)
            self.highest = max(self.highest, count)
            self.clear_count = None
        elif self.contact_counts is not None and not self.released:
            # The number of clear USB polls depends on when the host samples.
            # A completed reference requires the Homed event and clear, idle feedback.
            if self.summary["completion_received"] and row["homed"] and not row["moving"]:
                self.released = True
                self.summary["reference_release_verified"] = True
            else:
                if not (returning or idle) or count < self.highest - 5:
                    self.return_interrupted = True
                self.clear_count = count
                self.highest = max(self.highest, count)
        self.note(phase, row)


class _StopFeedback:
    """Track stationary feedback independently of permission to move."""

    def __init__(self, sent):
        self.sent = sent
        self.first_idle = None
        self.resumed = False
        self.motion_observed = False
        self.idle_switch_changes = 0
        self.invalidate()

    def invalidate(self):
        self.count = 0
        self.contacts = None

    def observe(self, read_at, age_ms, counts, moving, contacts):
        packet = read_at - age_ms / 1000
        if not 0 <= age_ms < 2 * POLL_MS or packet <= self.sent:
            self.invalidate()
            return
        # Never forget motion after an apparent halt, even if the controller
        # later settles or a status packet goes missing.
        if self.first_idle is not None and (moving or abs(counts - self.first_idle) > 5):
            self.resumed = True
        if moving:
            self.motion_observed = True
            self.invalidate()
            return
        if self.first_idle is None:
            self.first_idle = counts
        if self.count and contacts != self.contacts and abs(counts - self.origin) <= 5:
            self.idle_switch_changes += 1
        if not self.count or contacts != self.contacts or abs(counts - self.origin) > 5:
            self.origin = counts
            self.contacts = contacts
            self.packet = packet
            self.count = 1
        elif packet - self.packet >= POLL_MS / 2000:
            self.packet = packet
            self.count += 1

    @property
    def stationary(self):
        return self.count >= 3


def active_limits(rows):
    """Homed and hardware limit are independent bits on the KDC101."""
    return [a for a in SERIALS if rows.get(a, {}).get("status_bits", 0) & 3]


def software_limit_blocks(row):
    """Interpret the software indicator using this connection's KDC101 settings.

    APT issue 44.1 pp. 75–76, 126 separates the flags from the stop policy.
    Never infer mechanical travel or a permissible direction from these values.
    Hardware contact (bits 0/1) is checked separately on every axis.
    """
    flags = row.get("status_bits", 0) & 0xC
    if not flags:
        return False
    cfg = row.get("controller_configuration")
    fields = ("soft_mode", "cw_hardware", "ccw_hardware", "ccw_position", "cw_position",
              "home_direction", "home_switch", "home_velocity", "home_offset")
    if not isinstance(cfg, dict) or any(type(cfg.get(k)) is not int for k in fields):
        return True
    # Only the validated linear, make-on-contact setup used by this station.
    # Both flags at once, missing data and stop modes remain blocking.
    return not (
        flags in (4, 8) and row.get("model") == "KDC101"
        and row.get("travel_mode") == 1 and row.get("serial") in SERIALS.values()
        and "error" not in cfg and cfg["soft_mode"] == 1
        and cfg["cw_hardware"] == cfg["ccw_hardware"] == 2
        and 0 <= cfg["ccw_position"] < cfg["cw_position"] < 0xFFFFFFFF
        and cfg["home_direction"] in (1, 2) and cfg["home_switch"] in (1, 4)
        and cfg["home_velocity"] > 0 and cfg["home_offset"] >= 0
    )


def software_limits(rows):
    """Axes with a blocking software limit or an ambiguous indication."""
    return [a for a in SERIALS if software_limit_blocks(rows.get(a, {}))]


def _valid_home_start_z(count):
    """Encoder range for review only. home_snapshot also checks the reference."""
    return (type(count) is int
            and -POSITION_TOLERANCE <= count <= LEGACY_MAX_MM["Z"] * COUNTS_PER_MM)


def _inside_host_limits(axis, count, limits, *, reviewed_z=None):
    lo, hi = limits
    if lo <= count / COUNTS_PER_MM <= hi:
        return True
    # Only the laser-off, pre-Home read can match a reviewed Z outside the scan.
    return axis == "Z" and count == reviewed_z and _valid_home_start_z(count)


def home_snapshot(rows, *, from_zero):
    """Bind the local review to actual encoder readings and the Z home settings."""
    if set(rows) != set(SERIALS):
        raise MotionError("Check all three axes before Z Home.")
    for axis, serial in SERIALS.items():
        row = rows[axis]
        allowed = {READ_ONLY}
        if axis == "Z" and from_zero:
            # A small negative positioning residual needs an existing reference.
            # Keep the signed count for the exact recheck before CC_Home.
            count = row["counts"]
            if (not _valid_home_start_z(count)
                    or not math.isclose(row["mm"] * COUNTS_PER_MM, count, abs_tol=1e-6)):
                raise MotionError(f"Invalid Z Home start ({count} counts). Check the stage and reference.")
            if count >= 0:
                allowed.add(UNREFERENCED)
            elif at_z_home(row):
                allowed.add(Z_REVIEW_ONLY)
        issues = [s for s in row["issues"] if s not in allowed]
        if (row["serial"] != serial or row["model"] != "KDC101" or row["travel_mode"] != 1
                or not row["enabled"] or row["moving"] or row["faults"] or issues
                or row["status_bits"] & 3 or software_limit_blocks(row)
                or not 0 <= row["age_ms"] < 2 * POLL_MS
                or (not row["homed"] and UNREFERENCED not in allowed)):
            raise MotionError(f"Cannot home Z. Check {axis}. " + " ".join(issues))
    z = rows["Z"]
    cfg = z["controller_configuration"]
    if ("error" in cfg or any(cfg.get(k) != v for k, v in Z_HOME_PROFILE.items())
            or not z["stage_min_counts"] <= 0 <= z["stage_max_counts"]):
        raise MotionError("The Z home profile or controller limits differ from the station setup.")
    if from_zero and z["backlash_counts"]:
        raise MotionError("Z backlash compensation could cross zero. Search blocked.")
    return dict(counts={a: rows[a]["counts"] for a in SERIALS}, z_homed=z["homed"],
                z_settings=cfg.copy(), backlash={a: rows[a]["backlash_counts"] for a in SERIALS})


def limit_note(bits, configuration):
    """The DCServo header and the general APT table disagree about bits 2 and 3."""
    flags = bits & 0xC
    mode = configuration.get("soft_mode")
    if not flags:
        return ""
    if mode in (1, 0x81):
        return f"Limit flag 0x{flags:X} with soft mode Ignore. Verify stage settings before positioning."
    if mode in (2, 3, 0x82, 0x83):
        return "Controller software limit active. Verify the stage settings."
    return f"Unverified software limit flag 0x{flags:X}. Check the stage settings."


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
    """Single owner for all axes, with at most one motion request in flight."""

    def __init__(self, dll_dir, limits=None, cancel=None, timeout=30.0, *, locked_xy=None):
        self._locked = {}
        if locked_xy is None:
            self._limits = _limits(limits)
        else:
            if (not isinstance(locked_xy, dict) or set(locked_xy) != {"X", "Y"}
                    or any(type(c) is not int or not 0 <= c <= LEGACY_MAX_MM[a] * COUNTS_PER_MM
                           for a, c in locked_xy.items())
                    or not isinstance(limits, dict) or set(limits) != {"Z"}):
                raise MotionError("Z-only motion requires two fixed encoder readings and Z bounds.")
            self._limits = {"Z": _axis_limits("Z", limits["Z"])}
            if self._limits["Z"][0] != 0:
                raise MotionError("Z-only search must start at zero.")
            self._locked = locked_xy.copy()
        self.cancel = cancel if cancel is not None else threading.Event()
        self.timeout = _number(timeout)
        if self.timeout <= 0:
            raise MotionError("The motion timeout must be positive.")
        self._dll = _load(dll_dir)
        self._opened = {}
        self._polling = set()
        self._models = {}
        self._params = {}
        self._configuration = {}
        self._z_home_window = False
        self._z_bounds = None
        self._z_reference_update = False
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
            self._configuration = read_configuration(self._dll, self._opened, self._wait)
            self.status()
            # Only messages already queued here can belong to SDK startup.
            self._opening_sizes = {a: self._dll.CC_MessageQueueSize(s) for a, s in self._opened.items()}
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
        self._configuration.clear()
        self._z_home_window = False
        self._z_bounds = None
        self._z_reference_update = False
        if errors:
            raise MotionError("Failed to close motor connections. " + ", ".join(errors))

    __enter__ = connect

    def __exit__(self, *args):
        self.close()

    def _read(self, axis, serial, *, reviewed_z=None):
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
        if axis == "Z" and (moving or abs(count) > Z_HOME_TOLERANCE):
            self._z_home_window = False
        # Only a fresh, stationary Home reading can straddle nominal zero.
        # No target, stored coordinate, switch or hardware setting is changed.
        residual = (axis == "Z" and -Z_HOME_TOLERANCE <= count < 0
                    and homed and enabled and not moving and not bits & 3
                    and age.value < 2 * POLL_MS)
        at_reference = residual and bool(self._locked) and (self._z_home_window or count == reviewed_z)
        check_count = 0 if at_reference else count
        issues = []
        warnings = []
        if model.upper() != "KDC101":
            issues.append(f"Unexpected controller model {model!r}.")
        if mode != 1:  # 0 unconfigured in DLL, 1 linear, 2 rotational
            issues.append("Linear travel mode is unconfirmed.")
        # Never ask Kinesis for conversion parameters without a usable profile.
        # Invalidate the cache if the profile changes or disappears.
        configured = (UNSET_STAGE_LIMITS[0] < low < high < UNSET_STAGE_LIMITS[1])
        if configured and low <= check_count <= high and mode == 1 and model.upper() == "KDC101":
            if axis not in self._params or self._params[axis][:2] != (low, high):
                self._params[axis] = (low, high, self._motor_params(serial))
            params = self._params[axis][2].copy()
        else:
            self._params.pop(axis, None)
            params = {"result": None, "counts_per_unit": None, "reason": "no_valid_profile"}
        scale = params["counts_per_unit"]
        if scale is None:
            warnings.append(f"No SDK scale. Verify the {ACTUATOR_MODEL} actuator and nominal {COUNTS_PER_MM} counts/mm at the station.")
        elif not math.isclose(scale, COUNTS_PER_MM, abs_tol=0.5):
            issues.append(f"The SDK scale of {scale:.8g} counts/mm differs from the {ACTUATOR_MODEL} calibration of {COUNTS_PER_MM} counts/mm.")
        if not enabled:
            issues.append("Axis is disabled.")
        # KDC101 status flags in the Thorlabs APT Communications Protocol, p. 126.
        if bits & 0x40004000:  # P_MOT_SB_ERROR or P_MOT_SB_POSITIONERROR
            issues.append(f"Controller error (0x{bits:08X}).")
        # Homing cannot use the old position as a datum. These diagnostics,
        # unlike homing status and position limits, always block an action.
        faults = issues.copy()
        if not homed:
            issues.append(UNREFERENCED)
        if bits & 3:
            issues.append(f"A hardware limit switch is active (0x{bits & 3:X}).")
        configuration = self._configuration.get(axis, {})
        feedback = dict(serial=serial.decode(), model=model, status_bits=bits,
                        travel_mode=mode, controller_configuration=configuration.copy())
        if bits & 0xC:
            if software_limit_blocks(feedback):
                issues.append(limit_note(bits, configuration))
            else:
                warnings.append(f"Software flag 0x{bits & 0xC:X} in Ignore mode. "
                                "Host travel bounds are required for positioning.")
        # Kinesis can expose the full signed integer range before any explicit
        # stage profile is loaded. This says nothing about mechanical clearance.
        if (low, high) == UNSET_STAGE_LIMITS:
            warnings.append("Controller travel limits are unset. Verify the software limits for all three axes on site.")
            if not self._limits:
                issues.append(READ_ONLY)
        elif (axis == "Z" and self._z_reference_update and self._locked
              and (low, high) == Z_REFERENCE_BOUNDS):
            # Keep the physical reference and enforce the independently reviewed
            # host interval below. No SDK upper travel or scale is inferred.
            if count < low:
                issues.append("Z is below the controller reference limit.")
            warnings.append("Z upper travel is unavailable. The reviewed host stop applies.")
        elif configured and residual and not self._limits and low == 0:
            issues.append(Z_REVIEW_ONLY)
        elif not configured:
            issues.append(f"Invalid controller travel limits [{low}, {high}] counts.")
        elif not low <= check_count <= high:
            issues.append(f"Position {count} counts outside controller travel limits [{low}, {high}].")
        if axis == "Z" and self._z_bounds is not None and (low, high) != self._z_bounds:
            issues.append("Z controller bounds changed after the Home readback.")
        if axis in self._locked:
            if abs(count - self._locked[axis]) > 5:
                issues.append(f"Locked {axis} position changed.")
        elif self._limits:
            lo, hi = self._limits[axis]
            if self._locked and dll.CC_GetBacklash(serial) != 0:
                issues.append("Z backlash compensation could cross zero.")
            if configured and not low / COUNTS_PER_MM <= lo < hi <= high / COUNTS_PER_MM:
                issues.append("Software limits exceed the controller travel limits.")
            if not _inside_host_limits(axis, check_count, (lo, hi),
                                       reviewed_z=reviewed_z if self._locked else None):
                issues.append("Current position is outside the safe travel limits.")
        return dict(**feedback, counts=count, mm=count / COUNTS_PER_MM,
                    homed=homed, enabled=enabled, moving=moving,
                    expected_actuator=ACTUATOR_MODEL, expected_actuator_serial=ACTUATOR_SERIALS[axis],
                    stage_min_counts=low, stage_max_counts=high, controller_limits_set=configured,
                    min_mm=low / COUNTS_PER_MM if configured else None,
                    max_mm=high / COUNTS_PER_MM if configured else None,
                    software_limits_mm=self._limits.get(axis), warnings=warnings,
                    sdk_motor_params=params, counts_per_mm=COUNTS_PER_MM,
                    backlash_counts=dll.CC_GetBacklash(serial),
                    ready=not (moving or issues or self._fault), issues=issues, faults=faults, age_ms=age.value)

    def status(self):
        return self._status()

    def _status(self, *, reviewed_z=None):
        if self._models.keys() != SERIALS.keys():
            raise MotionError("Connect all three axes first.")
        return {axis: self._read(axis, serial, reviewed_z=reviewed_z)
                for axis, serial in self._opened.items()}

    def positions(self):
        return {a: row["mm"] for a, row in self.status().items()}

    def _check(self, active=None, *, rows=None):
        if self._fault:
            raise MotionError("The previous move failed. Verify the position and homing status on site before reconnecting.")
        if not self._limits:
            raise MotionError("Read-only mode. Set software travel limits for all three axes.")
        self._wait()
        if rows is None:
            rows = self.status()
        for axis, row in rows.items():
            if row["issues"]:
                detail = (f" Read {row['counts']} counts ({row['mm']:.8f} mm), "
                          f"flags 0x{row['status_bits']:08X}." if self._locked else "")
                raise MotionError(axis + " axis. " + " ".join(row["issues"]) + detail)
            if active is None and row["age_ms"] >= 2 * POLL_MS:
                raise MotionError(f"The {axis} controller feedback is stale.")
            if row["moving"] and axis != active:
                raise MotionError(f"The {axis} axis is still moving.")
        return rows

    def check_ready(self):
        """Check all current positions and both sets of limits before scanning."""
        return self._check()

    def _manual_check(self, axis, limits=None, *, baseline=None, active=None, home_trace=None):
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
            # A KDC101 can cache just its reference offset at Home. This is
            # never a usable travel range. Accept it only for this Home and
            # only on the known, previously unset profile. The cache can
            # change between the event poll and the status read. Require
            # LimitUpdated at settlement even in that case.
            cfg = row["controller_configuration"]
            if not (home_trace is not None and limits is None and baseline is not None
                    and (active == axis or home_trace.summary.get("limit_updated"))
                    and (baseline[axis]["stage_min_counts"], baseline[axis]["stage_max_counts"]) == UNSET_STAGE_LIMITS
                    and bounds == Z_REFERENCE_BOUNDS and row["counts"] >= bounds[0]
                    and all(cfg.get(k) == v for k, v in Z_HOME_PROFILE.items())
                    and not software_limit_blocks(row)):
                raise MotionError(f"Invalid controller travel limits on {axis}.")
            home_trace.summary["reference_lower_only"] = True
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
            if software_limit_blocks(row):
                raise MotionError(f"{axis} limit check. " + limit_note(bits, row["controller_configuration"]))
            lo, hi = limits
            if row["controller_limits_set"] and not row["min_mm"] <= lo < hi <= row["max_mm"]:
                raise MotionError(f"The {axis} software limits exceed the controller travel limits.")
            if not lo <= row["mm"] <= hi:
                raise MotionError(f"The current {axis} position is outside the safe travel limits.")
        return rows

    def _idle_home_events(self, *, opening=False, active=None):
        """Inspect idle queues without clearing stops, errors or new resets."""
        sizes = self._opening_sizes if opening else {}
        self._opening_sizes = {}
        resets = {}
        for axis, serial in self._opened.items():
            if axis == active:
                continue  # The active command owns its queue until settled.
            count = self._dll.CC_MessageQueueSize(serial)
            if not 0 <= sizes.get(axis, 0) <= count <= 64:
                raise MotionError(f"Cannot verify {axis} Home message queue ({count}).")
            batch = []
            for _ in range(count):
                mt, mi, data = c.c_uint16(), c.c_uint16(), c.c_uint32()
                if not self._dll.CC_GetNextMessage(serial, c.byref(mt), c.byref(mi), c.byref(data)):
                    raise MotionError(f"Failed to read {axis} Home message queue.")
                batch.append((mt.value, mi.value, data.value))
            # These KDC101s report two settingsReset notices followed by
            # settings replies on CC_Open. Never extend this boundary by time.
            startup = batch[:sizes.get(axis, 0)]
            pair = startup[:2] == [(0, 5, 0)] * 2 and (0, 1, 0) in startup[2:]
            resets[axis] = 2 if pair else 0
            for mt, mi, data in batch[resets[axis]:]:
                if mt == 2:
                    raise MotionError(f"Unexpected motor message (2,{mi}) on idle {axis}.")
                if data or (mt, mi) not in ((0, 0), (0, 1), (0, 2), (3, 1)):
                    raise MotionError(f"Unexpected {axis} event during Home ({mt},{mi}), data={data}.")
        return resets

    def _refresh_home_connection(self, settled, trace):
        """Reopen the partial SDK cache only after the motor has settled."""
        self.close()
        self.connect()
        notices = self._idle_home_events(opening=True)
        fresh = self.status()
        for axis, row in fresh.items():
            old = settled[axis]
            cfg = row["controller_configuration"]
            if (row["serial"] != old["serial"] or "error" in cfg
                    or cfg != old["controller_configuration"] or row["faults"]
                    or row["moving"] or not row["enabled"] or row["status_bits"] & 3
                    or software_limit_blocks(row) or not 0 <= row["age_ms"] < 2 * POLL_MS
                    or row["homed"] != old["homed"] or abs(row["counts"] - old["counts"]) > 5):
                raise MotionError(f"Could not verify {axis} after Home reconnect.")
        self._idle_home_events()
        trace.summary["reconnect_startup_resets"] = notices
        return fresh

    def home(self, axis, *, progress=None, _group_check=None, _stop_peers=None):
        """Run one controller-defined home cycle after local clearance confirmation."""
        if axis not in SERIALS:
            raise MotionError("Unknown axis.")
        rows = self._manual_check(axis)
        if _group_check:
            _group_check(rows)
        if not self._dll.CC_CanHome(self._opened[axis]):
            raise MotionError(f"The {axis} controller does not support homing.")
        serial = self._opened[axis]
        trace = _HomeFeedback()
        if _group_check:
            self.xyz_traces[axis] = trace
            trace.summary["action"] = "home"
            trace.note("before", rows[axis])

        def check(active=None):
            # The same Kinesis event stream is used by manual and focus Home.
            # Drain late stop/error notifications at both settled samples.
            if active is None:
                self._completed(serial, 0, home_trace=trace)
            current = self._manual_check(axis, baseline=rows, active=active, home_trace=trace)
            phase = "seeking" if active is not None else "settling"
            if _group_check:
                _group_check(current, phase)
            trace.observe(axis, current[axis], phase)
            if active is None and trace.summary.get("reference_lower_only") and not trace.summary.get("limit_updated"):
                raise MotionError(f"Missing {axis} limit update during Home.")
            if active is None and trace.summary.get("limit_updated") and "post_home_settings" not in trace.summary:
                cfg = read_configuration(self._dll, {axis: serial}, self._wait)[axis]
                if "error" in cfg or cfg != rows[axis]["controller_configuration"]:
                    raise MotionError(f"{axis} Home or limit settings changed. Check the controller.")
                trace.summary["post_home_settings"] = cfg
            return current

        def watch_settle():
            self._completed(serial, 0, home_trace=trace)
            current = self.status()
            _group_check(current, "settling")
            trace.observe(axis, current[axis], "settling")

        result = self._execute(axis, 0, check, home=True, progress=progress, trace=trace,
                               watch_settle=watch_settle if _group_check else None,
                               stop_peers=_stop_peers)
        if trace.summary.get("reference_lower_only"):
            # Refresh the partial per-connection SDK cache, without issuing
            # another Home or changing any setting. Recheck all three axes.
            if _group_check:
                self._idle_home_events()
            else:
                self._completed(serial, 0, home_trace=trace)
            self._refresh_home_connection(result, trace)
            fresh = self._manual_check(axis, baseline=rows)
            if (not fresh[axis]["homed"] or abs(fresh[axis]["counts"]) > POSITION_TOLERANCE
                    or abs(fresh[axis]["counts"] - result[axis]["counts"]) > 5
                    or fresh[axis]["controller_configuration"] != rows[axis]["controller_configuration"]):
                raise MotionError(f"Could not recheck {axis} after Home. Check the controller.")
            result = fresh
        return result

    def home_xyz(self, reviewed, verify_off, *, progress=None, on_axis=None):
        """Issue exactly one approved Home per axis in X, Y, Z order. Never retry."""
        if self._fault or self._limits or self._locked:
            raise MotionError("Home XYZ requires an idle manual session.")
        self.xyz_traces = {}
        self._wait()
        initial = self.status()
        self.xyz_initial = initial
        reviewed.validate(initial)
        for a, serial in self._opened.items():
            if not self._dll.CC_CanHome(serial):
                raise MotionError(f"{a} does not support Home.")
        self._idle_home_events(opening=True)
        settled = {}
        deadline = time.monotonic() + self.timeout

        def check(rows, phase="before"):
            # Watch all idle stages even during the current axis's seek and
            # settling time. Never rebase an idle stage on a later reading.
            self._wait()
            if time.monotonic() >= deadline:
                raise MotionError(f"Home XYZ timed out on {axis}.")
            self._idle_home_events(active=axis if phase != "before" else None)
            try:
                reviewed.check_sequence(rows, settled, seeking=axis if phase != "before" else None)
            except ValueError as error:
                raise MotionError(str(error)) from error

        try:
            for axis in ("X", "Y", "Z"):
                self._wait()
                if on_axis:
                    on_axis(axis)
                verify_off()
                rows = self.home(axis, progress=progress, _group_check=check,
                                 _stop_peers=tuple(settled))
                settled[axis] = rows[axis]["counts"]
                check(rows)
                verify_off()
                cfg = read_configuration(self._dll, self._opened, self._wait)
                for name in SERIALS:
                    if cfg.get(name) != initial[name]["controller_configuration"]:
                        raise MotionError(f"{name} settings changed during Home XYZ.")
                rows = self.status()
                check(rows)
            self._wait(2 * POLL_MS / 1000)
            final = self.status()
            check(final)
            if progress:
                progress(final)
            return final
        except BaseException as failure:
            # An in-flight command already stopped every attempted axis.
            # Between commands only the previously completed axes were started.
            if not self._fault:
                self._fault = True
                self._stop_and_verify(tuple(settled), self.xyz_traces, failure)
            raise

    def _stop_and_verify(self, attempted, traces, failure):
        """Stop only commanded axes and observe all controllers after any failed Home."""
        problems = []
        requested = time.monotonic()
        for axis in attempted:
            try:
                _ok(self._dll.CC_StopImmediate(self._opened[axis]), f"{axis} CC_StopImmediate")
            except Exception as error:
                problems.append(f"{axis} stop command failed ({error}).")
        sent = time.monotonic()
        latest = {}
        feedback = {a: _StopFeedback(sent) for a in SERIALS}
        stopped, queue_errors = set(), {}
        # X once paused and resumed 404 ms after Stop. Never exit early.
        for _ in range(20):
            if time.monotonic() - sent >= 2.0:
                break
            time.sleep(POLL_MS / 1000)
            for axis in SERIALS:
                try:
                    read_at = time.monotonic()
                    row = self._read(axis, self._opened[axis])
                    trace = traces.get(axis)
                    if trace is not None:
                        trace.note("after stop", row)
                    age, bits, counts = row["age_ms"], row["status_bits"], row["counts"]
                    latest[axis] = f"{counts} counts, flags 0x{bits:08X}, age {age} ms"
                    if row["faults"] or not row["enabled"] or software_limit_blocks(row):
                        feedback[axis].invalidate()
                    else:
                        feedback[axis].observe(read_at, age, counts, row["moving"], bits & 3)
                except Exception as error:
                    latest[axis] = str(error)
                    feedback[axis].invalidate()
                # A late Homed cannot turn an aborted operation into success.
                # Log the controller response separately from encoder evidence.
                if axis in attempted and axis not in queue_errors:
                    try:
                        for mt, mi, data in self._messages(self._opened[axis]):
                            if (mt, mi) == (2, 2):
                                stopped.add(axis)
                            trace = traces.get(axis)
                            if trace is not None and (mt == 2 or (mt, mi) in ((0, 3), (0, 4), (0, 5), (3, 0))):
                                trace.note(f"after stop event ({mt},{mi}) data={data}")
                    except Exception as error:
                        queue_errors[axis] = str(error)
                        problems.append(f"{axis} Stop event check failed ({error}).")
        for axis, state in feedback.items():
            trace = traces.get(axis)
            if trace is not None:
                if axis in attempted:
                    trace.summary["stop_requested_ms"] = round(1000 * (requested - trace.started))
                trace.summary["stop_feedback"] = dict(
                    stationary=state.stationary, distinct_readings=state.count,
                    idle_switch_changes=state.idle_switch_changes,
                    motion_observed=state.motion_observed, stopped_event=axis in stopped,
                    event_error=queue_errors.get(axis),
                    resumed=state.resumed, contacts=state.contacts, last=latest.get(axis))
            if state.resumed:
                problems.append(f"{axis} motion detected after an apparent stop. Do not retry.")
            if not state.stationary:
                problems.append(f"{axis} stop not confirmed ({latest.get(axis, 'no feedback')}).")
            elif state.contacts:
                problems.append(f"{axis} feedback stationary, hardware limit 0x{state.contacts:X} "
                                "still active. Home incomplete. Do not retry.")
        if problems:
            raise MotionError(f"{failure} Check hardware immediately. " + " ".join(problems)) from failure

    def home_for_focus(self, reviewed, verify_off, *, diagnostics=None):
        """One Z seek in a bounded scan session. Never send commands to X or Y."""
        if self._fault or not self._limits or self._limits["Z"][0] != 0:
            raise MotionError("Z Home requires a reviewed path through zero.")
        self._configuration = read_configuration(self._dll, self._opened, self._wait)
        verify_off()
        if not self._dll.CC_CanHome(self._opened["Z"]):
            raise MotionError("The Z controller cannot home.")
        # This is the starting position. Only a completed Home opens the zero window.
        self._z_home_window = False
        initial = self._status(reviewed_z=reviewed["counts"]["Z"]) if self._locked else self.status()
        if home_snapshot(initial, from_zero=bool(self._locked)) != reviewed:
            raise MotionError("Position or settings changed since review. Z Home cancelled.")
        trace = _HomeFeedback()
        trace.note("before", initial["Z"])
        before = initial["Z"]["stage_min_counts"], initial["Z"]["stage_max_counts"]
        tolerance = Z_HOME_TOLERANCE if self._locked else 0
        trace.summary["zero_tolerance_counts"] = tolerance
        settings_checked = False

        def check(active=None):
            nonlocal settings_checked
            # Only Z can seek its physical switch outside the scan coordinates.
            # Require the ordinary scan checks as soon as the seek finishes.
            if active is None and trace.summary["completion_received"] and not settings_checked:
                self._z_home_window = bool(self._locked)
                # The event can arrive before the first clear status packet.
                if trace.contact_counts is not None and not trace.released:
                    trace.observe("Z", self._read("Z", self._opened["Z"]), "settled")
                # A single observed tightening of previously unset bounds. This
                # is scoped to one locally reviewed Z-only Home and connection.
                self._z_reference_update = bool(
                    self._locked and before == UNSET_STAGE_LIMITS
                    and trace.summary.get("limit_updated") and trace.released
                    and reviewed["z_settings"]["home_offset"] == Z_HOME_PROFILE["home_offset"]
                    and reviewed["backlash"]["Z"] == 0)
            rows = self.status()
            z = rows["Z"]
            trace.observe("Z", z, "seeking" if active == "Z" else "settled")
            if active is None:
                self._check(rows=rows)
                if self._locked and not at_z_home(z):
                    raise MotionError(f"Unconfirmed Z Home at {z['counts']} counts (±{tolerance} required).")
                if z["backlash_counts"] != initial["Z"]["backlash_counts"]:
                    raise MotionError("Z backlash changed during Home.")
                bounds = z["stage_min_counts"], z["stage_max_counts"]
                reference_only = self._z_reference_update and bounds == Z_REFERENCE_BOUNDS
                finite_range = (self._locked and before == UNSET_STAGE_LIMITS
                                and trace.summary.get("limit_updated") and z["controller_limits_set"]
                                and z["min_mm"] <= 0 and z["max_mm"] >= self._limits["Z"][1])
                if bounds != before and not (reference_only or finite_range):
                    raise MotionError(f"Unexpected change to Z bounds from {before} to {bounds}.")
                self._z_bounds = bounds
                trace.summary.update(reference_lower_only=reference_only,
                                     host_z_limits_mm=self._limits["Z"])
            for a, row in rows.items():
                if a in "XY":
                    if (not row["ready"] or row["age_ms"] >= 2 * POLL_MS or
                            abs(row["counts"] - reviewed["counts"][a]) > 5):
                        raise MotionError(f"Unexpected {a} feedback during Z Home. "
                                          f"{row['counts']} counts, 0x{row['status_bits']:08X}, {row['age_ms']} ms.")
            # The switch is offset from zero. A negative encoder value during
            # CC_Home is not a target and must never become a valid scan move.
            bits = z["status_bits"]
            reasons = list(z["faults"])
            if bits & 0xC0:
                reasons.append("Unexpected jog.")
            if software_limit_blocks(z):
                reasons.append("Blocking software limit.")
            if reasons:
                trace.note("rejected", z)
                raise MotionError(f"Z Home stopped. {' '.join(reasons)} "
                                  f"Z {z['counts']} counts, flags 0x{bits:08X}, age {z['age_ms']} ms.")
            if active is None:
                # Catch late stop/error messages during settling. Re-read the
                # settings once while stationary, before the final zero check.
                serial = self._opened["Z"]
                self._completed(serial, 0, home_trace=trace)
                if not settings_checked:
                    cfg = read_configuration(self._dll, {"Z": serial}, self._wait)["Z"]
                    trace.summary["post_home_settings"] = cfg
                    if "error" in cfg or cfg != reviewed["z_settings"]:
                        raise MotionError("Cannot verify unchanged Z limit and Home settings.")
                    self._configuration["Z"] = cfg
                    settings_checked = True
            return rows

        try:
            return self._execute("Z", 0, check, home=True, tolerance=tolerance, timeout=90., trace=trace)
        finally:
            if diagnostics is not None:
                diagnostics.update(trace.summary, samples=list(trace.samples))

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

    def _messages(self, serial):
        """Read the pending batch without losing a Stop behind a Homed event."""
        dll = self._dll
        size = dll.CC_MessageQueueSize(serial)
        if not 0 <= size <= 64:
            raise MotionError(f"Invalid controller queue size ({size}).")
        mt, mi, data = c.c_uint16(), c.c_uint16(), c.c_uint32()
        for _ in range(size):
            if not dll.CC_GetNextMessage(serial, c.byref(mt), c.byref(mi), c.byref(data)):
                raise MotionError("Could not read the controller event queue.")
            yield mt.value, mi.value, data.value

    def _completed(self, serial, expected_id=1, *, home_trace=None):
        done = False
        for mt, mi, data in self._messages(serial):
            if home_trace is not None:
                # Kinesis GenericMotor: Homed=0, Moved=1, Stopped=2,
                # LimitUpdated=3. The last is a notification during Home.
                # Keep consuming this batch, including any stop after Homed.
                if (mt, mi) in ((0, 3), (0, 4), (0, 5), (3, 0)):
                    raise MotionError(f"Device error or reset during Home ({mt},{mi}).")
                if mt == 2:
                    home_trace.note(f"motor ({mt},{mi}) data={data}")
                    if expected_id == 0 and mi == 3:
                        home_trace.summary["limit_updated"] = True
                        continue
            if mt == 2:
                if mi == expected_id:
                    done = True
                    if home_trace is not None and not home_trace.summary["completion_received"]:
                        home_trace.note("Homed (2,0)")
                elif mi in (0, 1, 2, 3):
                    raise MotionError(f"Unexpected motor message (2,{mi}). Move interrupted.")
        return done

    def move(self, axis, mm, *, progress=None, abort=None):
        """Move one axis absolutely. Return measured mm only after confirmed arrival."""
        if axis not in SERIALS:
            raise MotionError("Unknown axis.")
        if axis in self._locked:
            raise MotionError(f"{axis} is locked for Z-only acquisition.")
        mm = _number(mm)
        row = self.check_ready()[axis]
        target = _target_counts(axis, row, mm, self._limits[axis])
        if target == row["counts"]:
            return row["mm"]
        return self._execute(axis, target, self._check, progress=progress, abort=abort)[axis]["mm"]

    def _execute(self, axis, target, check, *, home=False, progress=None,
                 tolerance=POSITION_TOLERANCE, timeout=None, trace=None, watch_settle=None,
                 stop_peers=None, abort=None):
        """Issue one command and require both a matching event and position feedback."""
        serial = self._opened[axis]
        if home and stop_peers is not None:
            self._idle_home_events()
        else:
            self._dll.CC_ClearMessageQueue(serial)
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        action = "homing" if home else "move"
        next_update = 0
        self._wait()
        try:
            if home:
                _ok(self._dll.CC_Home(serial), f"{axis} CC_Home")
                if trace is not None:
                    trace.note("CC_Home accepted")
            else:
                _ok(self._dll.CC_MoveToPosition(serial, target), f"{axis} CC_MoveToPosition")
            while True:
                self._wait(0.02)
                if time.monotonic() >= deadline:
                    raise MotionError(f"The {axis} {action} timed out.")
                # Read the queued Home event before interpreting the cached
                # flags as an in-progress seek. Completion still requires both
                # stationary samples below with all scan interlocks restored.
                if home and self._completed(serial, 0, home_trace=trace):
                    break
                rows = check(active=axis)
                if progress and time.monotonic() >= next_update:
                    progress(rows)
                    next_update = time.monotonic() + POLL_MS / 1000
                if not home and self._completed(serial, 1):
                    break
            # The original Qt worker (homeAxisAndConfirm) lets the actuator
            # settle for 500 ms after (2, 0). Keep cancellation and the stricter
            # final checks, without its automatic second Home command.
            def settle(milliseconds):
                if not watch_settle:
                    self._wait(milliseconds / 1000)
                    return
                for offset in range(0, milliseconds, POLL_MS):
                    self._wait(min(POLL_MS, milliseconds - offset) / 1000)
                    watch_settle()

            settle(500 if home else 2 * POLL_MS)
            rows = check()
            first = rows[axis]["counts"]
            if home:
                # Allow motor shaft relaxation. Require a second stationary
                # reading from a subsequent polling interval close to zero.
                settle(2 * POLL_MS)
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
            if abort is not None:
                abort.set()  # signal the separate focus stream before waiting for motor cleanup
            self._fault = True
            if home:
                traces = self.xyz_traces if stop_peers is not None else {axis: trace}
                self._stop_and_verify((axis, *(stop_peers or ())), traces, failure)
                raise
            try:
                _ok(self._dll.CC_StopImmediate(serial), f"{axis} CC_StopImmediate")
                time.sleep(2 * POLL_MS / 1000)
                stopped = self._read(axis, serial)
                if stopped["moving"] or stopped["age_ms"] >= 2 * POLL_MS:
                    raise MotionError("No recent feedback confirming the axis has stopped.")
            except Exception as stop_error:
                raise MotionError(f"{failure} Could not confirm the {axis} axis stopped. Check the stage immediately. {stop_error}") from failure
            raise
