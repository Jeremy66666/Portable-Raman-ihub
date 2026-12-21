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

from .motion import Kinesis, SERIALS, COUNTS_PER_MM, LEGACY_MAX_MM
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

    def grid(self):
        for y in range(self.ny):
            row = range(self.nx) if y % 2 == 0 else reversed(range(self.nx))
            for x in row:
                yield self.origin["X"] + x*self.dx, self.origin["Y"] + y*self.dy

    def validate(self, rows=None):
        if any(type(n) is not int or not 1 <= n <= 100 for n in (self.nx, self.ny)) or self.nx*self.ny > 400:
            raise ValueError("Enter 1–100 points per axis and no more than 400 XY points in total.")
        if not all(math.isfinite(v) for v in (self.dx, self.dy, self.radius, self.clearance)):
            raise ValueError("Enter finite numeric values.")
        if not 0.016 <= self.radius <= 1:
            raise ValueError("Z radius must be between 0.016 and 1 mm.")
        for step, n in [(self.dx, self.nx), (self.dy, self.ny)]:
            if n > 1 and abs(step) < 0.003:
                raise ValueError("For multiple points, use an absolute step of at least 0.003 mm.")
        if self.nx*self.ny > 1 and abs(self.clearance-self.origin["Z"]) <= self.radius:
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
                if abs(row["mm"] - start) > .0011:
                    raise RuntimeError("Position changed. Run Check USB and review the scan plan again.")
                margin += abs(row["backlash_counts"]) / COUNTS_PER_MM
            if axis == "Z":
                targets = [start-self.radius, start+self.radius, self.clearance]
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
    if coarse and (best in (0,len(samples)-1) or peak-min(v for _,v,_ in samples) < max(.12*peak,3*noise)):
        raise RuntimeError("Focus at edge or curve too flat. The search range was not extended.")
    return z, peak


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


def acquire(folder, plan, simulated, cancel, report, *, hardware=None, checkpoint=None):
    """Only trusted local code supplies a Plan. No client-selected paths/devices."""
    plan.validate()
    folder.mkdir(parents=True, exist_ok=False)
    started = timestamp()
    focus_count = point_count = 0
    wanted = dict(plan.origin)

    def wait(duration=0.):
        if cancel.wait(duration):
            raise InterruptedError("Cancelled. No further actions scheduled.")
        if checkpoint is not None:
            checkpoint()
            if cancel.is_set():
                raise InterruptedError("Cancelled. No further actions scheduled.")

    def read_position():
        rows = stage.check_ready()
        actual = {a:rows[a]["mm"] for a in AXES}
        if any(abs(actual[a]-wanted[a]) > .0011 for a in AXES):
            raise RuntimeError("Position outside tolerance. Scan stopped.")
        return actual

    def move(axis, target):
        wait()
        read_position()
        if abs(wanted[axis]-target) > 1e-8:
            stage.move(axis, target)
            wanted[axis] = target
        wait(.015 if simulated else .15)
        read_position()

    def shot(phase):
        nonlocal focus_count,point_count
        wait()
        position = read_position()
        raw = sensor.capture(dark=False)
        read_position()
        if max(raw) >= sensor.info["saturation"]:
            raise RuntimeError("Spectrum saturated. Scan stopped.")
        strength, noise = score(raw, dark)
        data = dict(utc=timestamp(), phase=phase, simulated=simulated, position_mm=position, score=strength,
                    noise=noise, counts=raw, xy_index=point_count+1)
        if phase == "point":
            if strength < 6*noise or strength < best_score*.60:
                raise RuntimeError("Repeat signal too weak to confirm focus.")
            point_count += 1
            name = f"point_{point_count:04d}.json"
        else:
            focus_count += 1
            name = f"focus_{focus_count:04d}.json"
        save(folder/name, data)
        report(message=f"XY {data['xy_index']}/{plan.nx*plan.ny}  ·  {phase}  ·  Z {position['Z']:.5f} mm  ·  {strength:.0f}",
               point=point_count, frame=data)
        wait()
        return position["Z"],strength,noise

    try:
        wait()
        if simulated:
            stage = DemoStage(plan)
            sensor = DemoSensor(stage)
        elif hardware is not None:
            stage, sensor = hardware
        else:
            stage = Kinesis(MOTOR, plan.limits, cancel)
            sensor = Spectrometer(DLL, cancel.is_set)
        with stage, sensor:
            if not simulated:
                identity(sensor.info)
            plan.validate(stage.check_ready())
            read_position()
            wait()
            dark = sensor.capture(dark=True)
            if max(dark) >= sensor.info["saturation"]:
                raise RuntimeError("Dark frame saturated. Acquisition stopped.")
            save(folder/"dark.json", dict(utc=timestamp(), counts=dark, instrument=sensor.info,
                                          shift_cm_1=AXIS, simulated=simulated))
            for x,y in plan.grid():
                wait()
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
        wait()
        report(message="Devices released. Writing spectra.csv.")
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
             counts_per_mm=COUNTS_PER_MM, axis_source="legacy main.cpp", laser="SIM" if simulated else "LOW"))
    except Exception as exc:
        save(folder/"incomplete.json", dict(status="STOPPED" if cancel.is_set() else "FAILED",
             simulated=simulated, utc=timestamp(), reason=str(exc), plan=asdict(plan)))
        raise
