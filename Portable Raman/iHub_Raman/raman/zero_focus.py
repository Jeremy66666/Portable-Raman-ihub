"""Bounded, fixed-XY autofocus after one verified Z Home."""
from dataclasses import dataclass, field
import math

from . import focus
from .motion import COUNTS_PER_MM, LEGACY_MAX_MM, POSITION_TOLERANCE, SERIALS, at_z_home
from .spectrometer import Power, validate_integration


@dataclass(frozen=True)
class ZeroPlan:
    origin: dict
    maximum: float
    step: float = 0.04
    start: float = 0.
    nx: int = field(default=1, init=False)
    ny: int = field(default=1, init=False)
    focus_mode: str = focus.MODE
    # An absolute move needs the same encoder allowance at both boundaries.
    # Z=0 is sampled directly after Home, never requested as a parking move.
    clearance: float = field(default=POSITION_TOLERANCE / COUNTS_PER_MM, init=False)
    # Store the SDK preset name so asdict() stays JSON serializable.
    power: str = "LOW"
    integration_ms: int = 100

    @property
    def preset(self):
        if type(self.power) is not str or self.power not in Power.__members__:
            raise ValueError("Choose Low, Medium or High for Auto Focus.")
        return Power[self.power]

    @property
    def illumination_mode(self):
        return "continuous_" + self.preset.name.lower()

    @property
    def settings_label(self):
        return f"{self.preset.label} · {self.preset.value[1]} mW nominal · {self.integration_ms} ms/frame"

    @property
    def locked_xy(self):
        return {a: round(self.origin[a] * COUNTS_PER_MM) for a in "XY"}

    @property
    def first_count(self):
        return math.ceil(self.start * COUNTS_PER_MM)

    @property
    def last_count(self):
        # This is the allowed readback boundary, not a motion target.
        return math.floor(self.maximum * COUNTS_PER_MM)

    @property
    def last_target_count(self):
        return self.last_count - POSITION_TOLERANCE

    @property
    def last_target_mm(self):
        return self.last_target_count / COUNTS_PER_MM

    @property
    def intervals(self):
        return math.ceil((self.last_count-self.first_count) / (self.step * COUNTS_PER_MM))

    @property
    def exposure_count(self):
        return self.intervals + 1 + 11 + 1

    @property
    def light_timeout_s(self):
        # Keep the original allowance for moves and add only extra detector time.
        return 30 + math.ceil((2900 + self.integration_ms) * self.exposure_count / 1000)

    def coarse_counts(self):
        span = self.last_count - self.first_count
        # Keep the original interior lattice. Only the final target needs room
        # for the full Kinesis position tolerance below the absolute stop.
        points = [self.first_count + round(span * i / self.intervals) for i in range(self.intervals)]
        if not points or points[-1] >= self.last_target_count:
            raise ValueError("Insufficient space for the Auto Focus endpoint margin.")
        return points + [self.last_target_count]

    def validate(self, rows=None):
        Power.require(self.preset)
        if type(self.integration_ms) is not int:
            raise ValueError("Enter a whole number of milliseconds for Auto Focus.")
        validate_integration(self.integration_ms)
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
        # Preserve the maximum watchdog duration of the original 513-frame plan.
        if self.light_timeout_s > 30 + 3 * 513:
            raise ValueError("Search exceeds the 1569 s watchdog limit. Shorten integration or reduce the number of positions.")
        self.coarse_counts()  # validate the inset endpoint before approving any motion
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


def select_repeat(coarse, center, fine, targets):
    """Return a measured candidate and a bounded target for one fresh frame."""
    if len(fine) != len(targets) or len(fine) < 3 or not 0 < center < len(coarse)-1:
        raise RuntimeError("Invalid Auto Focus bracket.")
    top = max(range(len(fine)), key=lambda j: fine[j][1].score)
    if top not in (0, len(fine)-1) or not fine[top][1].detected:
        index, evidence = focus.autofocus_candidate(fine)
        best = fine[index][0]
        if not targets[0]/COUNTS_PER_MM < best < targets[-1]/COUNTS_PER_MM:
            raise RuntimeError("Focus unconfirmed. Fine position outside its bracket.")
        return index, best, evidence

    # The coarse points at center +/- 1 share the two fine endpoint targets.
    # Only the next distinct position can supply the missing side of a peak.
    left = top == 0
    outer = center - 2 if left else center + 2
    z, peak = fine[top]
    if not 0 <= outer < len(coarse) or any(
            s.score >= peak.score for j, (_, s) in enumerate(fine) if j != top):
        raise focus.FocusUnconfirmed("Focus unconfirmed. Fine edge has no unique bracketed maximum.")
    target = targets[top]
    if (abs(round(z * COUNTS_PER_MM) - target) > POSITION_TOLERANCE
            or not coarse[0][0] < z < coarse[-1][0]):
        raise RuntimeError("Fine edge outside the measured search interval or target tolerance.")
    bracket = [coarse[outer], *fine] if left else [*fine, coarse[outer]]
    index, evidence = focus.autofocus_candidate(bracket)
    neighbors = (bracket[index-1], bracket[index+1])
    if (index != top + int(left) or evidence["rule"] != "neighbors"
            or not all(s.detected and s.score < peak.score for _, s in neighbors)):
        raise focus.FocusUnconfirmed("Focus unconfirmed. Fine edge lacks two matching detected neighbors.")
    # Reuse the reviewed endpoint command, never extend the sweep by readback error.
    evidence.update(fine_edge="left" if left else "right", outer_coarse_index=outer,
                    neighbor_z_mm=[p for p, _ in neighbors], repeat_target_mm=target/COUNTS_PER_MM)
    return top, target/COUNTS_PER_MM, evidence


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
        return samples

    measured_coarse = sweep("coarse", coarse)
    i = focus.choose(measured_coarse, coarse=True)
    coarse_z, coarse_peak = measured_coarse[i]
    # A fresh Home can supply the first sample at zero. A fine pass moves
    # back from above, so keep its first absolute move inside the same margin.
    lo, hi = max(coarse[i - 1], POSITION_TOLERANCE), coarse[i + 1]
    fine = [lo + round((hi - lo) * j / 10) for j in range(11)]
    report(message=f"Refining the strongest response between {lo/COUNTS_PER_MM:.5f} "
                   f"and {hi/COUNTS_PER_MM:.5f} mm.")
    samples = sweep("fine", fine)
    index, repeat_target, evidence = select_repeat(measured_coarse, i, samples, fine)
    best, fine_peak = samples[index]
    if evidence["rule"] != "neighbors":
        focus.check_refinement(coarse_peak, fine_peak)
    report(message=f"Candidate Z {best:.5f} mm · {evidence['rule']} · checking one independent repeat.")
    move("Z", repeat_target)
    result = dict(fine_selection=evidence, first_detection_mm=first, start_mm=coarse[0]/COUNTS_PER_MM,
                  coarse_count=len(coarse), fine_count=len(fine),
                  coarse_best_mm=coarse_z, best_z_mm=best,
                  coarse_peak=coarse_peak.score, fine_peak=fine_peak.score,
                  coarse_fine_similarity=focus.similarity(coarse_peak, fine_peak),
                  end_mm=coarse[-1]/COUNTS_PER_MM)
    return result, coarse_peak, fine_peak
