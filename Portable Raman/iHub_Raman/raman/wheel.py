"""Read-only position supervision for the three external KDC101 wheels."""
from dataclasses import dataclass
import math
import time

from .motion import (SERIALS, COUNTS_PER_MM, POLL_MS, READ_ONLY, Z_HOME_PROFILE,
                     software_limit_blocks)


# External wheel supervision only. Never use this interval for motor commands.
WHEEL_MAX_MM = 25.0


def monitor_bounds(rows):
    """Prefill the local review. A controller range can only narrow the window."""
    if set(rows) != set(SERIALS):
        raise ValueError("Check all three controllers.")
    bounds = {}
    for axis in SERIALS:
        row = rows[axis]
        lo, hi = 0., WHEEL_MAX_MM
        if row["controller_limits_set"]:
            lo = max(lo, row["min_mm"])
            hi = min(hi, row["max_mm"])
        if not lo < hi:
            raise ValueError(f"Check {axis} controller travel before manual measurement.")
        bounds[axis] = (lo, hi)
    return bounds


def _review_bounds(rows, limits):
    if not isinstance(limits, dict) or set(limits) != set(SERIALS):
        raise ValueError("Review the full XYZ travel volume.")
    result = []
    for axis, (minimum, maximum) in monitor_bounds(rows).items():
        pair = limits[axis]
        if (not isinstance(pair, (tuple, list)) or len(pair) != 2
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in pair)
                or not minimum <= pair[0] < pair[1] <= maximum):
            raise ValueError(f"Check {axis} limits within {minimum:g} to {maximum:g} mm.")
        result.append(tuple(pair))
    return tuple(result)


@dataclass(frozen=True)
class WheelReview:
    limits: tuple
    encoders: tuple
    signature: tuple

    @classmethod
    def review(cls, rows, limits):
        if set(rows) != set(SERIALS):
            raise ValueError("Check all three controllers.")
        bounds = _review_bounds(rows, limits)
        signature = tuple((r["stage_min_counts"], r["stage_max_counts"],
                           tuple(sorted(r["controller_configuration"].items())))
                          for r in (rows[a] for a in SERIALS))
        plan = cls(bounds, tuple(rows[a]["counts"] for a in SERIALS), signature)
        plan.check(rows, fixed=True)
        return plan

    def bounds(self):
        return dict(zip(SERIALS, self.limits, strict=True))

    def check(self, rows, *, fixed=False):
        if set(rows) != set(SERIALS):
            raise RuntimeError("Missing controller feedback.")
        for a, baseline, signature, (lo, hi) in zip(SERIALS, self.encoders, self.signature, self.limits, strict=True):
            row = rows[a]
            cfg = row["controller_configuration"]
            if (row["serial"] != SERIALS[a] or row["model"] != "KDC101"
                    or row["travel_mode"] != 1 or not row["homed"] or not row["enabled"]
                    or not 0 <= row["age_ms"] < 2 * POLL_MS or row["faults"]
                    or row["status_bits"] & 0x203 or software_limit_blocks(row)
                    or any(issue != READ_ONLY for issue in row["issues"])
                    or "error" in cfg or any(cfg.get(k) != v for k, v in Z_HOME_PROFILE.items())
                    or (row["stage_min_counts"], row["stage_max_counts"], tuple(sorted(cfg.items()))) != signature):
                raise RuntimeError(f"Manual XYZ stopped. Check {a} feedback, reference and limits.")
            if fixed and (row["moving"] or abs(row["counts"] - baseline) > 5):
                raise RuntimeError(f"{a} moved before the manual session began.")
            if not lo <= row["counts"] / COUNTS_PER_MM <= hi:
                raise RuntimeError(f"{a} is outside the reviewed window. Check the stage.")


class WheelTrack:
    """Only the acquisition worker writes samples. No interpolation of exposure position."""

    def __init__(self, plan):
        self.plan = plan
        self.still_since = self.anchor = self.current = None
        self.ready = False
        self.window = None

    def observe(self, rows, *, fixed=False):
        self.plan.check(rows, fixed=fixed)
        now = time.monotonic()
        self.encoders = {a:r["counts"] for a,r in rows.items()}
        self.moving = {a:r["moving"] for a,r in rows.items()}
        if any(self.moving.values()):
            self.still_since = None
        elif self.still_since is None or any(abs(self.encoders[a]-self.anchor[a]) > 5 for a in SERIALS):
            self.still_since, self.anchor = now, self.encoders
        self.ready = self.still_since is not None and now - self.still_since >= 2 * POLL_MS / 1000
        self.current = now
        if self.window is not None:
            for a,c in self.encoders.items():
                item = self.window[a]
                item["min"] = min(item["min"], c)
                item["max"] = max(item["max"], c)
                item["moving"] |= self.moving[a] or item["max"] - item["min"] > 5

    def settled(self):
        return self.ready and time.monotonic() - self.current < 2 * POLL_MS / 1000

    def begin(self):
        self.window = {a:dict(start=c, min=c, max=c, moving=self.moving[a]) for a,c in self.encoders.items()}

    def finish(self):
        window, self.window = self.window, None
        for a,c in self.encoders.items():
            window[a]["end"] = c
        return window
