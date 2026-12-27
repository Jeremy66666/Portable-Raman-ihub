"""Fixed-XY focus, local per-point focusing and linked fixed-Z scans."""
from contextlib import ExitStack
import csv
import hashlib
import json
import math
import os
import random
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .motion import (Kinesis, MotionError, SERIALS, ACTUATOR_MODEL, ACTUATOR_SERIALS,
                     COUNTS_PER_MM, LEGACY_MAX_MM, at_z_home)
from . import calibration, focus, zero_focus
from .linked_scan import ScanPlan
from .spectrometer import Spectrometer
from .devices import SPECTROMETER

ROOT = Path(__file__).resolve().parents[1]
DLL = ROOT / "vendor/raman/wrrusb2a.dll"
MOTOR = ROOT / "vendor/motor"
DATA = ROOT.parent / "sessions"
AXIS = json.loads((ROOT / "raman/axis.json").read_text(encoding="utf-8"))
ID = ("C15471", SPECTROMETER)
AXES = "XYZ"
XY_CLIP_WARNING_LIMIT = 10  # Per light frame. Never changes raw clipping or safety checks.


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
    focus_mode: str = focus.MODE

    def grid(self):
        for y in range(self.ny):
            row = range(self.nx) if y % 2 == 0 else reversed(range(self.nx))
            for x in row:
                yield self.origin["X"] + x*self.dx, self.origin["Y"] + y*self.dy

    def validate(self, rows=None, *, after_home=False):
        if self.focus_mode != focus.MODE:
            raise ValueError("This station supports only automatic multi-metric focus.")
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


def check_light_frame(raw, info, *, fixed_xy, label):
    """A valid full-scale XY sample is clipped data, never evidence for focus."""
    peak = max(raw)
    limit = info["saturation"]
    if peak > limit or peak > 65535:
        raise RuntimeError(f"Invalid detector count. {label} stopped.")
    if peak < limit:
        return False
    if not fixed_xy or limit != 65535 or info.get("adc_bits") != 16:
        raise RuntimeError(f"Spectrum saturated. {label} stopped.")
    if len(raw) != 2048 or any(type(v) is not int or not 0 <= v <= limit for v in raw):
        raise RuntimeError(f"Invalid detector frame. {label} stopped.")
    return True


def focus_trace_row(name, data):
    metrics = data["focus_metrics"]
    repeat = data.get("confirmation", {})
    return dict(source=name, phase=data["phase"], z_mm=data["position_mm"]["Z"],
                power=data.get("power"), integration_ms=data.get("integration_ms"),
                focus_mode=data["focus_mode"], algorithm=focus.VERSION, **metrics,
                repeat_similarity=repeat.get("similarity"),
                repeat_amplitude_ratio=repeat.get("amplitude_ratio"),
                repeatability=repeat.get("repeatability"),
                confirmed_score=repeat.get("confirmed_score"))


def write_tables(folder, trace, axis, dark, points):
    """Export measured rows only. Completion and motion are handled separately."""
    if trace:
        with (folder/"z_search.csv").open("x", newline="", encoding="utf-8") as fp:
            out = csv.DictWriter(fp, fieldnames=list(trace[0]))
            out.writeheader()
            out.writerows(trace)
            fp.flush()
            os.fsync(fp.fileno())
    with (folder/"spectra.csv").open("x", newline="", encoding="utf-8") as fp:
        out = csv.writer(fp)
        out.writerow(["point","x_mm","y_mm","z_mm","shift_cm-1","counts","dark_subtracted"])
        for i, data in enumerate(points, 1):
            pos = [data["position_mm"][a] for a in AXES]
            out.writerows([i,*pos,w,v,v-d] for w,v,d in zip(axis,data["counts"],dark,strict=True))
        fp.flush()
        os.fsync(fp.fileno())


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


def _linked_dark(folder, plan, sensor):
    """Read only the reference bound to the reviewed Auto Focus, before any move."""
    ref = plan.reference
    raw = (folder.parent / ref.session_id / "dark.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref.dark_sha256:
        raise RuntimeError("The linked Auto Focus dark has changed.")
    source = json.loads(raw)
    dark = source["counts"]
    if (source["session_id"] != ref.session_id or source["simulated"] is not False
            or source["laser"] != "OFF" or source["integration_ms"] != plan.integration_ms
            or source["instrument"] != sensor.info or len(dark) != len(AXIS)
            or any(type(v) is not int or not 0 <= v < sensor.info["saturation"] for v in dark)):
        raise RuntimeError("Auto Focus dark does not match this spectrometer and scan.")
    sensor.link_dark(plan.integration_ms)
    return dark, source["utc"]


def acquire(folder, plan, simulated, cancel, report, *, hardware=None, checkpoint=None,
            reviewed_home=None, profile=None, on_return=None, light=None, scan_guard=None):
    """Only trusted local code supplies a Plan. No client-selected paths/devices."""
    plan.validate()
    if profile and profile["serial"] != ID[1]:
        raise ValueError("The calibration is for a different spectrometer.")
    # One immutable spectral scale for the entire run, independent of the
    # instrument's mechanical Z coordinates and of the display settings.
    axis = calibration.apply_axis(AXIS, profile)
    folder.mkdir(parents=True, exist_ok=False)
    started = timestamp()
    focus_count = point_count = 0
    saturated_points = []
    warning_points = []
    xy_quality = dict(saturated_points=saturated_points, saturation_warning_points=warning_points,
                      saturation_warning_limit=XY_CLIP_WARNING_LIMIT)
    wanted = dict(plan.origin)
    zero = isinstance(plan, zero_focus.ZeroPlan)
    linked = isinstance(plan, ScanPlan)
    if light is not None and (not (zero or linked) or simulated or hardware is not None or light.plan is not plan
                              or light.folder != folder or light.cancel is not cancel):
        raise RuntimeError("Invalid continuous acquisition session.")
    if linked and not simulated and light is None:
        raise RuntimeError("XY scans require a locally reviewed continuous session.")
    if zero and not simulated and hardware is None and light is None:
        raise RuntimeError("Auto Focus requires a locally reviewed continuous session.")
    preset = plan.power if light is not None or linked else "LOW"
    search_result = None
    trace = []
    home = {}
    sensor = None
    operation = "Preflight"
    scan_error = shutdown_error = focus_note = None
    last_position = None
    last_feedback = None

    def wait(duration=0.):
        if cancel.wait(duration):
            raise InterruptedError("Cancelled. No further actions scheduled.")
        if checkpoint is not None:
            checkpoint()
            if cancel.is_set():
                raise InterruptedError("Cancelled. No further actions scheduled.")
        if scan_guard is not None:
            scan_guard()

    def read_position(previous=None):
        nonlocal last_position, last_feedback
        rows = stage.check_ready()
        actual = {a:rows[a]["mm"] for a in AXES}
        if zero:
            if any(abs(actual[a]-plan.origin[a])*COUNTS_PER_MM > 5.0001 for a in "XY"):
                raise RuntimeError("Locked X or Y position changed. Scan stopped.")
            if not trace and wanted["Z"] == 0 and not simulated:
                if not at_z_home(rows["Z"]):
                    raise RuntimeError("Z moved from its confirmed Home position before the search.")
            elif not 0 <= actual["Z"] <= plan.maximum:
                raise RuntimeError(f"Z read {actual['Z']:.8f} mm outside 0–{plan.maximum:g} mm.")
        if any(abs(actual[a]-wanted[a]) > .0011 for a in AXES):
            raise RuntimeError("Position outside tolerance. Scan stopped.")
        if linked and any(not plan.limits[a][0] <= actual[a] <= plan.limits[a][1] for a in AXES):
            raise RuntimeError("Linked scan position outside approved limits.")
        if previous is not None and any(abs(actual[a]-previous[a])*COUNTS_PER_MM > 5.0001 for a in AXES):
            raise RuntimeError("Position changed during capture. Scan stopped.")
        if light is not None and light.worker is not None and not light.end.is_set():
            light.observe(rows)
        last_position = actual
        last_feedback = rows, time.monotonic()
        return actual

    def move(axis, target):
        nonlocal operation
        operation = f"Move {axis} to {target:.5f} mm"
        wait()
        if linked and axis not in ("X", "Y"):
            raise RuntimeError("Fixed-Z scans allow X/Y moves only.")
        if zero and (axis != "Z" or not 0 <= target <= plan.last_target_mm):
            raise RuntimeError("Command outside the approved Z-only plan.")
        read_position()
        if abs(wanted[axis]-target) > 1e-8:
            if light is not None and light.worker is not None and not light.end.is_set():
                progress = light.observe
                if linked:
                    baseline = last_feedback[0]
                    def progress(rows):
                        light.observe(rows, active=axis, baseline=baseline, target=target)
                measured = stage.move(axis, target, progress=progress, abort=light.end)
                if linked:
                    light.arrived(axis, measured)
            else:
                stage.move(axis, target)
            wanted[axis] = target
        wait(.015 if simulated else .15)
        read_position()

    def shot(phase, *, comparison=None):
        nonlocal focus_count, point_count, operation
        wait()
        position = read_position()
        if zero and position["Z"] < 0:
            raise RuntimeError("Negative Z readback before exposure. Scan stopped.")
        operation = f"{preset} {phase} at Z {position['Z']:.5f} mm"
        if light is not None:
            def poll():
                read_position(position)
                if light.worker is None:
                    light.observe(last_feedback[0])
            raw = light.capture(sensor, device, poll)
            if light.count == plan.exposure_count:
                light.end.set()
        else:
            raw = sensor.capture(dark=False)
        read_position(position)
        if light is None and not simulated and focus_count == 0 and point_count == 0:
            report(message=f"First {preset} frame received. Laser OFF readback verified.")
        clipped = check_light_frame(raw, sensor.info, fixed_xy=linked and phase == "point", label="Scan")
        operation = f"Evaluate {phase} spectrum at Z {position['Z']:.5f} mm"
        # Use exactly the same detector pixels and score as before calibration.
        # A constant shift changes band labels, never the focus decision.
        offset = axis[0] - AXIS[0]
        pixels = []
        warn = False
        if clipped:
            measured = None
            pixels = [i for i, v in enumerate(raw) if v == sensor.info["saturation"]]
            warn = len(pixels) > XY_CLIP_WARNING_LIMIT
            metrics = dict(detected=False, score=None, snr=None, prominence_counts=None,
                           area_counts_cm_1=None, noise_counts=None, peak_count=0,
                           strongest_cm_1=None, reason="ADC saturation")
            peaks = []
            evidence = "Saved"
            if warn:
                evidence = (f"SATURATED · raw max {sensor.info['saturation']} · {len(pixels)} clipped "
                            f"pixels · first at {axis[pixels[0]]:.1f} cm⁻¹ · saved for review")
        else:
            measured = focus.measure(AXIS, raw, dark)
            metrics = measured.summary()
            if metrics["strongest_cm_1"] is not None:
                metrics["strongest_cm_1"] += offset
            peaks = [dict(asdict(peak), shift=peak.shift+offset) for peak in measured.peaks]
            evidence = (f"Score {measured.score:.1f}  ·  SNR {measured.snr:.1f}"
                        if measured.peaks else "No supported peak")
        mode = ("manual_fixed_z" if plan.manual else "linked_fixed_z") if linked else focus.MODE
        data = dict(utc=timestamp(), session_id=folder.name, phase=phase, simulated=simulated, position_mm=position,
                    score=metrics["score"], noise=metrics["noise_counts"], counts=raw, xy_index=point_count+1,
                    focus_mode=mode, algorithm=focus.VERSION, focus_metrics=metrics,
                    shift_offset_cm_1=offset, peaks=peaks)
        if linked:
            data.update(saturated=clipped, saturated_pixels=pixels,
                        saturated_pixel_count=len(pixels), saturation_warning=warn,
                        raw_max=max(raw), adc_limit=sensor.info["saturation"])
        if light is not None:
            data.update(illumination=plan.illumination_mode, **plan.preset.metadata, integration_ms=plan.integration_ms,
                        stream_frame=light.count, sdk_enabled_during_capture=True,
                        optical_output_verified=False)
            if linked:
                data.update(acquired_frames=1, saved_frame=1, scan_axis=plan.axis)
                if plan.manual:
                    data["manual_z_mm"] = plan.sample_z
                else:
                    data["focus_session_id"] = plan.reference.session_id
        elif not simulated:
            data["laser_steps"] = sensor.last_steps
        if phase == "point":
            if not linked:
                coarse_peak, fine_peak = comparison
                selection = search_result["fine_selection"] if zero else None
                if zero:
                    data["fine_selection"] = selection
                check = focus.confirmation(coarse_peak, fine_peak, measured, evidence=selection)
                data["confirmation"] = check
                if not check["confirmed"]:
                    save(folder/"rejected_repeat.json", data)
                    raise focus.FocusUnconfirmed("Focus unconfirmed. The independent repeat did not support the candidate.")
            point_count += 1
            name = f"point_{point_count:04d}.json"
        else:
            focus_count += 1
            name = f"focus_{focus_count:04d}.json"
        save(folder/name, data)
        if clipped:
            saturated_points.append(point_count)
        if warn:
            warning_points.append(point_count)
        if zero:
            trace.append(focus_trace_row(name, data))
        report(message=f"XY {data['xy_index']}/{plan.nx*plan.ny}  ·  {phase}  ·  Z {position['Z']:.5f} mm"
                       f"  ·  {evidence}",
               point=point_count, frame=dict(data, shift_cm_1=axis, dark_counts=dark, calibration=profile))
        wait()
        return position["Z"], measured

    try:
        wait()
        if not simulated and not reviewed_home:
            raise RuntimeError("A local Z Home review is required before live autofocus.")
        if simulated:
            stage = DemoStage(plan)
            sensor = DemoSensor(stage)
        elif hardware is not None:
            stage, sensor = hardware
        else:
            stage = (Kinesis(MOTOR, {"Z": (0., plan.maximum)}, cancel, locked_xy=plan.locked_xy)
                     if zero else Kinesis(MOTOR, plan.limits, cancel))
            stopping = light.stopping if light is not None else cancel.is_set
            sensor = Spectrometer(DLL, stopping)
        with stage, ExitStack() as device:
            device.enter_context(sensor)
            if not simulated:
                identity(sensor.info)
                if (light is not None or linked) and plan.integration_ms != 100:
                    operation = ("Verify scan integration with laser disabled" if linked
                                 else "Verify Auto Focus integration with laser disabled")
                    sensor.configure_integration(plan.integration_ms)
                if not zero:
                    plan.validate(stage.check_ready())
                if linked:
                    operation = "Verify reviewed scan position and timing"
                    if plan.review(stage.check_ready()) != reviewed_home:
                        raise RuntimeError("Stage position or configuration changed after review.")
                    if (sensor.info.get("exposure_us") != plan.integration_ms * 1000 or
                            sensor.info.get("cycle_us") != (plan.integration_ms + 100) * 1000):
                        raise RuntimeError(f"Detector timing differs from the reviewed {plan.integration_ms} ms scan.")
                else:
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
            if zero or linked:
                plan.validate(stage.check_ready())
            else:
                plan.validate(stage.check_ready(), after_home=not simulated)
            wait()
            operation = "Dark reference"
            initial = read_position()
            reuse = (linked and not plan.manual and not simulated
                     and plan.reference.matches_dark(preset, plan.integration_ms))
            if reuse:
                dark, dark_utc = _linked_dark(folder, plan, sensor)
            else:
                dark = sensor.capture(dark=True)
                dark_utc = timestamp()
            read_position(initial)
            if max(dark) >= sensor.info["saturation"]:
                raise RuntimeError("Dark frame saturated. Acquisition stopped.")
            # Counts are indexed by pixel. Use the new calibrated axis for this
            # scan's copy and leave the original reference and its time intact.
            save(folder/"dark.json", dict(utc=dark_utc, session_id=folder.name, counts=dark, instrument=sensor.info,
                                          **({"source_session_id": plan.reference.session_id} if reuse else {}),
                                          **({"integration_ms": plan.integration_ms, "laser": "OFF"}
                                             if light is not None or linked else {}),
                                          shift_cm_1=axis, calibration=profile, simulated=simulated))
            if zero and light is not None:
                dark_sha256 = hashlib.sha256((folder/"dark.json").read_bytes()).hexdigest()
            if not simulated:
                detail = "Reused Auto Focus dark." if reuse else "Dark frame saved."
                report(message=detail + " Laser OFF readback confirmed before the first sample.")
            if zero or linked:
                try:
                    wait()
                    if linked:
                        # Approach the first sample in the dark. The same SDK owner
                        # serves the entire route, including moves between samples.
                        for x, y in plan.grid():
                            wait()
                            if wanted["X"] != x:
                                move("X", x)
                            if wanted["Y"] != y:
                                move("Y", y)
                            shot("point")
                    else:
                        search_result, coarse_peak, fine_peak = zero_focus.search(plan, move, shot, report)
                        confirmed, repeat = shot("point", comparison=(coarse_peak, fine_peak))
                        search_result.update(confirmed_z_mm=confirmed, repeat_score=repeat.score,
                                             repeat_peak_cm_1=trace[-1]["strongest_cm_1"], repeat_snr=repeat.snr,
                                             repeatability=trace[-1]["repeatability"],
                                             confirmed_score=trace[-1]["confirmed_score"])
                except focus.FocusUnconfirmed as outcome:
                    focus_note = str(outcome)
                    raise
                except Exception as error:
                    scan_error = str(error) or type(error).__name__
                    raise
                finally:
                    if light is not None:
                        # Shut down before logging. A second failure must not
                        # erase the reason we stopped the original operation.
                        try:
                            light.shutdown(sensor, unconfirmed=bool(focus_note))
                        except Exception as failure:
                            shutdown_error = str(failure) or type(failure).__name__
                            if scan_error:
                                raise RuntimeError(f"{shutdown_error} Original failure during "
                                                   f"{operation}: {scan_error}") from failure
                            operation = "Scan shutdown" if linked else "Auto Focus shutdown"
                            raise
                if linked:
                    wait()
                    if point_count != plan.exposure_count or (light is not None and (
                            light.count != point_count or not light.record.get("off_verified")
                            or not light.record.get("stop_at_final_frame"))):
                        raise RuntimeError("Scan stopped without the full frame count and verified final OFF.")
                    read_position()
                else:
                    if light is not None:
                        search_result["illumination"] = light.record
                        search_result["dark_sha256"] = dark_sha256
                    operation = "Verify final focus position"
                    wait()
                    final_z = read_position()["Z"]
                    if abs(final_z - confirmed)*COUNTS_PER_MM > 5.0001:
                        raise RuntimeError("Z moved after the focus repeat. Check the stage.")
                    search_result["final_z_mm"] = final_z
                    report(message=f"Focus confirmed at Z {confirmed:.5f} mm "
                                   f"(score {search_result['confirmed_score']:.1f}/100). "
                                   f"SDK OFF. Holding Z at {final_z:.5f} mm.")
            else:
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
                        index = focus.choose(samples, coarse=phase=="coarse")
                        center, selected = samples[index]
                        if phase == "coarse":
                            coarse_peak = selected
                        else:
                            focus.check_refinement(coarse_peak, selected)
                        # Real readback can be slightly off target. Keep the next sweep
                        # within the bounds of the original approved search interval.
                        if phase == "coarse":
                            center = min(max(center,plan.origin["Z"]-step), plan.origin["Z"]+step)
                        elif abs(center-plan.origin["Z"]) >= plan.radius-.0011:
                            raise RuntimeError("Fine focus peak at search limit. Check the start position.")
                    move("Z",center)
                    shot("point", comparison=(coarse_peak, selected))
                    move("Z",plan.clearance)
                    report(message=f"Focus confirmed at Z {center:.5f} mm. Returned to clearance Z {plan.clearance:.5f} mm.")
        wait()
        # Publish the actual final encoder readings after both devices close.
        if on_return is not None and not simulated and last_feedback is not None:
            on_return(*last_feedback)
        operation = "Export"
        report(message="Devices released. Writing spectra.csv.")
        def saved_points():
            for i in range(1,point_count+1):
                wait()
                yield json.loads((folder/f"point_{i:04d}.json").read_text(encoding="utf-8"))
        write_tables(folder, trace, axis, dark, saved_points())
        if warning_points:
            report(message=f"Saved {point_count} points · Saturation warnings at {len(warning_points)} "
                           f"of {point_count} points. "
                           "Review the flagged points before analysis.")
        wait()
        save(folder/"completion.json", dict(status="COMPLETED", session_id=folder.name,
             started_utc=started, finished_utc=timestamp(), simulated=simulated,
             point_count=point_count, focus_count=focus_count, plan=asdict(plan), focus_algorithm=focus.VERSION,
             hardware=sensor.info, motor_serials=SERIALS if not simulated else {},
             actuator_profile={} if simulated else dict(model=ACTUATOR_MODEL,expected_serials=ACTUATOR_SERIALS,
                 scale_source="Thorlabs APT issue 44.1 p. 36 (Z8xx nominal actuator travel)"),
             counts_per_mm=COUNTS_PER_MM, axis_source="C15471 785 nm table" + (" + silicon correction" if profile else ""),
             calibration=profile, laser="SIM" if simulated else preset,
             **({"scan_type": plan.operation, **xy_quality} if linked else {}),
             **({"illumination": light.record} if linked and light is not None else {}),
             **({"home_z": home} if home else {}),
             **({"zero_search":search_result} if zero else {})))
        return search_result
    except Exception as exc:
        inconclusive = (isinstance(exc, focus.FocusUnconfirmed) and light is not None
                        and light.record.get("off_verified") is True and not light.marker.exists()
                        and not cancel.is_set() and not shutdown_error)
        if not simulated:
            if zero and light is not None:
                coarse_saved = sum(t["phase"] == "coarse" for t in trace)
                fine_saved = sum(t["phase"] == "fine" for t in trace)
                repeat_saved = point_count + int((folder/"rejected_repeat.json").is_file())
                if focus_note and not inconclusive:
                    report(message=focus_note)
                if not focus_note or scan_error or shutdown_error:
                    report(message=f"Saved {coarse_saved}/{plan.intervals+1} coarse, "
                                   f"{fine_saved}/11 fine and {repeat_saved}/1 repeat. "
                                   f"Stopped during {operation}. No further motion or upload."
                                   + (f" Scan error: {scan_error}" if scan_error else ""))
            else:
                trigger = light.record.get("stop_trigger") if linked and light is not None else None
                report(message=f"Stopped during {operation}. " + (f"{trigger} " if trigger else "") +
                       "No further motion or acquisition.")
        cancelled = cancel.is_set() and (isinstance(exc, InterruptedError) or
            (isinstance(exc, MotionError) and str(exc) in ("Motion cancelled.", "Motor operation canceled.")))
        status = "FOCUS_UNCONFIRMED" if inconclusive else ("STOPPED" if cancelled else "FAILED")
        save(folder/"incomplete.json", dict(status=status,
             simulated=simulated, utc=timestamp(), reason=str(exc), plan=asdict(plan),
             operation=operation, last_verified_mm=last_position, home_z=home,
             **({"illumination": light.record, "shutdown_error": shutdown_error,
                 "scan_error": scan_error or (None if shutdown_error or inconclusive else str(exc)),
                 "focus_note": focus_note, "fine_candidate": search_result,
                 "last_target_mm": plan.last_target_mm,
                 "coarse_planned": plan.intervals + 1,
                 "coarse_saved": coarse_saved, "fine_saved": fine_saved,
                 "repeat_saved": repeat_saved,
                 "repeat_evidence": next((r for r in trace if r["phase"] == "point"), None),
                 "unchecked_repeat": (folder/"unchecked_repeat.json").is_file(),
                 "best_coarse_candidate": max(
                     (t for t in trace if t["phase"] == "coarse" and t["detected"]),
                     key=lambda t: t["score"], default=None)} if zero and light is not None else {}),
             **({"illumination": light.record, "point_count": point_count, **xy_quality,
                 "scan_error": scan_error, "shutdown_error": shutdown_error}
                if linked and light is not None else {}),
             laser_steps=getattr(sensor, "last_steps", [])))
        raise
