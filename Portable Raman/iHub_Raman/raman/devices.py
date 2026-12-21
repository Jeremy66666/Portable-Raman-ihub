"""Private station identity. Placeholders never match real KDC101 serials."""
import json
from pathlib import Path
import re

CONFIG = Path(__file__).resolve().parents[2] / "Portable_Raman_Config" / "devices.local.json"


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return "UNCONFIGURED", {a: "UNSET_" + a for a in "XYZ"}, dict.fromkeys("XYZ")
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object in devices.local.json.")
    sensor = data.get("spectrometer")
    motors = data.get("axes")
    if not isinstance(sensor, str) or not re.fullmatch(r"[A-Za-z0-9]{8}", sensor):
        raise ValueError("Provide the eight-character C15471 serial in devices.local.json.")
    if (not isinstance(motors, dict) or set(motors) != set("XYZ")
            or not all(isinstance(s, str) and re.fullmatch(r"27[0-9]{6}", s) for s in motors.values())
            or len(set(motors.values())) != 3):
        raise ValueError("Set distinct KDC101 serial numbers for X, Y and Z in devices.local.json.")
    # Kinesis identifies the controller. The cable labels are operator metadata.
    labels = data.get("actuators", {})
    if not isinstance(labels, dict) or not set(labels).issubset("XYZ"):
        raise ValueError("Use X, Y and Z keys for actuator labels in devices.local.json.")
    for label in labels.values():
        if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", label):
            raise ValueError("Check the actuator labels in devices.local.json.")
    return sensor, {a: motors[a] for a in "XYZ"}, {a: labels.get(a) or None for a in "XYZ"}


def identities(path):
    return _load(path)[:2]


SPECTROMETER, SERIALS, ACTUATOR_SERIALS = _load(CONFIG)
