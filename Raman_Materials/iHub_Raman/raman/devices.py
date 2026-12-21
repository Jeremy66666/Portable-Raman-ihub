"""Private station identity. Placeholders never match real KDC101 serials."""
import json
from pathlib import Path
import re

CONFIG = Path(__file__).resolve().parents[2] / "Portable_Raman_Config" / "devices.local.json"


def identities(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        # Offline tests, simulation and setup do not need a station assignment.
        return "UNCONFIGURED", {a: "UNSET_" + a for a in "XYZ"}
    sensor = data.get("spectrometer")
    motors = data.get("axes")
    if not isinstance(sensor, str) or not re.fullmatch(r"[A-Za-z0-9]{8}", sensor):
        raise ValueError("Provide the eight-character C15471 serial in devices.local.json.")
    if (not isinstance(motors, dict) or set(motors) != set("XYZ")
            or not all(isinstance(s, str) and re.fullmatch(r"27[0-9]{6}", s) for s in motors.values())
            or len(set(motors.values())) != 3):
        raise ValueError("Set distinct KDC101 serial numbers for X, Y and Z in devices.local.json.")
    return sensor, {axis: motors[axis] for axis in "XYZ"}


SPECTROMETER, SERIALS = identities(CONFIG)
