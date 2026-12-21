"""Read raw KDC101 configuration from connections owned by the station.

The Kinesis requests update a DLL cache asynchronously. These values describe
settings only. They cannot establish switch contact, stage identity or clearance.
"""
import ctypes as c


class _Homing(c.Structure):
    # MOT_HomingParameters in Thorlabs.MotionControl.KCube.DCServo.h.
    _pack_ = 1
    _fields_ = [("direction", c.c_int16), ("limitSwitch", c.c_int16),
                ("velocity", c.c_uint32), ("offsetDistance", c.c_uint32)]


_WORD = c.POINTER(c.c_uint16)
_DWORD = c.POINTER(c.c_uint32)
_OUTPUTS = {
    "CC_RequestLimitSwitchParams": (),
    "CC_RequestHomingParams": (),
    "CC_GetLimitSwitchParams": (_WORD, _WORD, _DWORD, _DWORD, _WORD),
    "CC_GetHomingParamsBlock": (c.POINTER(_Homing),),
}
_ERRORS = (AttributeError, TypeError, OSError, ValueError, RuntimeError, c.ArgumentError)


def _query(dll, name, serial, *outputs):
    fn = getattr(dll, name)
    fn.restype = c.c_short
    fn.argtypes = [c.c_char_p, *_OUTPUTS[name]]
    result = fn(serial, *(c.byref(value) for value in outputs))
    if result != 0:
        raise RuntimeError(f"{name} failed with Kinesis error {result}.")


def _read_axis(dll, serial):
    cw, ccw, mode = c.c_uint16(), c.c_uint16(), c.c_uint16()
    cw_pos, ccw_pos = c.c_uint32(), c.c_uint32()
    home = _Homing()
    _query(dll, "CC_GetLimitSwitchParams", serial, cw, ccw, cw_pos, ccw_pos, mode)
    _query(dll, "CC_GetHomingParamsBlock", serial, home)
    # A successful call can still return an uninitialized block. Preserve the
    # raw enum bits and device units without guessing which way the stage moves.
    if mode.value not in (1, 2, 3, 0x81, 0x82, 0x83):
        raise ValueError(f"Unknown KDC101 software limit mode {mode.value}.")
    for switch in (cw.value, ccw.value):
        if switch not in (1, 2, 3, 4, 5, 0x81, 0x82, 0x83, 0x84, 0x85):
            raise ValueError(f"Unknown KDC101 hardware switch mode {switch}.")
    if home.direction not in (1, 2) or home.limitSwitch not in (1, 4) or not home.velocity:
        raise ValueError("Invalid KDC101 homing parameters.")
    return dict(soft_mode=mode.value, cw_position=cw_pos.value, ccw_position=ccw_pos.value,
                cw_hardware=cw.value, ccw_hardware=ccw.value,
                home_direction=home.direction, home_switch=home.limitSwitch,
                home_velocity=home.velocity, home_offset=home.offsetDistance)


def read_configuration(dll, opened, wait):
    """Query all open serials, wait once, and return values or an error per axis.

    The caller supplies a cancellable wait in seconds. Its exceptions propagate.
    """
    results = {}
    pending = {}
    for axis, serial in opened.items():
        try:
            if not isinstance(serial, bytes) or not serial or b"\0" in serial:
                raise ValueError("Invalid controller serial number.")
            _query(dll, "CC_RequestLimitSwitchParams", serial)
            _query(dll, "CC_RequestHomingParams", serial)
            pending[axis] = serial
        except _ERRORS as exc:
            results[axis] = {"error": str(exc) or type(exc).__name__}
    if pending:
        wait(0.5)
    for axis, serial in pending.items():
        try:
            results[axis] = _read_axis(dll, serial)
        except _ERRORS as exc:
            results[axis] = {"error": str(exc) or type(exc).__name__}
    return results
