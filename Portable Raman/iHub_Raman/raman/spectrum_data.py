"""Read-only spectra and display transforms. No instrument or GUI calls."""
from datetime import date, datetime
import json
import math
from pathlib import Path

from . import calibration
from .analysis import read_viewer_csv
from .workflow import AXIS, ID


def _validate(values, *, axis=False):
    if not isinstance(values, list) or len(values) != len(AXIS):
        raise ValueError("Expected a complete 2,048-pixel spectrum.")
    if axis:
        if (any(type(v) not in (int, float) or not math.isfinite(v) for v in values)
                or any(a >= b for a, b in zip(values, values[1:]))):
            raise ValueError("Invalid saved Raman shift axis.")
    elif any(type(v) is not int or not 0 <= v <= 65535 for v in values):
        raise ValueError("Invalid detector counts.")
    return values


def load_frame(path):
    """Prefer the original axis and the dark from the same run, never today's profile."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        return read_viewer_csv(path)
    frame = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(frame, dict):
        raise ValueError("Choose a saved spectrum.")
    _validate(frame.get("counts"))
    frame.setdefault("phase", "dark" if path.name=="dark.json" else "saved")
    run = {}
    if frame["phase"] in ("coarse", "fine", "point") and (path.parent/"dark.json").is_file():
        run = json.loads((path.parent/"dark.json").read_text(encoding="utf-8-sig"))
        if (not isinstance(run, dict) or run.get("simulated") != frame.get("simulated")
                or path.stem == "dark"
                or (frame.get("session_id") and frame["session_id"] != run.get("session_id"))):
            raise ValueError("The dark record does not match this session.")
        if not frame.get("dark_subtracted"):
            if "integration_ms" in run and frame.get("integration_ms") != run["integration_ms"]:
                raise ValueError("The dark and measurement integration times differ.")
            frame["dark_counts"] = _validate(run.get("counts"))
        frame.setdefault("calibration", run.get("calibration"))
    if "dark_counts" in frame:
        _validate(frame["dark_counts"])
    if "shift_cm_1" not in frame:
        if "shift_cm_1" in run:
            frame["shift_cm_1"] = run["shift_cm_1"]
        else:
            offset = frame.get("shift_offset_cm_1", 0.)
            if type(offset) not in (int, float) or not math.isfinite(offset):
                raise ValueError("Invalid saved shift offset.")
            frame["shift_cm_1"] = [v+offset for v in AXIS]
            frame["legacy_axis"] = "shift_offset_cm_1" not in frame
    axis = _validate(frame["shift_cm_1"], axis=True)
    if "shift_cm_1" in run and axis != run["shift_cm_1"]:
        raise ValueError("The saved spectral axes disagree.")
    if "shift_offset_cm_1" in frame and any(
            abs(x-ref-frame["shift_offset_cm_1"]) > 1e-5 for x,ref in zip(axis,AXIS)):
        raise ValueError("The frame and dark reference have different calibrations.")
    return frame


def display_values(frame, subtract):
    """Return values and a visible description without changing recorded counts."""
    raw = frame["counts"]
    if frame.get("phase") == "dark":
        return raw, "Dark"
    if frame.get("dark_subtracted"):
        return raw, "Dark subtracted in file"
    if subtract and frame.get("dark_counts") is not None:
        return [v-d for v,d in zip(raw,frame["dark_counts"])], "Dark subtracted"
    return raw, "Raw"


def reference_proposal(frame, fit):
    """Inspect an explicit silicon reference, including offline Viewer records."""
    if frame.get("simulated"):
        raise ValueError("A measured silicon reference is required.")
    if frame.get("format") == "RamanSpectrumViewer":
        if not frame.get("dark_subtracted"):
            raise ValueError("Choose a Viewer silicon reference with dark subtraction enabled.")
        if frame["axis_residual_header"] > .001:
            raise ValueError("Use the original Viewer export with full precision.")
        if frame["saturated_pixels"]:
            raise ValueError("Reference contains clipped counts. Do not calibrate with this file.")
        dark = None
    elif frame.get("phase") == "reference" and frame.get("instrument", {}).get("serial") == ID[1]:
        dark = frame["dark_counts"]
    else:
        raise ValueError("Capture a reference or choose a Viewer silicon CSV.")
    return calibration.propose(frame["shift_cm_1"], frame["counts"], dark, fit=fit)


def current_reference(frame):
    # The CSV carries no instrument serial. The operator must also confirm
    # the instrument and the reference identity explicitly before applying.
    try:
        stamp = frame["measured_at"] if frame.get("format")=="RamanSpectrumViewer" else frame["utc"]
        return datetime.fromisoformat(stamp).astimezone().date() == date.today()
    except (KeyError, ValueError, TypeError):
        return False
