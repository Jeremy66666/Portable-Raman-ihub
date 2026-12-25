"""Single-crystal silicon wavelength correction, separate from Z autofocus.

RamanSpectrumViewer manual, section 8-4. Only the excitation term changes.
A proposal is a calculation. Only save_profile can install a correction.
"""
from datetime import datetime, timezone
import json
from math import isfinite
import os
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile


REFERENCE_CM_1 = 520.6
DEFAULT_NM = 785.0
_BASE = tuple(json.loads(Path(__file__).with_name("axis.json").read_text(encoding="ascii")))
# Conservative station rejection criteria, independent of the Viewer equation.
_MIN_SNR = 12.
_MIN_WIDTH, _MAX_WIDTH = 4., 22.


def _excitation(offset):
    # 783–787 nm is the specified C15471 source range. A larger shift could
    # mean the wrong band, wavelength table, or instrument was supplied.
    if not _number(offset) or not -40 < offset < 40:
        raise ValueError("Invalid Raman shift correction.")
    wavelength = 1e7 / (1e7 / DEFAULT_NM + offset)
    if not 783 <= wavelength <= 787:
        raise ValueError("Correction outside the C15471 source range. Check the reference.")
    return wavelength


def _number(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _axis_offset(axis):
    if axis is None or len(axis) != len(_BASE) or not all(_number(v) for v in axis):
        raise ValueError("Expected a complete C15471 Raman shift axis.")
    offset = axis[0] - _BASE[0]
    if any(abs(v - ref - offset) > 0.00001 for v, ref in zip(axis, _BASE)):
        raise ValueError("The wavelength table does not match this station.")
    _excitation(offset)
    return offset


def _reference_peak(signal):
    """Station quality checks on the nominal axis, independent of prior offset."""
    # The specified laser range moves the expected band by up to 33 cm^-1.
    window = [i for i, x in enumerate(_BASE) if 460 <= x <= 580]
    y = [signal[i] for i in window]
    delta = [b-a for a, b in zip(y, y[1:])]
    drift = median(delta)
    noise = max(1., median(abs(d-drift) for d in delta) / .954)
    left, right = median(y[:5]), median(y[-5:])
    slope = (right-left) / (_BASE[window[-3]]-_BASE[window[2]])
    h = [v-left-slope*(_BASE[i]-_BASE[window[2]]) for i, v in zip(window, y)]
    j = y.index(max(y))
    height = h[j]
    min_height = .1*max(abs(left), abs(right))
    if height < _MIN_SNR*noise or height < min_height:
        detail = f"SNR {height/noise:.2f} (minimum {_MIN_SNR:g})."
        if height < min_height:
            detail += f" Peak height {height:.1f} counts (minimum {min_height:.1f} above background)."
        raise ValueError(f"Silicon peak is too weak above the local background. {detail}")
    if j < 5 or j >= len(y)-5:
        raise ValueError("Peak at the edge of the silicon window.")
    if min(h[j-1], h[j+1]) < .2*height:
        raise ValueError("Isolated spike. A resolved silicon peak is required.")
    for k in range(1, len(y)-1):
        if k == j or h[k] < .45*height or not h[k-1] <= h[k] > h[k+1]:
            continue
        valley = min(h[min(j,k):max(j,k)+1])
        if h[k]-valley > max(.15*height, 3*noise):
            raise ValueError("Ambiguous silicon region. Multiple peaks found.")

    def crossing(step):
        i = j
        while 0 <= i+step < len(h):
            n = i+step
            if h[n] < height/2:
                fraction = (h[i]-height/2)/(h[i]-h[n])
                return _BASE[window[i]] + fraction*(_BASE[window[n]]-_BASE[window[i]])
            i = n
        raise ValueError("Incomplete silicon peak. Both shoulders are required.")

    width = crossing(1)-crossing(-1)
    if not _MIN_WIDTH <= width <= _MAX_WIDTH:
        raise ValueError("Reference peak is too narrow or broad for this station.")
    return window[j], height/noise, width


def propose(axis, raw, dark, *, fit=False):
    """Return a correction for review. dark=None denotes an already subtracted export."""
    previous = _axis_offset(axis)
    frames = (raw,) if dark is None else (raw, dark)
    minimum = -65535 if dark is None else 0
    for frame in frames:
        if frame is None or len(frame) != len(axis) or any(not _number(v) or v < minimum for v in frame):
            raise ValueError("Invalid reference frame or dark counts.")
        if max(frame) >= 65535:
            raise ValueError("Saturated reference frame or dark. Calibration refused.")
    signal = list(raw) if dark is None else [v-d for v, d in zip(raw, dark)]
    pixel, snr, width = _reference_peak(signal)
    peak = axis[pixel]
    if fit:
        from .analysis import fit_peak
        result = fit_peak(axis, signal, peak-25, peak+25, "Lorentzian")
        if (abs(result["center"]-peak) > 3 or not _MIN_WIDTH <= result["fwhm"] <= _MAX_WIDTH
                or result["r_squared"] < .90):
            raise ValueError("Lorentzian fit does not confirm a single silicon peak.")
        peak, width = result["center"], result["fwhm"]
    offset = previous + (REFERENCE_CM_1 - peak)
    return dict(peak_cm_1=peak, reference_cm_1=REFERENCE_CM_1,
                previous_offset_cm_1=previous, offset_cm_1=offset,
                excitation_nm=_excitation(offset), snr=snr, fwhm_cm_1=width,
                method="Lorentzian" if fit else "Maximum")


def _validate(profile):
    if (not isinstance(profile, dict)
            or profile.get("method") not in ("Maximum", "Lorentzian")
            or profile.get("reference_cm_1") != REFERENCE_CM_1
            or not all(_number(profile.get(k)) for k in (
                "peak_cm_1", "previous_offset_cm_1", "offset_cm_1",
                "excitation_nm", "snr", "fwhm_cm_1"))):
        raise ValueError("Invalid silicon calibration profile.")
    previous = profile["previous_offset_cm_1"]
    _excitation(previous)
    offset = profile["offset_cm_1"]
    if (abs(offset - (previous + REFERENCE_CM_1 - profile["peak_cm_1"])) > 1e-6
            or abs(profile["excitation_nm"] - _excitation(offset)) > 1e-8
            or profile["snr"] < _MIN_SNR or not _MIN_WIDTH <= profile["fwhm_cm_1"] <= _MAX_WIDTH):
        raise ValueError("Inconsistent silicon calibration profile.")


def apply_axis(base, profile):
    """Apply a total offset once. Always start with the factory/default axis."""
    if profile is None:
        return list(base)
    if abs(_axis_offset(base)) > 0.00001:
        raise ValueError("Use the default axis to avoid applying a correction twice.")
    _validate(profile)
    return [v + profile["offset_cm_1"] for v in base]


def _profiles(path, serial):
    if not isinstance(serial, str) or not serial.strip():
        raise ValueError("A spectrometer serial number is required.")
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if (not isinstance(document, dict) or document.get("version") != 1
            or not isinstance(document.get("profiles"), dict)):
        raise ValueError("Unexpected calibration file format.")
    return document["profiles"]


def load_profile(path, serial):
    profiles = _profiles(path, serial)
    if serial not in profiles:
        return None
    profile = profiles[serial]
    _validate(profile)
    if (profile.get("serial") != serial or not isinstance(profile.get("utc"), str)
            or not profile["utc"] or not profile.get("source")):
        raise ValueError("Calibration serial or provenance mismatch.")
    return profile


def _write(path, profiles):
    path = Path(path)
    text = json.dumps(dict(version=1, profiles=profiles), allow_nan=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    file = NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name, path)
    finally:
        Path(file.name).unlink(missing_ok=True)


def save_profile(path, serial, proposal, source):
    """The station must authorize the reference and approval before calling."""
    _validate(proposal)
    profiles = _profiles(path, serial)
    if isinstance(source, Path):
        source = str(source)
    if not source or not isinstance(source, (str, dict)):
        raise ValueError("Record the reference spectrum source.")
    profile = dict(proposal, serial=serial, source=source,
                   utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    profiles[serial] = profile
    _write(path, profiles)
    return profile


def reset_profile(path, serial):
    profiles = _profiles(path, serial)
    if serial in profiles:
        del profiles[serial]
        _write(path, profiles)
