"""Synchronous motion -> verified dark/LOW frame -> durable point -> next move."""
import csv
import json
import math
import os
import random
import statistics
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .motion import (Kinesis, MotionError, SERIALS, ACTUATOR_MODEL, ACTUATOR_SERIALS,
                     COUNTS_PER_MM, LEGACY_MAX_MM, at_z_home)
from . import silicon, zero_focus
from .spectrometer import Spectrometer
from .devices import SPECTROMETER

ROOT = Path(__file__).resolve().parents[1]
DLL = ROOT / "vendor/raman/wrrusb2a.dll"
MOTOR = ROOT / "vendor/motor"
DATA = Path(r"D:\PCL\Raman_Materials\sessions")
AXIS = json.loads((ROOT / "raman/axis.json").read_text(encoding="utf-8"))
ID = ("C15471", SPECTROMETER)
AXES = "XYZ"


def save(path, data):
    tmp = path.with_suffix(".part")
    with tmp.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, allow_nan=False)
        file.flush()
        os.fsync(file.fileno())
    tmp.replace(path)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def session_id():
    return datetime.now().strftime("raman_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]


def identity(info):
    if (info["model"], info["serial"]) != ID or info.get("laser_enabled") is not False:
        raise RuntimeError("Check the spectrometer model, serial number and laser OFF readback.")
    if info["pixels"] != 2048 or info["adc_bits"] != 16 or len(AXIS) != 2048:
        raise RuntimeError("Unexpected pixel count, ADC resolution or calibration table.")


@dataclass(frozen=True)
class Plan:
    origin: dict
    limits: dict
    nx: int
    ny: int
    dx: float
    dy: float
    radius: float
    clearance: float
    focus_mode: str = "broadband"

    def grid(self):
        for y in range(self.ny):
            row = range(self.nx) if y % 2 == 0 else reversed(range(self.nx))
            for x in row:
                yield self.origin["X"] + x*self.dx, self.origin["Y"] + y*self.dy

    def validate(self, rows=None, *, after_home=False):
        if self.focus_mode not in ("broadband", "silicon"):
            raise ValueError("Choose broadband or silicon autofocus.")
        if any(type(n) is not int or not 1 <= n <= 100 for n in (self.nx, self.ny)) or self.nx*self.ny > 400:
            raise ValueError("Enter 1–100 points per axis and no more than 400 XY points in total.")
        if not all(math.isfinite(v) for v in (self.dx, self.dy, self.radius, self.clearance)):
            raise ValueError("Enter finite numeric values.")
        if not 0.016 <= self.radius <= 1:
            raise ValueError("Z radius must be between 0.016 and 1 mm.")
        for step, n in [(self.dx, self.nx), (self.dy, self.ny)]:
            if n > 1 and abs(step) < 0.003:
                raise ValueError("For multiple points, use an absolute step of at least 0.003 mm.")
        if abs(self.clearance-self.origin["Z"]) <= self.radius:
            raise ValueError("Set Clearance Z outside the focus window and verify the retraction direction.")
        for axis in AXES:
            lo, hi = self.limits[axis]
            start = self.origin[axis]
            if not (0 <= lo < hi <= LEGACY_MAX_MM[axis] and lo <= start <= hi):
                raise ValueError(f"{axis} must be within the confirmed limits, inside 0–{LEGACY_MAX_MM[axis]:g} mm.")
            margin = 1 / COUNTS_PER_MM
            if rows is not None:
                row = rows[axis]
                if not row["ready"] or row["serial"] != SERIALS[axis]:
                    raise RuntimeError(f"{axis} is not ready. Check homing, enable status and limits. {row['issues']}")
                expected = 0. if after_home and axis == "Z" else start
                if abs(row["mm"] - expected) > .0011:
                    raise RuntimeError("Position changed. Run Check USB and review the scan plan again.")
                margin += abs(row["backlash_counts"]) / COUNTS_PER_MM
            if axis == "Z":
                targets = [start-self.radius, start+self.radius, self.clearance]
            elif (axis == "X" and self.nx == 1) or (axis == "Y" and self.ny == 1):
                # There is no travel or backlash excursion on a stationary axis.
                # Serial, position and controller interlocks above still apply.
                continue
            else:
                targets = [p[AXES.index(axis)] for p in self.grid()]
            if not all(lo+margin <= target <= hi-margin for target in targets):
                raise ValueError(f"{axis} travel or backlash exceeds the confirmed limits.")
        return self


DEMO = Plan(dict(X=6., Y=8., Z=4.), {a:[1.,12.] for a in AXES}, 2, 2, .05, .05, .08, 3.7)


def score(frame, dark):
    """Median-3 removes isolated spikes. Estimate prominent Raman peaks above
    a local baseline, with a robust first-difference noise estimate."""
    raw = [p-d for p,d,w in zip(frame,dark,AXIS) if 250 <= w <= 2400]
    sm = [sorted(raw[i-1:i+2])[1] for i in range(1,len(raw)-1)]
    diff = [abs(a-b) for a,b in zip(raw,raw[1:])]
    noise = max(1., statistics.median(diff)/.954)
    # Local top-hat contrast against two side bands, in ADC counts.
    peaks = [sm[i] - (sm[i-16]+sm[i+16])/2 for i in range(16,len(sm)-16)]
    strength = sum(sorted(peaks, reverse=True)[:12])/12
    return max(0.,strength-2*noise), noise


def choose(samples, coarse):
    best = max(range(len(samples)), key=lambda i: samples[i][1])
    z, peak, noise = samples[best]
    if peak < 6*noise:
        raise RuntimeError("Focus signal too weak. Check the sample and starting height.")
    edge = max(samples[0][1], samples[-1][1])
    if best in (0,len(samples)-1) or peak-edge < max((.12 if coarse else .05)*peak,3*noise):
        raise RuntimeError(("Coarse" if coarse else "Fine") + " focus at edge or curve too flat. The search range was not extended.")
    return z, peak


def focus_trace_row(plan, name, data):
    """Keep the silicon peak columns empty for a broadband contrast measurement."""
    strength, noise = data["score"], data["noise"]
    line = data["silicon"] if plan.focus_mode == "silicon" else None
    return {"source": name, "phase": data["phase"], "z_mm": data["position_mm"]["Z"],
            "detected": plan.detected(strength, noise),
            "peak_cm-1": line["peak_cm_1"] if line else None,
            "snr": line["snr"] if line else None,
            "contrast_counts": strength, "noise_counts": noise,
            "focus_mode": plan.focus_mode, "score_to_noise": strength / noise}


class DemoStage:
    def __init__(self, plan):
        self.pos = dict(plan.origin)

    def __enter__(self):
        return self

    def __exit__(self,*args):
        pass

    def check_ready(self):
        return {a:dict(ready=True, serial=SERIALS[a], mm=p, backlash_counts=0, issues=[])
                for a,p in self.pos.items()}

    def move(self,a,p):
        self.pos[a] = p
        return p


class DemoSensor(DemoStage):
    def __init__(self, stage):
        self.stage = stage
        self.rng = random.Random(37)
        self.info = dict(model="SIMULATION", serial="SIM", saturation=65535, exposure_us=100000)

    def capture(self, *, dark):
        x,y,z = (self.stage.pos[a] for a in AXES)
        target = 4.02 + .16*(x-6) - .10*(y-8)
        intensity = 0 if dark else 2600*math.exp(-((z-target)/.045)**2)
        return [3800 + self.rng.randint(-15,15) + round(intensity*(
            math.exp(-((w-1002)/6)**2) + .8*math.exp(-((w-1580)/8)**2))) for w in AXIS]


class SiliconDemoSensor(DemoSensor):
    """Synthetic line plus a stronger off-target peak with a different focus."""
    def capture(self, *, dark):
        x, y, z = (self.stage.pos[a] for a in AXES)
        target = 6.372 if getattr(self,"from_zero",False) else 4.02 + .16*(x-6) - .10*(y-8)
        si = 0 if dark else 1550*math.exp(-((z-target)/.038)**2)
        if getattr(self,"from_zero",False) and not dark:
            # A weaker early silicon response tests whether search stops too soon.
            si += 390*math.exp(-((z-1.625)/.05)**2)
        other = 0 if dark else 3500*math.exp(-((z-3.96)/.03)**2)
        return [3800 + self.rng.randint(-10,10) + round(
            si*math.exp(-.5*((x-silicon.REFERENCE)/4.25)**2) +
            other*math.exp(-.5*((x-1002)/5)**2)) for x in AXIS]


def acquire(folder, plan, simulated, cancel, report, *, hardware=None, checkpoint=None,
            reviewed_home=None):
    """Only trusted local code supplies a Plan. No client-selected paths/devices."""
    plan.validate()
    folder.mkdir(parents=True, exist_ok=False)
    started = timestamp()
    focus_count = point_count = 0
    wanted = dict(plan.origin)
    zero = isinstance(plan, zero_focus.ZeroPlan)
    search_result = None
    trace = []
    home = {}
    sensor = None
    operation = "Preflight"
    last_position = None

    def wait(duration=0.):
        if cancel.wait(duration):
            raise InterruptedError("Cancelled. No further actions scheduled.")
        if checkpoint is not None:
            checkpoint()
            if cancel.is_set():
                raise InterruptedError("Cancelled. No further actions scheduled.")

    def read_position(previous=None):
        nonlocal last_position
        rows = stage.check_ready()
        actual = {a:rows[a]["mm"] for a in AXES}
        if zero:
            if any(abs(actual[a]-plan.origin[a])*COUNTS_PER_MM > 5.0001 for a in "XY"):
                raise RuntimeError("Locked X or Y position changed. Scan stopped.")
            if not trace and wanted["Z"] == 0 and not simulated:
                if not at_z_home(rows["Z"]):
                    raise RuntimeError("Z moved from its confirmed Home position before the search.")
            elif not 0 <= actual["Z"] <= plan.maximum:
                raise RuntimeError("Z outside the reviewed search interval.")
        if any(abs(actual[a]-wanted[a]) > .0011 for a in AXES):
            raise RuntimeError("Position outside tolerance. Scan stopped.")
        if previous is not None and any(abs(actual[a]-previous[a])*COUNTS_PER_MM > 5.0001 for a in AXES):
            raise RuntimeError("Position changed during capture. Scan stopped.")
        last_position = actual
        return actual

    def move(axis, target):
        nonlocal operation
        operation = f"Move {axis} to {target:.5f} mm"
        wait()
        if zero and (axis != "Z" or not 0 <= target <= plan.maximum):
            raise RuntimeError("Command outside the approved Z-only plan.")
        read_position()
        if abs(wanted[axis]-target) > 1e-8:
            stage.move(axis, target)
            wanted[axis] = target
        wait(.015 if simulated else .15)
        read_position()

    def shot(phase):
        nonlocal focus_count,point_count,operation
        wait()
        position = read_position()
        if zero and position["Z"] < 0:
            raise RuntimeError("Negative Z readback before exposure. Scan stopped.")
        operation = f"LOW {phase} at Z {position['Z']:.5f} mm"
        raw = sensor.capture(dark=False)
        read_position(position)
        if not simulated and focus_count == 0 and point_count == 0:
            report(message="First LOW frame received. SDK enable readback 1, then 0 after capture. Laser OFF readback verified.")
        if max(raw) >= sensor.info["saturation"]:
            raise RuntimeError("Spectrum saturated. Scan stopped.")
        line = None
        if plan.focus_mode == "silicon":
            line = silicon.analyze(AXIS, raw, dark, sensor.info["saturation"])
            noise = line["noise_counts"] or 1.
            # Recover local median peak contrast in counts. SNR alone rewards
            # frames with a low noise estimate rather than a strong Si line.
            strength = line["snr"]*noise if line["detected"] else 0.
        else:
            strength, noise = score(raw, dark)
        data = dict(utc=timestamp(), phase=phase, simulated=simulated, position_mm=position, score=strength,
                    noise=noise, counts=raw, xy_index=point_count+1, focus_mode=plan.focus_mode)
        if line is not None:
            data["silicon"] = line
        if not simulated:
            data["laser_steps"] = sensor.last_steps
        if phase == "point":
            if strength < 6*noise or strength < best_score*.60:
                raise RuntimeError("Repeat signal too weak to confirm focus.")
            point_count += 1
            name = f"point_{point_count:04d}.json"
        else:
            focus_count += 1
            name = f"focus_{focus_count:04d}.json"
        save(folder/name, data)
        if zero:
            trace.append(focus_trace_row(plan, name, data))
        suffix = ("  ·  " + line["summary"]) if line is not None and phase == "point" else ""
        report(message=f"XY {data['xy_index']}/{plan.nx*plan.ny}  ·  {phase}  ·  Z {position['Z']:.5f} mm  ·  {strength:.0f}{suffix}",
               point=point_count, frame=data)
        wait()
        return position["Z"],strength,noise

    try:
        wait()
        if not simulated and not reviewed_home:
            raise RuntimeError("A local Z Home review is required before live autofocus.")
        if simulated:
            stage = DemoStage(plan)
            sensor = (SiliconDemoSensor if plan.focus_mode == "silicon" else DemoSensor)(stage)
            if zero:
                sensor.from_zero = True
        elif hardware is not None:
            stage, sensor = hardware
        else:
            stage = (Kinesis(MOTOR, {"Z": (0., plan.maximum)}, cancel, locked_xy=plan.locked_xy)
                     if zero else Kinesis(MOTOR, plan.limits, cancel))
            sensor = Spectrometer(DLL, cancel.is_set)
        with stage, sensor:
            if not simulated:
                identity(sensor.info)
                if not zero:
                    plan.validate(stage.check_ready())
                operation = "Z Home preflight"
                home = dict(before=reviewed_home, reviewed_start_utc=started)
                report(message="Z Home first. Checking laser OFF and fixed X/Y before motion.")
                wait()
                operation = "Z Home"
                home["start_utc"] = timestamp()
                home["feedback"] = {}
                rows = stage.home_for_focus(reviewed_home, sensor.verify_off, diagnostics=home["feedback"])
                wanted["Z"] = 0.
                home.update(finished_utc=timestamp(), after_counts={a: rows[a]["counts"] for a in AXES})
                save(folder/"home_z.json", home)
                report(message=f"Z Home confirmed at {rows['Z']['mm']:.6f} mm "
                               f"({rows['Z']['counts']} counts). X and Y held. Checking laser OFF.")
                operation = "Post-home validation"
                wait()
                sensor.verify_off()
            if zero:
                plan.validate(stage.check_ready())
            else:
                plan.validate(stage.check_ready(), after_home=not simulated)
            wait()
            operation = "Dark frame"
            initial = read_position()
            dark = sensor.capture(dark=True)
            read_position(initial)
            if max(dark) >= sensor.info["saturation"]:
                raise RuntimeError("Dark frame saturated. Acquisition stopped.")
            save(folder/"dark.json", dict(utc=timestamp(), counts=dark, instrument=sensor.info,
                                          shift_cm_1=AXIS, simulated=simulated))
            if not simulated:
                report(message="Dark frame saved. Laser OFF readback confirmed before the first sample.")
            for x,y in plan.grid():
                wait()
                if zero:
                    search_result = zero_focus.search(plan, move, shot, choose, report)
                    best_score = max(search_result["coarse_peak"], search_result["fine_peak"])
                    confirmed, repeat, _ = shot("point")
                    search_result.update(confirmed_z_mm=confirmed, repeat_score=repeat,
                                         repeat_peak_cm_1=trace[-1]["peak_cm-1"], repeat_snr=trace[-1]["snr"],
                                         repeat_score_to_noise=trace[-1]["score_to_noise"])
                    move("Z", 0.)
                    returned = read_position()["Z"]
                    search_result["returned_z_mm"] = returned
                    report(message=f"{plan.focus_mode.capitalize()} focus confirmed at Z {confirmed:.5f} mm. "
                                   f"Returned to Z {returned:.5f} mm. X and Y fixed.")
                    continue
                if (x,y) != (wanted["X"],wanted["Y"]):
                    move("Z",plan.clearance)
                    move("X",x)
                    move("Y",y)
                center = plan.origin["Z"]
                for phase, step in (("coarse",plan.radius/2), ("fine",plan.radius/4)):
                    samples = []
                    for i in range(-2,3):
                        move("Z",center+i*step)
                        samples.append(shot(phase))
                    if plan.focus_mode == "silicon" and not any(v for _,v,_ in samples):
                        raise RuntimeError(f"No resolved silicon line in the {phase} scan. No focus selected.")
                    center,best_score = choose(samples,phase=="coarse")
                    # Real readback can be slightly off target. Keep the next sweep
                    # within the bounds of the original approved search interval.
                    if phase == "coarse":
                        center = min(max(center,plan.origin["Z"]-step), plan.origin["Z"]+step)
                    elif abs(center-plan.origin["Z"]) >= plan.radius-.0011:
                        raise RuntimeError("Fine focus peak at search limit. Check the start position.")
                move("Z",center)
                shot("point")
                move("Z",plan.clearance)
                report(message=f"Focus confirmed at Z {center:.5f} mm. Returned to clearance Z {plan.clearance:.5f} mm.")
        wait()
        operation = "Export"
        report(message="Devices released. Writing spectra.csv.")
        if zero:
            with (folder/"z_search.csv").open("x", newline="", encoding="utf-8") as fp:
                out = csv.DictWriter(fp, fieldnames=list(trace[0]))
                out.writeheader()
                out.writerows(trace)
                fp.flush()
                os.fsync(fp.fileno())
        with (folder/"spectra.csv").open("x",newline="",encoding="utf-8") as fp:
            out = csv.writer(fp)
            out.writerow(["point","x_mm","y_mm","z_mm","shift_cm-1","counts","dark_subtracted"])
            for i in range(1,point_count+1):
                wait()
                data = json.loads((folder/f"point_{i:04d}.json").read_text(encoding="utf-8"))
                pos = [data["position_mm"][a] for a in AXES]
                out.writerows([i,*pos,w,v,v-d] for w,v,d in zip(AXIS,data["counts"],dark))
            fp.flush()
            os.fsync(fp.fileno())
        wait()
        save(folder/"completion.json", dict(status="COMPLETED", session_id=folder.name,
             started_utc=started, finished_utc=timestamp(), simulated=simulated,
             point_count=point_count, focus_count=focus_count, plan=asdict(plan),
             hardware=sensor.info, motor_serials=SERIALS if not simulated else {},
             actuator_profile={} if simulated else dict(model=ACTUATOR_MODEL,expected_serials=ACTUATOR_SERIALS,
                 scale_source="Thorlabs APT issue 44.1 p. 36 (Z8xx nominal actuator travel)"),
             counts_per_mm=COUNTS_PER_MM, axis_source="legacy main.cpp", laser="SIM" if simulated else "LOW",
             **({"home_z": home} if home else {}),
             **({"zero_search":search_result} if zero else {})))
        return search_result
    except Exception as exc:
        if not simulated:
            report(message=f"Stopped during {operation}. No further motion or acquisition.")
        cancelled = cancel.is_set() and (isinstance(exc, InterruptedError) or
            (isinstance(exc, MotionError) and str(exc) in ("Motion cancelled.", "Motor operation canceled.")))
        save(folder/"incomplete.json", dict(status="STOPPED" if cancelled else "FAILED",
             simulated=simulated, utc=timestamp(), reason=str(exc), plan=asdict(plan),
             operation=operation, last_verified_mm=last_position, home_z=home,
             laser_steps=getattr(sensor, "last_steps", [])))
        raise
