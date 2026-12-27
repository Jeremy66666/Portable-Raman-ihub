"""Locally reviewed fixed-Z scans with an explicit manual or Auto Focus source."""
from dataclasses import dataclass
from math import ceil, isfinite

from .motion import COUNTS_PER_MM, LEGACY_MAX_MM, POSITION_TOLERANCE, home_snapshot
from .spectrometer import Power, validate_integration


def validate_shape(operation, axis, nx, ny):
    """Validate the same X/Y dimensions at review and when reading a saved scan."""
    if any(type(n) is not int or not 1 <= n <= 100 for n in (nx, ny)):
        raise ValueError("Use whole point counts from 1 to 100 per axis.")
    if operation == "line_scan":
        if axis not in ("X", "Y") or (ny if axis == "X" else nx) != 1:
            raise ValueError("Line Scan requires X or Y with one position on the fixed axis.")
    elif operation == "grid_scan":
        if axis != "XY" or min(nx, ny) < 2 or nx * ny > 400:
            raise ValueError("Grid needs 2–100 points per axis and at most 400 points total.")
    else:
        raise ValueError("Choose Line or Grid.")
    return nx, ny


def scan_shape(operation, axis, values):
    def points(key):
        v = values.get(key, 10)
        if isinstance(v, str):
            v = v.strip()
            if not (v.isascii() and v.isdecimal() and len(v) <= 3):
                raise ValueError("Enter a whole number of points per moving axis (max 100).")
            return int(v)
        return v

    if operation == "line_scan":
        n = points("points")
        nx, ny = (n, 1) if axis == "X" else (1, n)
    else:
        nx, ny = points("nx"), points("ny")
    return validate_shape(operation, axis, nx, ny)


@dataclass(frozen=True)
class FocusPlane:
    session_id: str
    x: float
    y: float
    confirmed_z_mm: float
    maximum: float
    calibration_id: str = ""
    dark_sha256: str = ""
    focus_power: str = ""
    focus_ms: int = 0

    def matches_dark(self, power, ms):
        return bool(self.dark_sha256) and (power, ms) == (self.focus_power, self.focus_ms)

    @classmethod
    def completed(cls, sid, plan, result):
        # Only the local acquisition worker can issue a plane. No file lookup,
        # browser-specified position or implicit most-recent session.
        light = result["illumination"]
        if light["session_id"] != sid or light["off_verified"] is not True:
            raise RuntimeError("No verified shutdown for this Auto Focus.")
        if abs(result["final_z_mm"] - result["confirmed_z_mm"]) * COUNTS_PER_MM > 5.0001:
            raise RuntimeError("Z moved after the focus repeat.")
        return cls(sid, plan.origin["X"], plan.origin["Y"], result["confirmed_z_mm"], plan.maximum,
                   dark_sha256=result.get("dark_sha256", ""), focus_power=plan.power,
                   focus_ms=plan.integration_ms)


@dataclass(frozen=True)
class ManualPlane:
    manual_z_mm: float


def fixed_z_limits(z):
    """Feedback window only. No Z target is part of an XY scan."""
    tolerance = 5.0001 / COUNTS_PER_MM
    return max(0., z - tolerance), min(LEGACY_MAX_MM["Z"], z + tolerance)


@dataclass(frozen=True)
class ScanPlan:
    operation: str
    reference: FocusPlane | ManualPlane
    origin: dict
    limits: dict
    start_x: float
    start_y: float
    dx: float
    dy: float
    power: str = "LOW"
    integration_ms: int = 100
    axis: str = "Y"
    nx: int | None = None
    ny: int | None = None
    scan_name: str = ""

    def __post_init__(self):
        # The original grid constructor had no axis argument.
        if self.operation == "grid_scan" and self.axis == "Y":
            object.__setattr__(self, "axis", "XY")
        if self.nx is None and self.ny is None:
            nx, ny = scan_shape(self.operation, self.axis, {})
            object.__setattr__(self, "nx", nx)
            object.__setattr__(self, "ny", ny)

    @property
    def preset(self):
        if type(self.power) is not str or self.power not in Power.__members__:
            raise ValueError("Choose Low, Medium or High for the scan.")
        return Power[self.power]

    @property
    def settings_label(self):
        return f"{self.preset.label} · {self.preset.value[1]} mW nominal · {self.integration_ms} ms/frame"

    @property
    def exposure_count(self):
        return self.nx * self.ny

    @property
    def illumination_mode(self):
        return "continuous_" + self.preset.name.lower()

    @property
    def light_timeout_s(self):
        return 30 + ceil((2900 + self.integration_ms) * self.exposure_count / 1000)

    @property
    def continuous_settings(self):
        return self.preset, self.integration_ms, self.illumination_mode, self.exposure_count, self.light_timeout_s

    @property
    def manual(self):
        return isinstance(self.reference, ManualPlane)

    @property
    def sample_z(self):
        return self.reference.manual_z_mm if self.manual else self.reference.confirmed_z_mm

    @property
    def label(self):
        kind = "Grid" if self.operation == "grid_scan" else f"Line {self.axis}"
        name = f"{kind} {self.nx} × {self.ny}"
        return "Manual " + name if self.manual else name

    def grid(self):
        for j in range(self.ny):
            for i in (range(self.nx) if j % 2 == 0 else reversed(range(self.nx))):
                yield self.start_x + i*self.dx, self.start_y + j*self.dy

    def validate(self, rows=None):
        ref = self.reference
        validate_shape(self.operation, self.axis, self.nx, self.ny)
        Power.require(self.preset)
        if type(self.integration_ms) is not int:
            raise ValueError("Enter a whole number of milliseconds for the scan.")
        validate_integration(self.integration_ms)
        # Fail before motion when the SDK's existing continuous-session cap would be exceeded.
        if self.light_timeout_s > 1569:
            raise ValueError("This scan exceeds the 1569 s session limit. Reduce points or integration.")
        if not all(isfinite(v) for v in (self.start_x, self.start_y, self.dx, self.dy,
                                         self.sample_z, *self.origin.values())):
            raise ValueError("Enter finite scan settings.")
        if (self.ny > 1 and abs(self.dy) < .003) or (self.nx > 1 and abs(self.dx) < .003):
            raise ValueError("Set each moving axis step to at least 0.003 mm in magnitude.")
        if self.nx == 1 and self.dx != 0:
            raise ValueError("Line Scan holds X fixed after reaching the first sample.")
        if self.ny == 1 and self.dy != 0:
            raise ValueError("Line Scan holds Y fixed after reaching the first sample.")
        if self.manual:
            if self.sample_z != self.origin["Z"]:
                raise ValueError("Manual scans hold the current Z.")
        elif not 0 < self.sample_z <= ref.maximum <= LEGACY_MAX_MM["Z"]:
            raise ValueError("Invalid Auto Focus plane.")
        if self.limits["Z"] != fixed_z_limits(self.sample_z):
            raise ValueError("Z must remain fixed during XY scans.")
        for axis in "XYZ":
            lo, hi = self.limits[axis]
            current = self.origin[axis]
            if not 0 <= lo < hi <= LEGACY_MAX_MM[axis]:
                raise ValueError(f"Check {axis} travel limits within 0–{LEGACY_MAX_MM[axis]:g} mm.")
            if not self.manual:
                expected = {"X":ref.x, "Y":ref.y, "Z":ref.confirmed_z_mm}[axis]
                if not isfinite(expected) or abs(current - expected)*COUNTS_PER_MM > 5.0001:
                    raise ValueError(f"{axis} changed since Auto Focus. A new focus is required.")
            if not lo <= current <= hi:
                raise ValueError(f"Current {axis} {current:.5f} mm is outside approved travel "
                                 f"({lo:g}–{hi:g} mm). Check the approach to Start.")
            extra = 0
            if rows is not None:
                row = rows[axis]
                if not lo <= row["mm"] <= hi or abs(row["mm"]-current)*COUNTS_PER_MM > 5.0001:
                    raise ValueError(f"{axis} moved after review.")
                extra = abs(row["backlash_counts"])
            if axis == "Z":
                continue
            targets = [xy["XY".index(axis)] for xy in self.grid()]
            # Only actual moves require a target margin. A line may start at
            # home, but a serpentine grid must be able to return to its first X.
            previous = current
            for target in targets:
                if not lo <= target <= hi:
                    raise ValueError(f"{axis} target {target:.6f} mm outside reviewed travel.")
                if target != previous:
                    count = round(target*COUNTS_PER_MM)
                    margin = POSITION_TOLERANCE + extra
                    if (count-margin < lo*COUNTS_PER_MM-1e-7 or count+margin > hi*COUNTS_PER_MM+1e-7):
                        raise ValueError(f"{axis} target {target:.6f} mm needs more margin. Check start and step.")
                previous = target
        return self

    def review(self, rows):
        # Reuse the existing homed-axis, identity, status and reference checks.
        # No Home command is issued on this path.
        snapshot = home_snapshot(rows, from_zero=False)
        self.validate(rows)
        return snapshot


def build_manual_scan(operation, rows, values):
    """Hold the physical height measured at the current local review."""
    if any(not rows.get(a, {}).get("homed") for a in "XYZ"):
        raise ValueError("Manual scans require all axes to be referenced. Check XYZ on site.")
    if any(k in values for k in ("sample_z", "clearance", "Zhi", "Zlo")):
        raise ValueError("XY scans cannot set a Z target.")
    return build_scan(operation, ManualPlane(rows["Z"]["mm"]), rows, values)


def build_scan(operation, reference, rows, values):
    origin = {a: rows[a]["mm"] for a in "XYZ"}
    axis = "XY" if operation == "grid_scan" else values.get("axis", "Y")
    nx, ny = scan_shape(operation, axis, values)
    integration_ms = validate_integration(values.get("integration_ms", 100))
    try:
        limits = {a: (float(values.get(a+"lo", 0)), float(values.get(a+"hi", LEGACY_MAX_MM[a]))) for a in "XY"}
        limits["Z"] = fixed_z_limits(reference.manual_z_mm if isinstance(reference, ManualPlane)
                                     else reference.confirmed_z_mm)
        # The approach may move both axes. Only the steps depend on line direction.
        x = origin["X"] if values.get("start_x", "") == "" else float(values["start_x"])
        y = origin["Y"] if values.get("start_y", "") == "" else float(values["start_y"])
        dx = float(values["dx"]) if nx > 1 else 0.
        dy = float(values["dy"]) if ny > 1 else 0.
    except (ValueError, KeyError, TypeError):
        raise ValueError("Check the start and signed step in mm, and X/Y limits in Scan Setup.") from None
    return ScanPlan(operation, reference, origin, limits, x, y, dx, dy,
                    power=values.get("power", "LOW"), integration_ms=integration_ms, axis=axis,
                    nx=nx, ny=ny, scan_name=values.get("scan_name", "")).validate(rows)
