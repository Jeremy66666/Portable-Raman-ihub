"""One controller per station. Only the local UI can approve a physical plan."""
import copy
from collections import deque
import json
import re
import secrets
import threading
import time

from . import reference, transfer
from .diagnostics import inspect
from .workflow import DATA, DLL, MOTOR, AXIS, acquire, session_id, identity, save, timestamp
from .motion import Kinesis, MotionError, active_limits, software_limits, home_snapshot, at_z_home
from .spectrometer import Power, Spectrometer
from .zero_focus import ZeroPlan

MANUAL_LASER = ("LASER_STARTING", "LASER_ENABLED", "LASER_STOPPING")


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
        self.manual_marker = self.data / "laser_checks" / "manual_pending.json"
        self.laser_fault = self.manual_marker.exists()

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
        """Accept a local shutdown request only between completed jobs."""
        with self.lock:
            self._idle()
            if self.manual_marker.exists() or self.state["state"] not in (
                    "IDLE", "LASER_DISABLED", "DARK_SAVED", "REFERENCE_SAVED",
                    "SUCCEEDED", "UPLOAD_PENDING", "FAILED"):
                raise RuntimeError("Check the station state and physical shutdown locally.")
            if self.usb and (not self.usb.get("usb_ok") or
                             self.usb.get("sensor", {}).get("laser_enabled") is not False or
                             any(row.get("moving", True) for row in self.usb["axes"].values())):
                raise RuntimeError("Check the last laser and motion readings locally.")
            self.closing = True

    def _queue(self, state, message, job, **fields):
        self._idle(checking=state=="CHECKING")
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
        self.thread = threading.Thread(target=worker, name="raman-station")
        self.thread.start()
        return self.snapshot()

    def recovery_notice(self):
        """Report saved observations only. Never infer present safety from a log."""
        action = "Verify shutdown on site, then select Verify OFF."
        try:
            pending = json.loads(self.manual_marker.read_text(encoding="utf-8"))
            sid = pending["session_id"]
            if re.fullmatch(r"raman_\d{8}_\d{6}_[a-f0-9]{8}", sid):
                path = self.manual_marker.parent / sid / "incomplete.json"
                events = json.loads(path.read_text(encoding="utf-8"))["laser_steps"]
                first = next(i for i,step in enumerate(events) if step.endswith(" OFF command accepted"))
                replies = [s.split("=")[-1] for s in events[first+1:] if " getLDPowerEnable=" in s]
                if replies[:1]==["1"] and replies[-2:]==["0","0"]:
                    return "Last session: first OFF readback was ON, then two OFF readings. " + action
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

    def check(self, *, cleared=False):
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
            original = self.manual_marker.read_bytes() if recovery and self.manual_marker.exists() else None
            self.usb = {}
            self.last_probe = 0
            return self._queue("CHECKING","Verifying SDK OFF and stationary axes..." if recovery else
                               "Checking Windows drivers and vendor APIs...",run)

    def manual(self, command):
        """Local UI only. Hold both instruments for one confirmed action."""
        axis = command.axis
        home = command.action == "home"
        def progress(rows):
            with self.lock:
                self.motion_rows = rows

        def run():
            try:
                with Kinesis(MOTOR, cancel=self.cancel, timeout=90 if home else 30) as stage, \
                        Spectrometer(DLL, self.cancel.is_set) as sensor:
                    identity(sensor.info)
                    if self.cancel.is_set():
                        raise InterruptedError("Manual command cancelled.")
                    if home:
                        rows = stage.home(axis, progress=progress)
                    else:
                        rows = stage.manual_move(axis, command.target_mm, command.limits,
                                                 command.expected_counts, progress=progress)
                with self.lock:
                    if self.cancel.is_set():
                        raise InterruptedError("Stop requested. Verify the stage and run Check USB.")
                    row = rows[axis]
                    self.usb["axes"] = rows
                    self.last_probe = time.monotonic()
                    result = "homed" if home else "position confirmed"
                    self.report(state="IDLE", message=f"{axis} {result} · {row['counts']:,} counts · {row['mm']:.5f} mm.")
            finally:
                with self.lock:
                    self.motion_axis = None
                    self.motion_rows = {}

        with self.lock:
            self._idle()
            if not self.usb.get("usb_ok") or not self.last_probe or time.monotonic()-self.last_probe > 300:
                raise RuntimeError("Run Check USB first. Readings expire after five minutes.")
            command.validate(self.usb["axes"])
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
            return self._queue("LOGIN","Complete Globus sign-in in your browser.",run)

    def dark(self):
        """Standalone dark reference. No laser-enable request and no motor access."""
        def run():
            with Spectrometer(DLL, self.cancel.is_set) as sensor:
                identity(sensor.info)
                pixels = sensor.capture(dark=True)
                if max(pixels) >= sensor.info["saturation"]:
                    raise RuntimeError("Dark frame saturated. Verify the optical cover.")
                frame = dict(phase="dark", utc=timestamp(), counts=pixels,
                             shift_cm_1=AXIS, instrument=sensor.info)
            if self.cancel.is_set():
                raise InterruptedError("Dark capture cancelled.")
            path = self.data/"dark_frames"/(session_id()+".json")
            path.parent.mkdir(parents=True, exist_ok=True)
            save(path, frame)
            self.report(frame=frame, state="DARK_SAVED", message=f"Dark frame saved to {path}")
        with self.lock:
            return self._queue("DARK", "Reading a dark frame with the laser disabled.", run,
                               session_id="", point=0, total=0, simulated=False, task_id="", destination="")

    def reference_ready(self, power=Power.LOW):
        with self.lock:
            self._idle()
            Power.require(power)
            if not self.usb.get("usb_ok") or not self.last_probe or time.monotonic()-self.last_probe>300:
                raise RuntimeError("Run Check USB before a stationary check.")
            identity(self.usb["sensor"])
            return self.last_probe, reference.stationary(self.usb["axes"]), power

    def laser_on(self, reviewed):
        """Hold the USB session for a local operator. Never callable through iHub."""
        with self.lock:
            power = Power.require(reviewed[2])
            if self.reference_ready(power) != reviewed:
                raise RuntimeError("Device feedback changed. Check USB and review again.")
            sid = session_id()
            folder = self.data / "laser_checks" / sid
            deadline = time.monotonic()+30
            def ui_alive():
                return time.monotonic()-self.last_ui_tick < .8
            def enabled():
                with self.lock:
                    if not self.cancel.is_set():
                        self.report(state="LASER_ENABLED",message=f"SDK ON · {power.label} preset. "
                                    "Use Laser OFF to end manual control. Optical output unverified.")
            def run():
                try:
                    try:
                        final_rows, checked_at = reference.manual_laser(
                            folder,reviewed[1],deadline,self.cancel,power,ui_alive,enabled)
                    except InterruptedError as exc:
                        if not self.cancel.is_set():
                            raise
                        self.manual_marker.unlink(missing_ok=True)
                        self.report(state="STOPPED",message=f"{exc} Verify shutdown on site.")
                        return
                    self.manual_marker.unlink(missing_ok=True)
                except Exception as exc:
                    with self.lock:
                        self.laser_fault = True
                        self.report(state="LASER_FAULT",message=f"{self.recovery_notice()} {exc}")
                    return
                # Only a successful OFF, unchanged encoders and clean device close
                # provide fresh feedback. Never refresh on cancellation or failure.
                with self.lock:
                    self.usb["axes"] = final_rows
                    self.last_probe = checked_at
                    self.report(state="LASER_DISABLED",message=f"SDK OFF twice after {power.label}. "
                                "Verify physical shutdown at the instrument.")
            self.last_probe = 0
            self.frame, self.history, self.display_kind = None, [], ""
            return self._queue("LASER_STARTING", f"Checking axes before manual ON at {power.label}. Laser OFF cancels.",
                               run,session_id=sid,point=0,total=0,simulated=False,task_id="",destination="")

    def laser_off(self):
        """Idempotent OFF request, including while the SDK is opening."""
        with self.lock:
            if self.active and self.state["state"] in MANUAL_LASER:
                self.cancel.set()
                if self.state["state"] != "LASER_STOPPING":
                    self.report(state="LASER_STOPPING",message="OFF requested. Verify shutdown on site. "
                                "Use hardware shutdown immediately if uncertain.")
            return self.snapshot()

    def silicon_check(self, reviewed):
        """One locally confirmed reference. Never offered through the broker."""
        with self.lock:
            power = Power.require(reviewed[2])
            if self.reference_ready(power) != reviewed:
                raise RuntimeError("Device feedback changed. Check USB and review again.")
            sid = session_id()
            folder = self.data / "silicon_checks" / sid
            deadline = time.monotonic()+30
            def run():
                try:
                    frame, result = reference.measure(folder,reviewed[1],deadline,self.cancel,self.report,power)
                except InterruptedError:
                    raise
                except Exception as exc:
                    # Do not let a concurrent stop hide a shutdown or position failure.
                    self.report(state="ERROR",message=f"Verify laser OFF on site. {exc}")
                    return
                self.report(message=f"SDK readback OFF after {power.label} frame. No motion or upload.")
                self.report(message=f"Local reference saved in silicon_checks/{sid}.")
                self.report(state="REFERENCE_SAVED", point=1, frame=frame,
                            message=result["summary"]+"  No autofocus.")
            self.last_probe = 0
            self.frame, self.history = None, []
            self.display_kind = "Stationary Si check"
            return self._queue("REFERENCE","Checking stationary axes and acquiring a laser-off baseline.",
                               run,session_id=sid,point=0,total=1,simulated=False,task_id="",destination="")

    def pause(self):
        with self.lock:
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
            zero = isinstance(plan, ZeroPlan)
            reviewed = home_snapshot(self.usb["axes"], from_zero=zero)
            if zero:
                if not (0 <= reviewed["counts"]["Z"] <= plan.last_count
                        or at_z_home(self.usb["axes"]["Z"])):
                    raise RuntimeError("Z encoder count outside the reviewed path. Check the stage and reference.")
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

    def approve(self, plan, reviewed):
        with self.lock:
            if self.review_home(plan) != reviewed:
                raise RuntimeError("Home settings or position changed. Review the plan again.")
            code = "R-" + secrets.token_hex(5).upper()
            self.approval = (code,time.monotonic()+300,copy.deepcopy(plan),copy.deepcopy(reviewed))
            self.report(state="ARMED",message="Plan approved locally. Waiting for a one-time code valid for five minutes.",
                        point=0,total=plan.nx*plan.ny,session_id="",task_id="",simulated=False,
                        destination=transfer.DESTINATION)
            return code

    def start(self, code):
        with self.lock:
            self._expire()
            if not self.approval or not secrets.compare_digest(self.approval[0], code.strip()):
                raise RuntimeError("Invalid, used or expired code. Review the plan at the station.")
            plan, reviewed = self.approval[2:]
            self.approval = None
            self.last_probe = 0
            return self._scan(plan,reviewed)

    def _scan(self, plan, reviewed):
        self._idle()
        sid = session_id()
        folder = self.data/sid
        self.frame, self.history = None,[]
        self.display_kind = "Acquisition"
        def run():
            acquire(folder, plan, False, self.cancel, self.report,
                    checkpoint=self._checkpoint, reviewed_home=reviewed)
            with self.lock:
                if self.cancel.is_set():
                    self.report(state="STOPPED",message="Data saved. No upload submitted.")
                    return
                self.report(state="UPLOADING",message="Acquisition complete. Preparing upload.")
            self._upload(folder)
        return self._queue("SCANNING", "Checking laser OFF and stage feedback before Z Home.",
            run, session_id=sid, point=0,total=plan.nx*plan.ny,simulated=False,
            task_id="",destination=transfer.DESTINATION)

    def _upload(self, folder):
        result = transfer.upload(folder,progress=lambda text:self.report(message=text))
        self.report(state=result["status"], task_id=result["task_id"], destination=result["destination"],
            message=f"Globus {result['status']} · {result['destination']} · {result['task_id']}")

    def retry(self, folder):
        with self.lock:
            if folder.parent.resolve() != self.data.resolve():
                raise RuntimeError("Select a real session in the local data directory.")
            return self._queue("UPLOADING","Checking the previous Globus task.",lambda:self._upload(folder),
                     session_id=folder.name,simulated=False,task_id="",destination=transfer.DESTINATION,
                     point=0,total=0)

    def stop(self):
        with self.lock:
            if self.state["state"] in MANUAL_LASER:
                return self.laser_off()
            if self.approval:
                self.approval = None
                self.report(state="IDLE",message="Scan approval revoked.")
            elif self.active and self.state["state"] in ("SCANNING","SIMULATING","STOPPING","PAUSED","PAUSING","DARK","HOMING","MOVING","REFERENCE"):
                self.cancel.set()
                self.hold.clear()
                self.report(state="STOPPING",message="Stopping. Verify the laser and motion at the instrument.")
            return self.snapshot()
