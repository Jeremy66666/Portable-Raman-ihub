"""Bounded, fixed-XY autofocus after one verified Z Home."""
from dataclasses import dataclass, field
import math

from . import focus
from .motion import COUNTS_PER_MM, LEGACY_MAX_MM, SERIALS, at_z_home


@dataclass(frozen=True)
class ZeroPlan:
    origin: dict
    maximum: float
    step: float = 0.04
    start: float = 0.
    nx: int = field(default=1, init=False)
    ny: int = field(default=1, init=False)
    focus_mode: str = focus.MODE
    clearance: float = field(default=0., init=False)

    @property
    def locked_xy(self):
        return {a: round(self.origin[a] * COUNTS_PER_MM) for a in "XY"}

    @property
    def first_count(self):
        return math.ceil(self.start * COUNTS_PER_MM)

    @property
    def last_count(self):
        # Round toward zero. Never round the last sample past the reviewed stop.
        return math.floor(self.maximum * COUNTS_PER_MM)

    @property
    def intervals(self):
        return math.ceil((self.last_count-self.first_count) / (self.step * COUNTS_PER_MM))

    @property
    def exposure_count(self):
        return self.intervals + 1 + 11 + 1

    def coarse_counts(self):
        span = self.last_count - self.first_count
        return [self.first_count + round(span * i / self.intervals) for i in range(self.intervals + 1)]

    def validate(self, rows=None):
        if self.focus_mode != focus.MODE:
            raise ValueError("This station supports only automatic multi-metric focus.")
        if (set(self.origin) != set(SERIALS) or
                any(type(v) not in (float, int) or not math.isfinite(v)
                    for v in (*self.origin.values(), self.maximum, self.step, self.start))):
            raise ValueError("Use finite positions, a verified upper Z stop and a coarse step in mm.")
        if self.origin["Z"] != 0:
            raise ValueError("The search origin must be Z zero after Home.")
        if any(not 0 <= self.origin[a] <= LEGACY_MAX_MM[a] for a in "XY"):
            raise ValueError("Check the fixed X and Y positions.")
        if not 0 <= self.start < self.maximum:
            raise ValueError("First sample must be at or above zero and below the safe Z stop.")
        if self.start and self.start < .003:
            raise ValueError("Use 0 or a first sample of at least 0.003 mm.")
        if not 0 < self.maximum <= LEGACY_MAX_MM["Z"] or not .02 <= self.step <= .10:
            raise ValueError("Enter a verified positive Z stop within the 20 mm software cap and a step of 0.02–0.10 mm.")
        if not 4 <= self.intervals <= 500:
            raise ValueError("Use 4–500 coarse intervals. Do not widen travel to meet this requirement.")
        if rows is not None:
            for a, serial in SERIALS.items():
                row = rows[a]
                if not row["ready"] or row["serial"] != serial or not row.get("homed", True):
                    raise RuntimeError(f"Check {a} status before the Z search.")
                if a != "Z" and abs(row["mm"] - self.origin[a]) * COUNTS_PER_MM > 5.0001:
                    raise RuntimeError(f"Locked {a} position changed.")
            if (rows["Z"]["mm"] != 0 or rows["Z"].get("counts", 0) != 0) and not at_z_home(rows["Z"]):
                raise RuntimeError("Z has moved from zero. Check USB again.")
            if rows["Z"]["backlash_counts"] != 0:
                raise RuntimeError("Backlash compensation could cross zero. Search blocked.")
        return self

    def grid(self):
        yield self.origin["X"], self.origin["Y"]


# Only the simulation path uses these values. The live upper bound starts blank.
ZERO_DEMO = ZeroPlan(dict(X=0., Y=0., Z=0.), 10., start=.1)


def search(plan, move, shot, report):
    """Only Z can move. Refine the best observed position inside its bracket."""
    coarse = plan.coarse_counts()
    first = None

    def sweep(phase, targets):
        nonlocal first
        samples = []
        for i, target in enumerate(targets):
            if phase != "coarse" or i or target:
                move("Z", target / COUNTS_PER_MM)
            z, measured = shot(phase)
            if samples and z <= samples[-1][0]:
                raise RuntimeError("Z did not advance through the search grid.")
            samples.append((z, measured))
            if first is None and measured.detected:
                first = z
                report(message=f"First supported signal at Z {z:.5f} mm. Comparing the full interval.")
        index = focus.choose(samples, coarse=phase == "coarse")
        return index, samples[index]

    i, (coarse_z, coarse_peak) = sweep("coarse", coarse)
    lo, hi = coarse[i - 1], coarse[i + 1]
    fine = [lo + round((hi - lo) * j / 10) for j in range(11)]
    report(message=f"Refining the strongest response between {lo/COUNTS_PER_MM:.5f} "
                   f"and {hi/COUNTS_PER_MM:.5f} mm.")
    _, (best, fine_peak) = sweep("fine", fine)
    focus.check_refinement(coarse_peak, fine_peak)
    if not lo/COUNTS_PER_MM < best < hi/COUNTS_PER_MM:
        raise RuntimeError("Focus unconfirmed. Fine position outside its bracket.")
    move("Z", best)
    result = dict(first_detection_mm=first, start_mm=coarse[0]/COUNTS_PER_MM,
                  coarse_count=len(coarse), fine_count=len(fine),
                  coarse_best_mm=coarse_z, best_z_mm=best,
                  coarse_peak=coarse_peak.score, fine_peak=fine_peak.score,
                  coarse_fine_similarity=focus.similarity(coarse_peak, fine_peak),
                  end_mm=coarse[-1]/COUNTS_PER_MM)
    return result, coarse_peak, fine_peak
