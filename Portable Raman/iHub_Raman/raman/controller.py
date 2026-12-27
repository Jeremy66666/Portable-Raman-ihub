"""One controller per station. Only the local UI can approve a physical plan."""
import copy
from collections import deque
from dataclasses import replace
import json
import re
import secrets
import threading
import time

from . import calibration, focus, reference, transfer
from .diagnostics import inspect
from .live import LiveFrames
from .wheel import WheelReview
from .workflow import DATA, DLL, MOTOR, AXIS, ID, acquire, session_id, identity, save, timestamp
from .motion import Kinesis, MotionError, active_limits, software_limits, home_snapshot
from .spectrometer import Power, Spectrometer, validate_integration
from .spectrum_data import current_reference, reference_proposal
from .zero_focus import ZeroPlan
from .linked_scan import FocusPlane, ScanPlan
from .session_names import check_scan_name, valid_session
from .focus_light import (FocusLight, FocusOffReview, OFF_REVIEW, export_recovered_focus, off_summary,
                          retry_readback_only, saved_repeat_notice)

MANUAL_LASER = ("LASER_STARTING", "LASER_ENABLED", "LASER_STOPPING")
SCAN_UI_TIMEOUT_S = .8


class Controller:
    def __init__(self, data=DATA):
        self.data = data
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.hold = threading.Event()
        self.events = deque(maxlen=1200)
        self.display_kind = ""
        self.active = False
        self.closing = False
        self.approval = None
        self.usb = {}
        self.motion_rows = {}
        self.motion_axis = None
        self.frame = None
        self.history = []
        self.state = dict(state="IDLE", message="Waiting for the USB check.", session_id="", point=0,
                          total=0, task_id="", destination=transfer.DESTINATION, simulated=False)
        self.last_probe = 0
        self.last_ui_tick = 0.
        self.ui_phase = "waiting for window events"
        self.focus_light = None
        self.linked_scan = None
        self.live = None
        self.manual_marker = self.data / "laser_checks" / "manual_pending.json"
        self.laser_fault = self.manual_marker.exists()
        self.profile_path = self.data.parent / "Portable_Raman_Config" / "calibration.json"
        self.profile = None
        self.calibration_id = ""
        self.focus_plane = None
        self.profile_error = ""
        self.reference_frame = None
        self.reference_plane = None
        try:
            self.profile = calibration.load_profile(self.profile_path, ID[1])
        except (ValueError, OSError) as exc:
            self.profile_error = str(exc)
            self.report(message=f"Calibration unavailable. Using nominal 785 nm. {exc}")

    def set_calibration(self, proposal=None, source=None, frame=None, *, focused_session=""):
        """Local settings only. Arming a scan locks the current calibration."""
        with self.lock:
            self._idle()
            plane = self.reference_plane if focused_session else None
            if focused_session and (
                    plane is None or plane.session_id != focused_session or not proposal
                    or not frame or frame.get("reference_kind") != "silicon_focus"
                    or frame.get("session_id") != focused_session or not source
                    or source.get("origin") != "Station" or self.manual_marker.exists()):
                raise ValueError("This calibration no longer matches the confirmed focus.")
            if proposal is None:
                calibration.reset_profile(self.profile_path, ID[1])
                self.profile = None
            else:
                if not frame or not source or not current_reference(frame):
                    raise ValueError("Review a reference acquired today.")
                if source.get("origin") == "Station":
                    if (frame is not self.reference_frame or frame is not self.frame or
                            frame.get("session_id") != source.get("session_id") or
                            frame.get("instrument", {}).get("serial") != ID[1]):
                        raise ValueError("The reference changed. Review a current measurement.")
                elif source.get("origin") != "Viewer" or frame.get("format") != "RamanSpectrumViewer":
                    raise ValueError("Unknown calibration source.")
                if proposal != reference_proposal(frame, proposal["method"] == "Lorentzian"):
                    raise ValueError("The spectrum changed. Review the reference again.")
                self.profile = calibration.save_profile(self.profile_path, ID[1], proposal, source)
            self.calibration_id = secrets.token_hex(16) if self.profile else ""
            # Only a correction calculated from this exact repeat may retain Z.
            self.focus_plane = replace(plane, calibration_id=self.calibration_id) if plane else None
            self.reference_plane = None
            self.profile_error = ""
            self.reference_frame = None
            self.report(message="Wavenumber settings saved for future acquisitions. Saved spectra unchanged.")

    def _expire(self):
        if self.approval and time.monotonic() >= self.approval[1]:
            self.approval = None
            self.report(state="IDLE",message="Scan approval expired.")

    def snapshot(self):
        with self.lock:
            self._expire()
            return self.state.copy()

    def report(self, **change):
        with self.lock:
            if "frame" in change:
                previous = self.frame
                self.frame = change.pop("frame")
                if self.frame["phase"] == "dark":
                    self.display_kind = "Dark reference"
                    self.history = []
                elif (self.frame["phase"] == "coarse" and previous
                      and previous.get("xy_index") != self.frame.get("xy_index")):
                    self.history = []
                if self.frame["phase"] in ("coarse", "fine"):
                    self.history.append((self.frame["position_mm"]["Z"],self.frame["score"]))
            self.state.update(change)
            if "message" in change:
                self.events.append((time.strftime("%H:%M:%S"), self.state["state"], change["message"]))

    def _idle(self, *, checking=False):
        self._expire()
        if self.closing:
            raise RuntimeError("Station shutdown in progress.")
        if self.active or self.approval:
            raise RuntimeError("A job or approval is active. Wait or use Stop first.")
        if self.laser_fault and not checking:
            raise RuntimeError("Verify physical shutdown on site and use Check USB after fault clearance.")

    def reserve_shutdown(self):
        """Permit an idle software exit without acknowledging a hardware fault."""
        with self.lock:
            state = self.state["state"]
            # The persisted fault will lock the next launch, even with USB disconnected.
            locked_exit = self.laser_fault and state == "LASER_FAULT" and self.manual_marker.is_file()
            self._idle(checking=locked_exit)
            if self.live is not None or self.motion_axis is not None:
                raise RuntimeError("The station has not released the current operation.")
            if not locked_exit and (self.manual_marker.exists() or state not in (
                    "IDLE", "LASER_DISABLED", "DARK_SAVED", "REFERENCE_SAVED",
                    "SAVED_LOCAL", "SUCCEEDED", "UPLOAD_PENDING", "ACTIVE", "FAILED", "FOCUS_UNCONFIRMED")):
                raise RuntimeError("Check the station state and physical shutdown locally.")
            if self.usb and (not self.usb.get("usb_ok") or
                             self.usb.get("sensor", {}).get("laser_enabled") is not False or
                             any(row.get("moving", True) for row in self.usb["axes"].values())):
                raise RuntimeError("Check the last laser and motion readings locally.")
            self.closing = True

    def _queue(self, state, message, job, *, completion=None, **fields):
        self._idle(checking=state=="CHECKING")
        self.reference_plane = None
        if state != "CHECKING":
            self.focus_plane = None
        self.cancel.clear()
        self.hold.clear()
        self.active = True
        self.report(state=state, message=message, **fields)
        def worker():
            try:
                job()
            except Exception as exc:
                with self.lock:
                    phase = self.state["state"]
                    if phase == "UPLOADING":
                        self.report(state="UPLOAD_PENDING",message=f"Local files saved. {exc}")
                    else:
                        cancelled = self.cancel.is_set() and (isinstance(exc, InterruptedError) or
                            (isinstance(exc, MotionError) and str(exc) in ("Motion cancelled.", "Motor operation canceled.")))
                        self.report(state="STOPPED" if cancelled else "ERROR",
                                    message=str(exc) or type(exc).__name__)
            finally:
                with self.lock:
                    self.active = False
                    # Capture this job's result before the next operation can replace it.
                    if completion is not None and not completion.done():
                        completion.set_result(self.state.copy())
        self.thread = threading.Thread(target=worker, name="raman-station")
        self.thread.start()
        return self.snapshot()

    def recovery_notice(self):
        """Report saved observations only. Never infer present safety from a log."""
        action = "Verify shutdown on site, then select Verify OFF."
        try:
            pending = json.loads(self.manual_marker.read_text(encoding="utf-8"))
            if pending.get("operation") == "Auto Focus":
                notice = ("Auto Focus shutdown unresolved. Keep the beam enclosed. "
                          "If uncertain use hardware shutdown immediately. " + action)
                sid = pending.get("session_id")
                if isinstance(sid, str) and re.fullmatch(r"raman_\d{8}_\d{6}_[a-f0-9]{8}", sid):
                    try:
                        old = json.loads((self.data / sid / "incomplete.json").read_bytes())
                        record = old.get("illumination", {})
                        steps = old.get("laser_steps") or []
                        if record.get("session_id") != sid:
                            return notice
                        summary = off_summary(steps)
                        # The measurement and the laser are independent outcomes.
                        # A previous dialog's wording is never a recovery condition.
                        if (old.get("shutdown_error") and not old.get("scan_error")
                                and retry_readback_only(steps, record)):
                            notice = OFF_REVIEW
                        return " ".join(filter(None, (notice, summary, saved_repeat_notice(old))))
                    except (OSError, TypeError, ValueError, AttributeError):
                        pass
                return notice
            if pending.get("operation")=="Calibration":
                return "Calibration shutdown needs verification. " + action
            if pending.get("operation") in ("line_scan", "grid_scan"):
                notice = "Scan shutdown needs verification. " + action
                sid = pending.get("session_id")
                if valid_session(sid):
                    try:
                        old = json.loads((self.data / sid / "incomplete.json").read_bytes())
                        timing = off_summary(old.get("laser_steps") or [])
                        if timing:
                            point = f" Point {pending['point']}." if "point" in pending else ""
                            record = old.get("illumination", {})
                            if record.get("session_id") == sid and record.get("stop_at_final_frame") is False:
                                point = " Interrupted scan. Immediate OFF check."
                            return f"{notice}{point} {timing}"
                    except (OSError, ValueError, TypeError, AttributeError):
                        pass
                return notice
            sid = pending["session_id"]
            if re.fullmatch(r"raman_\d{8}_\d{6}_[a-f0-9]{8}", sid):
                path = self.manual_marker.parent / sid / "incomplete.json"
                report = json.loads(path.read_text(encoding="utf-8"))
                if "SDK timed out" in str(report.get("reason", "")):
                    return ("SDK timeout. OFF unconfirmed. Keep the beam enclosed. "
                            "Use the hardware shutdown procedure. Resolve the stalled SDK before Verify OFF.")
                events = report["laser_steps"]
                trigger = report.get("stop_trigger")
                if isinstance(trigger,dict) and trigger.get("detail"):
                    action = f"Stop trigger · {str(trigger['detail'])[:200].rstrip('.')}. {action}"
                first = next(i for i,step in enumerate(events) if step.endswith(" OFF command accepted"))
                retry = next(i for i,s in enumerate(events) if i>first and s.endswith(" OFF command accepted"))
                def replies(steps):
                    return [s.split("=")[-1] for s in steps if " getLDPowerEnable=" in s]
                if replies(events[first+1:retry])[:1]==["1"] and replies(events[retry+1:])[-2:]==["0","0"]:
                    return "First OFF readback was ON. Repeated OFF request followed by two OFF readings. " + action
        except (OSError, ValueError, TypeError, KeyError, StopIteration, AttributeError):
            pass
        return "Manual shutdown needs verification. " + action

    def _complete_recovery(self, info, original):
        """Preserve the previous failure and its marker alongside the recovery record."""
        identity(info["sensor"])
        checks = info.get("off_checks", [])
        if (len(checks)!=2 or any(not c["steps"] or
                not c["steps"][-1].endswith(" getLDPowerEnable=0") for c in checks)):
            raise RuntimeError("Two fresh OFF readings required. Station remains locked.")
        reference.stationary(info["axes"])
        if software_limits(info["axes"]):
            raise RuntimeError("Check controller limit flags on site before recovery.")
        current = self.manual_marker.read_bytes() if self.manual_marker.exists() else None
        if current != original:
            raise RuntimeError("Manual session changed. Station remains locked.")
        folder = self.manual_marker.parent / "recovery" / session_id()
        folder.mkdir(parents=True, exist_ok=False)
        save(folder / "verification.json", dict(utc=timestamp(), local_clearance=True,
             instrument=info["sensor"], off_checks=checks, optical_output_verified=False,
             counts={a:r["counts"] for a,r in info["axes"].items()}))
        if original is not None:
            self.manual_marker.rename(folder / "previous_session.json")

    def check(self, *, cleared=False, automatic=False):
        def run():
            try:
                info = inspect(verify_shutdown=True) if recovery else inspect()
                if recovery:
                    if not info["usb_ok"]:
                        raise RuntimeError(" · ".join(info["errors"]) or "USB check incomplete.")
                    self._complete_recovery(info, original)
            except Exception as exc:
                if not recovery:
                    raise
                self.report(state="LASER_FAULT", message=f"Recovery blocked. Verify physical shutdown. {exc}")
                return
            review = ""
            if recovery and original:
                # Recovery has already succeeded. Local CSV export cannot change it.
                try:
                    review = export_recovered_focus(self.data, original)
                except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                    review = f"Review CSVs unavailable. Original data retained. {exc}"
            with self.lock:
                self.usb = info
                self.last_probe = time.monotonic()
                msg = " · ".join(info["errors"])
                if info["usb_ok"]:
                    self.laser_fault = False
                    issues = [axis for axis,row in info["axes"].items() if not row["homed"]]
                    msg = "USB 4/4 connected. SDK readback OFF." + (" Not homed: " + " ".join(issues) if issues else "")
                    if recovery:
                        msg = "USB 4/4 connected. Two fresh SDK OFF checks passed. Manual controls restored."
                        if review:
                            msg += " " + review
                    limits = active_limits(info["axes"])
                    if limits:
                        msg = "Hardware limit active: " + " ".join(limits) + ". Motion and light capture blocked. Laser OFF at USB check."
                        self.report(state="LIMIT_ACTIVE",message=msg)
                        return
                    soft = software_limits(info["axes"])
                    if soft:
                        msg = "Check controller limit flags: " + " ".join(soft) + ". Scans blocked. Laser OFF at USB check."
                        self.report(state="LIMIT_ACTIVE",message=msg)
                        return
                self.report(state="IDLE" if info["usb_ok"] else "USB_ERROR", message=msg)
        with self.lock:
            self._idle(checking=True)
            recovery = self.laser_fault
            if recovery and cleared is not True:
                raise RuntimeError("Local fault clearance required before USB access.")
            if automatic and (recovery or self.manual_marker.exists()):
                raise RuntimeError("Review shutdown on site and use Verify OFF.")
            original = self.manual_marker.read_bytes() if recovery and self.manual_marker.exists() else None
            self.usb = {}
            self.last_probe = 0
            message = "Checking Windows drivers and vendor APIs..."
            if recovery:
                message = "Verifying SDK OFF and stationary axes..."
            elif automatic:
                message = "Automatic USB check before review..."
            return self._queue("CHECKING",message,run)

    def _publish_positions(self, rows, checked, sensor=None):
        """Publish a new snapshot so the UI can distinguish it from the previous check."""
        with self.lock:
            self.usb = dict(self.usb, axes=rows, sensor=sensor if sensor is not None else self.usb["sensor"])
            self.last_probe = checked

    def manual(self, command):
        """Local UI only. Hold both instruments for one confirmed action."""
        axis = command.axis
        home = command.action == "home"
        def progress(rows):
            with self.lock:
                self.motion_rows = rows

        def on_axis(current):
            with self.lock:
                if self.cancel.is_set():
                    raise InterruptedError("Stop requested before Home.")
                self.motion_axis = current
                self.report(message=f"Home XYZ · home {current} ({'XYZ'.index(current)+1}/3)")

        def run():
            stage = None
            started = timestamp()
            outcome = "interrupted"
            final = None
            try:
                with Kinesis(MOTOR, cancel=self.cancel, timeout=90 if home else 30) as stage, \
                        Spectrometer(DLL, self.cancel.is_set) as sensor:
                    identity(sensor.info)
                    if self.cancel.is_set():
                        raise InterruptedError("Manual command cancelled.")
                    if home:
                        if axis == "XYZ":
                            rows = stage.home_xyz(command, sensor.verify_off, progress=progress, on_axis=on_axis)
                        else:
                            rows = stage.home(axis, progress=progress)
                        sensor.verify_off()
                    else:
                        rows = stage.manual_move(axis, command.target_mm, command.limits,
                                                 command.expected_counts, progress=progress)
                    # The worker returns a fresh, settled read of all three controllers.
                    checked = time.monotonic()
                with self.lock:
                    if self.cancel.is_set():
                        raise InterruptedError("Stop requested. Verify the stage and run Check USB.")
                    self._publish_positions(rows, checked, sensor.info.copy())
                    final = rows
                    if axis == "XYZ":
                        outcome = "complete"
                        self.report(state="IDLE",message="Home XYZ complete. All three Homed events and zero positions verified.")
                        return
                    row = rows[axis]
                    result = "homed" if home else "position confirmed"
                    self.report(state="IDLE", message=f"{axis} {result} · {row['counts']:,} counts · {row['mm']:.5f} mm.")
            except Exception as error:
                outcome = str(error)
                raise
            finally:
                # Write only after the motor and spectrometer contexts have exited.
                if axis == "XYZ":
                    try:
                        def readings(rows):
                            if rows is None:
                                return None
                            return {a:{k:r[k] for k in ("serial","counts","mm","homed","moving","status_bits","age_ms")}
                                    for a,r in rows.items()}
                        folder = self.data / "diagnostics" / session_id()
                        folder.mkdir(parents=True, exist_ok=False)
                        axes = {a:dict(t.summary, samples=list(t.samples)) for a,t in getattr(stage,"xyz_traces",{}).items()}
                        save(folder/"home_xyz.json", dict(started_utc=started, ended_utc=timestamp(),
                             outcome=outcome, axes=axes, simulated=False,
                             usb_checked_local=reviewed_usb.get("time"), sdk_off=reviewed_usb["sensor"]["laser_enabled"] is False,
                             reviewed=readings(reviewed_usb["axes"]), before=readings(getattr(stage,"xyz_initial",None)),
                             final=readings(final)))
                    except Exception as log_error:
                        with self.lock:
                            self.events.append((time.strftime("%H:%M:%S"),"HOMING",
                                                f"Could not save Home XYZ diagnostics. {log_error}"))
                with self.lock:
                    self.motion_axis = None
                    self.motion_rows = {}

        with self.lock:
            self._idle()
            if not self.usb.get("usb_ok") or not self.last_probe or time.monotonic()-self.last_probe > 300:
                raise RuntimeError("Run Check USB first. Readings expire after five minutes.")
            if self.manual_marker.exists():
                raise RuntimeError("Unresolved laser shutdown. Verify OFF first.")
            reviewed_usb = self.usb
            command.validate(reviewed_usb["axes"])
            self.motion_axis = axis
            self.motion_rows = self.usb["axes"]
            self.last_probe = 0
            action = f"home {axis}" if home else f"move {axis} to {command.target_mm:.5f} mm"
            return self._queue("HOMING" if home else "MOVING", f"Checking devices and laser OFF before {action}.",
                               run, session_id="", point=0, total=0, simulated=False, task_id="", destination="")

    def login(self):
        def run():
            self.report(state="IDLE", message=transfer.login()["message"])
        with self.lock:
            return self._queue("LOGIN","Checking PCL Globus login and both collection paths...",run)

    def dark(self, integration_ms=100):
        """Standalone dark reference. No laser-enable request and no motor access."""
        integration_ms = validate_integration(integration_ms)
        def run():
            with Spectrometer(DLL, self.cancel.is_set) as sensor:
                identity(sensor.info)
                sensor.configure_integration(integration_ms)
                pixels = sensor.capture(dark=True)
                if max(pixels) >= sensor.info["saturation"]:
                    raise RuntimeError("Dark frame saturated. Verify the optical cover.")
                frame = dict(phase="dark", utc=timestamp(), counts=pixels,
                             shift_cm_1=calibration.apply_axis(AXIS, self.profile),
                             calibration=self.profile, instrument=sensor.info.copy(), integration_ms=integration_ms)
            if self.cancel.is_set():
                raise InterruptedError("Dark capture cancelled.")
            path = self.data/"dark_frames"/(session_id()+".json")
            path.parent.mkdir(parents=True, exist_ok=True)
            save(path, frame)
            self.report(frame=frame, state="DARK_SAVED", message=f"Dark frame saved to {path}")
        with self.lock:
            return self._queue("DARK", f"Reading a {integration_ms} ms dark frame with the laser disabled.", run,
                               session_id="", point=0, total=0, simulated=False, task_id="", destination="")

    def reference_ready(self, power=Power.LOW):
        with self.lock:
            self._idle()
            Power.require(power)
            if not self.usb.get("usb_ok") or not self.last_probe or time.monotonic()-self.last_probe>300:
                raise RuntimeError("Run Check USB before a stationary check.")
            identity(self.usb["sensor"])
            return self.last_probe, reference.stationary(self.usb["axes"]), power

    def capture_reference(self, reviewed):
        """Local one-shot reference. Never enables a calibration automatically."""
        with self.lock:
            self._idle()
            if self.reference_ready(Power.LOW) != reviewed or software_limits(self.usb["axes"]):
                raise RuntimeError("Check the stationary axes and review again.")
            sid = session_id()
            folder = self.data / "calibration" / sid
            profile = self.profile
            deadline = time.monotonic()+30
            def run():
                try:
                    frame, rows, checked = reference.calibration_pair(
                        folder, reviewed[1], deadline, self.cancel,
                        lambda: time.monotonic()-self.last_ui_tick < .8, self.manual_marker)
                except Exception as exc:
                    if not self.manual_marker.exists():
                        raise
                    with self.lock:
                        self.laser_fault = True
                        self.report(state="LASER_FAULT", message=f"Verify shutdown on site before Verify OFF. {exc}")
                    return
                frame.update(phase="reference", session_id=sid, calibration=profile,
                             shift_cm_1=calibration.apply_axis(AXIS, profile))
                save(folder/"reference.json", frame)
                with self.lock:
                    if self.cancel.is_set():
                        raise InterruptedError("Calibration cancelled. No change applied.")
                    self._publish_positions(rows, checked)
                    self.display_kind = "Silicon reference"
                    self.reference_frame = frame
                    self.report(frame=frame, state="REFERENCE_SAVED",
                                message="Reference saved. SDK OFF. Verify shutdown on site. Review the peak before applying.")
            self.last_probe = 0
            self.reference_frame = None
            self.frame, self.history, self.display_kind = None, [], ""
            return self._queue("CALIBRATING", "Fixed position · one dark frame and one Low reference.",
                               run, session_id=sid, point=0, total=0, simulated=False, task_id="", destination="")

    def check_manual_position(self):
        """Read actual positions for one local review. No motion or exposure."""
        with self.lock:
            self._idle()
            if self.manual_marker.exists() or not self.usb.get("usb_ok"):
                raise RuntimeError("Check USB and verify laser shutdown first.")
            def run():
                rows, sensor, checked = reference.read_manual_position(self.cancel)
                with self.lock:
                    if self.cancel.is_set():
                        raise InterruptedError("Position check cancelled.")
                    self._publish_positions(rows, checked, sensor)
                    self.report(state="IDLE",message="SDK OFF twice. XYZ positions refreshed.")
            self.last_probe = 0
            self._queue("CHECKING_AXES", "Reading positions before manual review...",run)
            return self.thread

    def laser_on(self, reviewed, *, wheel, integration_ms, foreground):
        """Hold the USB session for a local operator. Never callable through iHub."""
        with self.lock:
            power = Power.require(reviewed[2])
            if self.manual_marker.exists():
                raise RuntimeError("Verify previous shutdown first.")
            integration_ms = validate_integration(integration_ms)
            if (type(wheel) is not WheelReview or
                    WheelReview.review(self.usb["axes"], wheel.bounds()) != wheel):
                raise RuntimeError("Manual XYZ review missing or changed. Laser remains disabled.")
            if self.reference_ready(power) != reviewed:
                raise RuntimeError("Device feedback changed. Check USB and review again.")
            sid = session_id()
            folder = self.data / "laser_checks" / sid
            deadline = time.monotonic()+30

            def display(frame, title):
                with self.lock:
                    if self.state["state"] == "LASER_ENABLED" and not self.cancel.is_set():
                        self.display_kind = title
                        self.report(frame=frame)

            def notify(text):
                with self.lock:
                    self.events.append((time.strftime("%H:%M:%S"), "LASER_FRAME", text))
                    if self.state["state"] == "LASER_ENABLED" and not self.cancel.is_set():
                        saved = text.startswith("Single Scan saved")
                        self.state["message"] = ("Single Scan saved." if saved else "Single Scan not saved.") + (
                            " Laser remains ON. Use Laser OFF to end emission.")

            frames = LiveFrames(folder, power, copy.deepcopy(self.profile), reviewed[1], display, notify,
                                wheel=wheel, integration_ms=integration_ms)
            self.live = frames
            def ui_alive():
                # Keep checking the foreground while the SDK opens after a local ON click.
                if self.state["state"]=="LASER_STARTING" and not foreground():
                    self.laser_off("Window lost focus before ON")
                    return False
                return time.monotonic()-self.last_ui_tick < .8
            def enabled():
                with self.lock:
                    if not self.cancel.is_set():
                        self.report(state="LASER_ENABLED",message=f"SDK ON · {power.label} · {integration_ms} ms. "
                                    "Monitor or Single Scan available. Optical output unverified.")
            def run():
                try:
                    try:
                        final_rows, checked_at = reference.manual_laser(
                            folder,reviewed[1],deadline,self.cancel,power,ui_alive,enabled,frames)
                    except Exception as exc:
                        if self.manual_marker.exists():
                            raise
                        # Failure before the pending marker was created cannot
                        # be reported as a completed exposure or shutdown.
                        self.report(state="STOPPED" if self.cancel.is_set() else "ERROR",
                                    message=f"Manual start interrupted. Verify the instrument. {exc}")
                        return
                    self.manual_marker.unlink(missing_ok=True)
                except Exception as exc:
                    with self.lock:
                        self.laser_fault = True
                        self.report(state="LASER_FAULT",message=f"{self.recovery_notice()} {exc}")
                    return
                finally:
                    # Never wait on the save thread until after driver shutdown.
                    frames.close()
                    with self.lock:
                        self.live = None
                # Only a clean shutdown with stationary feedback renews the position cache.
                with self.lock:
                    checked = 0 if any(r["moving"] for r in final_rows.values()) else checked_at
                    self._publish_positions(final_rows, checked)
                    self.report(state="LASER_DISABLED",message=f"SDK OFF twice after {power.label}. "
                                "Verify physical shutdown at the instrument.")
            self.last_probe = 0
            self.frame, self.history, self.display_kind = None, [], ""
            return self._queue("LASER_STARTING", f"Checking XYZ before manual ON at {power.label} · {integration_ms} ms. Laser OFF cancels.",
                               run,session_id=sid,point=0,total=0,simulated=False,task_id="",destination="")

    def detector_request(self, *, single):
        """Only the local manual worker can act on this request."""
        with self.lock:
            if (not self.active or self.closing or self.laser_fault or self.cancel.is_set()
                    or self.state["state"] != "LASER_ENABLED" or self.live is None):
                return
            if single:
                if self.live.single():
                    self.report(message="Reading one stationary spectrum. Laser remains ON.")
            else:
                running = self.live.toggle()
                self.report(message=("Monitor running. " if running else "Preview stopped. ") +
                            "Laser remains ON.")

    def laser_off(self, reason="Laser OFF button"):
        """Idempotent OFF request, including while the SDK is opening."""
        with self.lock:
            if self.focus_light is not None or self.linked_scan is not None:
                if self.focus_light is not None and not self.cancel.is_set():
                    self.focus_light.note_stop("local_request", reason)
                return self.stop()
            if self.active and self.state["state"] in MANUAL_LASER:
                self.cancel.set()
                if self.state["state"] != "LASER_STOPPING":
                    if self.live is not None:
                        self.live.note_stop("local_request", reason)
                    self.report(state="LASER_STOPPING",message="OFF requested. Stopping acquisition. "
                                "Use hardware shutdown immediately if uncertain.")
            return self.snapshot()

    def pause(self):
        with self.lock:
            if self.focus_light is not None:
                return self.stop()
            if self.active and self.state["state"] in ("SCANNING","SIMULATING"):
                self.hold.set()
                self.report(state="PAUSING",message="Pause requested. Finishing the current operation.")

    def resume(self):
        with self.lock:
            if self.active and self.state["state"] in ("PAUSED","PAUSING"):
                self.hold.clear()
                self.report(state="SIMULATING" if self.state["simulated"] else "SCANNING",
                            message="Resumed. Rechecking position before the next action.")

    def _checkpoint(self):
        if self.hold.is_set():
            with self.lock:
                if self.hold.is_set() and not self.cancel.is_set():
                    self.report(state="PAUSED",message="Paused between operations. Confirm clearance before resuming.")
            while self.hold.is_set() and not self.cancel.wait(.05):
                pass

    def review_home(self, plan):
        with self.lock:
            self._idle()
            if not self.usb.get("usb_ok") or not self.last_probe or time.monotonic()-self.last_probe > 300:
                raise RuntimeError("Run Check USB first. The check is valid for five minutes.")
            if active_limits(self.usb["axes"]):
                raise RuntimeError("Hardware limit active. Check the station before scanning.")
            if software_limits(self.usb["axes"]):
                raise RuntimeError("Check controller limit flags and stage settings before scanning.")
            plan.validate()
            if isinstance(plan, ScanPlan):
                check_scan_name(self.data, plan.scan_name)
                if plan.manual:
                    return plan.review(self.usb["axes"])
                if self.focus_plane != plan.reference:
                    raise RuntimeError("The linked Auto Focus is no longer current.")
                if plan.reference.calibration_id and (not self.profile
                        or plan.reference.calibration_id != self.calibration_id):
                    raise RuntimeError("The linked calibration is no longer current.")
                return plan.review(self.usb["axes"])
            zero = isinstance(plan, ZeroPlan)
            reviewed = home_snapshot(self.usb["axes"], from_zero=zero)
            if zero:
                # home_snapshot checks the current Z. The scan stop applies after Z Home.
                if any(reviewed["counts"][a] != plan.locked_xy[a] for a in "XY"):
                    raise RuntimeError("X or Y changed. Refresh USB and review the fixed positions.")
            elif plan.limits["Z"][0] != 0:
                raise RuntimeError("Z Home requires a safe path through zero. Verify the Z minimum in Scan Setup.")
            for axis,row in self.usb["axes"].items():
                if zero and axis == "Z":
                    continue
                if abs(row["mm"]-plan.origin[axis]) > .0011:
                    raise RuntimeError("Start position differs from the last USB check.")
            return reviewed

    def approve(self, plan, reviewed, *, focus_settings=None):
        with self.lock:
            if isinstance(plan, ZeroPlan) and focus_settings != (plan.preset, plan.integration_ms):
                raise RuntimeError("Review the continuous preset and integration for Auto Focus at the station.")
            if isinstance(plan, ScanPlan) and focus_settings != plan.continuous_settings:
                raise RuntimeError("Review scan power, integration and continuous XY exposure at the station.")
            if self.review_home(plan) != reviewed:
                raise RuntimeError("Home settings or position changed. Review the plan again.")
            code = "R-" + secrets.token_hex(5).upper()
            self.approval = (code,time.monotonic()+300,copy.deepcopy(plan),copy.deepcopy(reviewed))
            self.report(state="ARMED",message="Plan approved locally. Preparing acquisition.",
                        point=0,total=plan.nx*plan.ny,session_id="",task_id="",simulated=False,
                        destination="")
            return code

    def start(self, code, *, completion=None):
        with self.lock:
            self._expire()
            if not self.approval or not secrets.compare_digest(self.approval[0], code.strip()):
                raise RuntimeError("Invalid, used or expired code. Review the plan at the station.")
            plan, reviewed = self.approval[2:]
            self.approval = None
            self.last_probe = 0
            return self._scan(plan,reviewed,completion=completion)

    def review_silicon_focus(self, sid):
        """Move the completed focus into calibration review until Apply."""
        with self.lock:
            self._idle()
            plane = self.focus_plane
            if (not plane or plane.session_id != sid or plane.calibration_id
                    or self.state["state"] != "SAVED_LOCAL" or self.state["session_id"] != sid):
                raise RuntimeError("Calibration requires this run's completed Auto Focus.")
            self._save_silicon_repeat(plane)
            self.focus_plane = None
            self.reference_plane = plane

    def _save_silicon_repeat(self, plane):
        """Use only this verified search's final repeat and its original dark."""
        frame = self.frame
        if (self.manual_marker.exists() or self.laser_fault or not frame
                or frame.get("session_id") != plane.session_id or frame.get("phase") != "point"
                or frame.get("simulated") is not False or not frame.get("confirmation", {}).get("confirmed")
                or frame["position_mm"]["Z"] != plane.confirmed_z_mm
                or frame.get("dark_counts") is None or not current_reference(frame)):
            raise RuntimeError("A current, confirmed silicon repeat and matching dark are required.")
        sensor = self.usb["sensor"]
        if (sensor["model"], sensor["serial"]) != ID:
            raise RuntimeError("The silicon reference instrument changed.")
        # Leave the measured counts and the acquisition on disk unchanged.
        self.reference_frame = dict(frame, phase="reference", reference_kind="silicon_focus",
                                    instrument=dict(model=sensor["model"], serial=sensor["serial"]))
        self.display_kind = "Silicon reference"
        self.report(frame=self.reference_frame, state="REFERENCE_SAVED",
                    message=f"Silicon repeat at Z {plane.confirmed_z_mm:.5f} mm. SDK OFF. "
                            "Review the silicon peak and Apply to continue.")

    def scan_ui_issue(self, now):
        if self.closing:
            return "Controller closing."
        if not self.last_ui_tick:
            return "Controller window hidden or not ready."
        gap = now - self.last_ui_tick
        if gap >= SCAN_UI_TIMEOUT_S:
            return (f"Controller unresponsive for {gap*1000:.0f} ms while {self.ui_phase} "
                    f"(limit {SCAN_UI_TIMEOUT_S*1000:.0f} ms).")
        return ""

    def _scan(self, plan, reviewed, *, completion=None):
        self._idle()
        linked = isinstance(plan, ScanPlan)
        if linked and plan.scan_name:
            try:
                check_scan_name(self.data, plan.scan_name)
            except ValueError as exc:
                self.report(state="IDLE", message=str(exc))
                raise
        sid = plan.scan_name if linked and plan.scan_name else session_id()
        folder = self.data/sid
        self.frame, self.history = None,[]
        self.display_kind = "Acquisition"
        if linked:
            self.display_kind = f"{plan.label} · {plan.settings_label}"
        profile = copy.deepcopy(self.profile)
        light = None
        def ui_alive():
            issue = self.scan_ui_issue(time.monotonic())
            if issue and light is not None:
                light.note_stop("ui", issue)
            return not issue
        def scan_checkpoint():
            if not ui_alive():
                raise InterruptedError(light.record["stop_trigger"])
        if linked:
            if self.manual_marker.exists() or not ui_alive():
                raise RuntimeError("Check shutdown and keep the scan window visible.")
        elif isinstance(plan, ZeroPlan):
            if self.manual_marker.exists() or not ui_alive():
                raise RuntimeError("Check shutdown and keep the Auto Focus window visible.")
            self.display_kind = "Auto Focus · " + plan.settings_label
        if linked or isinstance(plan, ZeroPlan):
            light = FocusLight(folder, plan, self.cancel, ui_alive, self.report)
        if linked:
            self.linked_scan = plan
        self.focus_light = light
        def run():
            try:
                result = acquire(folder, plan, False, self.cancel, self.report,
                        checkpoint=self._checkpoint if light is None else None,
                        **({"scan_guard": scan_checkpoint} if linked else {}),
                        reviewed_home=reviewed, profile=profile, on_return=self._publish_positions,
                        light=light)
            except Exception as exc:
                if light is None:
                    raise
                if not self.manual_marker.exists() and (
                        light.worker is None or light.record.get("off_verified") is True):
                    if (isinstance(exc, focus.FocusUnconfirmed) and not self.cancel.is_set()
                            and light.record.get("off_verified") is True):
                        self.report(state="FOCUS_UNCONFIRMED",
                                    message=f"{exc} Data saved locally. No return or upload.")
                        return
                    raise
                with self.lock:
                    self.laser_fault = True
                    message = self.recovery_notice()
                    if not isinstance(exc, FocusOffReview):
                        message += f" {exc}"
                    self.report(state="LASER_FAULT", message=message)
                return
            finally:
                with self.lock:
                    self.focus_light = None
                    self.linked_scan = None
            with self.lock:
                if self.cancel.is_set():
                    self.report(state="STOPPED",message="Data saved. No upload submitted.")
                    return
                if isinstance(plan, ZeroPlan) and completion is not None:
                    self.focus_plane = FocusPlane.completed(sid, plan, result)
                self.report(state="SAVED_LOCAL",destination="",message=f"Saved locally · {folder}",
                            manual_z_mm=plan.sample_z if linked and plan.manual else None,
                            confirmed_z_mm=(None if linked and plan.manual else
                                            plan.sample_z if linked
                                            else (result or {}).get("confirmed_z_mm")))
        prefix = f"Auto Focus · {plan.settings_label} · " if isinstance(plan, ZeroPlan) else ""
        message = (f"{plan.label} · {plan.settings_label} · Checking laser OFF and stage before scanning."
                   if isinstance(plan, ScanPlan) else prefix + "Checking laser OFF and stage feedback before Z Home.")
        return self._queue("SCANNING", message,
            run, session_id=sid, point=0,total=plan.nx*plan.ny,simulated=False,
            scan_type=plan.operation if linked else None,
            task_id="",destination="",completion=completion,confirmed_z_mm=None,manual_z_mm=None)

    def _upload(self, folder, *, campaign=False):
        result = transfer.upload(folder,progress=lambda text:self.report(message=text),
                                 **({"timeout":1200} if campaign else {}))
        self.report(state=result["status"], task_id=result["task_id"], destination=result["destination"],
            message=f"Globus {result['status']} · {result['destination']} · {result['task_id']}")

    def retry(self, folder, *, completion=None):
        with self.lock:
            self._idle()
            if (self.manual_marker.exists() or self.live is not None or self.motion_axis is not None
                    or self.focus_light is not None):
                raise RuntimeError("Finish the current operation before uploading.")
            if (folder.parent not in (self.data, self.data / "laser_checks")
                    or not transfer.SESSION_ID.fullmatch(folder.name)):
                raise RuntimeError("Select a real session in the local data directory.")
            return self._queue("UPLOADING",f"Checking {folder.name} for transfer to VT ARC.",
                     lambda:self._upload(folder,campaign=completion is not None),completion=completion,
                     session_id=folder.name,simulated=False,task_id="",destination=transfer.DESTINATION,
                     point=0,total=0)

    def stop(self):
        with self.lock:
            if self.state["state"] in MANUAL_LASER:
                return self.laser_off("Stop or window close")
            if self.approval:
                self.approval = None
                self.report(state="IDLE",message="Scan approval revoked.")
            elif self.active and self.state["state"] in ("SCANNING","SIMULATING","STOPPING","PAUSED","PAUSING","DARK","HOMING","MOVING","CHECKING_AXES","CALIBRATING"):
                self.cancel.set()
                self.hold.clear()
                if self.state["state"] != "STOPPING":
                    reason = self.focus_light.record.get("stop_trigger") if self.focus_light else None
                    self.report(state="STOPPING",message="Stopping. " + (f"{reason} " if reason else "") +
                                "Verify the laser and motion at the instrument.")
            return self.snapshot()
