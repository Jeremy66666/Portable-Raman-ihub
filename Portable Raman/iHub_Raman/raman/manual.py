"""Local reviewed motion commands."""
from dataclasses import dataclass
import math

from .motion import (SERIALS, COUNTS_PER_MM, POLL_MS, POSITION_TOLERANCE, Z_HOME_PROFILE, READ_ONLY, UNREFERENCED,
                     UNSET_STAGE_LIMITS, Z_REFERENCE_BOUNDS,
                     Z_REVIEW_ONLY, _axis_limits, _target_counts, software_limit_blocks)


@dataclass(frozen=True)
class HomeXYZ:
    expected: tuple
    axis = "XYZ"
    action = "home"

    def validate(self, rows):
        self.check_sequence(rows, {})

    def check_sequence(self, rows, settled, *, seeking=None):
        """Keep pending axes at their approved counts and finished axes at zero."""
        if set(rows) != set(SERIALS):
            raise ValueError("Check all three controllers.")
        for a, expected in zip(SERIALS, self.expected, strict=True):
            row = rows[a]
            cfg = row["controller_configuration"]
            bounds = row["stage_min_counts"], row["stage_max_counts"]
            if (row["serial"] != SERIALS[a] or row["model"] != "KDC101"
                    or row["travel_mode"] != 1 or not row["enabled"] or row["faults"]
                    or not 0 <= row["age_ms"] < 2 * POLL_MS or row["status_bits"] & 0xC0
                    or software_limit_blocks(row) or "error" in cfg
                    or any(cfg.get(k) != v for k,v in Z_HOME_PROFILE.items())
                    or not bounds[0] <= 0 <= bounds[1]
                    or tuple(sorted(cfg.items())) != expected[2]
                    or (bounds != expected[3:] and not (a == seeking and
                        expected[3:] == UNSET_STAGE_LIMITS and bounds == Z_REFERENCE_BOUNDS))):
                raise ValueError(f"Home XYZ blocked. Check {a} feedback, Home settings and limits.")
            # The single-axis Home worker alone may observe its transient
            # reference contact and partial SDK bounds, up to its final reread.
            if a == seeking:
                continue
            if row["status_bits"] & 3:
                raise ValueError(f"Home XYZ blocked. A hardware limit switch is active on {a}.")
            allowed = (READ_ONLY, Z_REVIEW_ONLY) if a in settled else (READ_ONLY, UNREFERENCED, Z_REVIEW_ONLY)
            if (row["moving"] or any(i not in allowed for i in row["issues"])
                    or abs(row["counts"] - settled.get(a, expected[0])) > 5
                    or row["homed"] != (a in settled or expected[1])
                    or (a in settled and (abs(row["counts"]) > POSITION_TOLERANCE
                                          or not bounds[0] <= row["counts"] <= bounds[1]))):
                target = settled.get(a, expected[0])
                homed = a in settled or expected[1]
                issues = " ".join(i for i in row["issues"] if i not in allowed)
                raise ValueError(f"Home XYZ blocked on {a}. Expected {target} counts, homed={homed}. "
                                 f"Read {row['counts']} counts, homed={row['homed']}, moving={row['moving']}. "
                                 f"{issues}".rstrip())

    def confirmation(self):
        return "X → Y → Z   ·   Full travel beyond manual limits   ·   Verify laser off and hardware stop ready"


@dataclass(frozen=True)
class ManualCommand:
    axis: str
    action: str
    expected_counts: int
    target_mm: float | None = None
    limits: tuple | None = None

    def validate(self, rows):
        if self.axis not in SERIALS or self.action not in ("home", "move"):
            raise ValueError("Select a valid axis and operation.")
        for name, serial in SERIALS.items():
            row = rows.get(name)
            if not row or row["serial"] != serial or row["model"].upper() != "KDC101":
                raise ValueError(f"Check the {name} controller and run Check USB.")
            if row["moving"] or not row["enabled"] or row.get("faults"):
                raise ValueError(f"Check {name} before moving. " + " ".join(row.get("faults", [])))
            if row.get("status_bits", 0) & 3:
                raise ValueError(f"A hardware limit switch is active on {name}. Check the stage.")
        row = rows[self.axis]
        if type(self.expected_counts) is not int or row["counts"] != self.expected_counts:
            raise ValueError("The position changed. Run Check USB and review the new position.")
        if self.action == "home":
            if self.target_mm is not None or self.limits is not None:
                raise ValueError("Home cannot include a move.")
            return
        if not row["homed"]:
            raise ValueError(f"Home {self.axis} before positioning it.")
        if software_limit_blocks(row):
            raise ValueError(f"Check the {self.axis} controller limit flags and stage settings.")
        if type(self.target_mm) not in (float, int) or not math.isfinite(self.target_mm):
            raise ValueError("Enter a finite target in mm.")
        limits = _axis_limits(self.axis, self.limits)
        if row.get("controller_limits_set") and not row["min_mm"] <= limits[0] < limits[1] <= row["max_mm"]:
            raise ValueError("The specified limits exceed the controller travel limits.")
        if not limits[0] <= row["mm"] <= limits[1]:
            raise ValueError("The current position is outside the specified safe limits.")
        if not limits[0] <= self.target_mm <= limits[1]:
            raise ValueError("The requested position is outside the specified safe limits.")
        if _target_counts(self.axis, row, self.target_mm, limits) == self.expected_counts:
            raise ValueError("The target matches the current encoder count. No motion requested.")

    def confirmation(self):
        heading = f"{self.axis} · {SERIALS[self.axis]}"
        if self.action == "home":
            return f"{heading}   ·   Full travel beyond manual limits   ·   Verify laser off and hardware stop ready"
        target = round(self.target_mm * COUNTS_PER_MM)
        return (f"{heading}   ·   {self.expected_counts / COUNTS_PER_MM:.5f} → {target / COUNTS_PER_MM:.5f} mm"
                f"   ·   {self.expected_counts:,} → {target:,} counts   ·   Limits {self.limits[0]:g}–{self.limits[1]:g} mm")


def prepare(axis, action, rows, step="", target="", low="", high=""):
    if axis == "XYZ" and action == "home" and set(rows) == set(SERIALS):
        command = HomeXYZ(tuple((r["counts"], r["homed"], tuple(sorted(r["controller_configuration"].items())),
                                 r["stage_min_counts"], r["stage_max_counts"]) for r in (rows[a] for a in SERIALS)))
        command.validate(rows)
        return command
    if axis not in SERIALS or axis not in rows:
        raise ValueError("Run Check USB before selecting an axis.")
    current = rows[axis]["counts"]
    if action == "home":
        command = ManualCommand(axis, "home", current)
    else:
        try:
            limits = (float(low), float(high))
        except ValueError:
            raise ValueError(f"Enter verified Min and Max values for {axis} in mm.") from None
        if action in ("-", "+"):
            try:
                increment = float(step)
            except ValueError:
                increment = 0
            if not math.isfinite(increment) or increment <= 0:
                raise ValueError("Enter a positive step in mm.")
            position = current / COUNTS_PER_MM + (increment if action == "+" else -increment)
        elif action == "move":
            try:
                position = float(target)
            except ValueError:
                raise ValueError("Enter an absolute target in mm.") from None
        else:
            raise ValueError("Unknown manual operation.")
        command = ManualCommand(axis, "move", current, position, limits)
    command.validate(rows)
    return command
