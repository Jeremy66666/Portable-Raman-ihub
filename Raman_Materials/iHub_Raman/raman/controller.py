"""One controller per station. Only the local UI can approve a physical plan."""
import copy
from collections import deque
import secrets
import threading
import time

from . import transfer
from .diagnostics import inspect
from .workflow import DATA, DEMO, DLL, MOTOR, AXIS, acquire, session_id, identity, save, timestamp
from .motion import Kinesis
from .spectrometer import Spectrometer


class Controller:
    def __init__(self, data=DATA):
        self.data = data
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.hold = threading.Event()
        self.events = deque(maxlen=1200)
        self.display_kind = ""
        self.active = False
        self.approval = None
        self.usb = {}
        self.motion_rows = {}
        self.motion_axis = None
        self.frame = None
        self.history = []
        self.state = dict(state="IDLE", message="Waiting for the USB check.", session_id="", point=0,
                          total=0, task_id="", destination=transfer.DESTINATION, simulated=False)
        self.last_probe = 0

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
                self.frame = change.pop("frame")
                if self.frame["phase"] == "dark":
                    self.display_kind = "Dark reference"
                    self.history = []
                elif self.frame["phase"] == "coarse" and len(self.history) >= 10:
                    self.history = []
                if self.frame["phase"] in ("coarse", "fine"):
                    self.history.append((self.frame["position_mm"]["Z"],self.frame["score"]))
            self.state.update(change)
            if "message" in change:
                self.events.append((time.strftime("%H:%M:%S"), self.state["state"], change["message"]))

    def _idle(self):
        self._expire()
        if self.active or self.approval:
            raise RuntimeError("A job or approval is active. Wait or use Stop first.")

    def _queue(self, state, message, job, **fields):
        self._idle()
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
                        self.report(state="STOPPED" if self.cancel.is_set() else "ERROR",
                                    message=str(exc) or type(exc).__name__)
            finally:
                with self.lock:
                    self.active = False
        self.thread = threading.Thread(target=worker, name="raman-station")
        self.thread.start()
        return self.snapshot()

    def check(self):
        def run():
            info = inspect()
            with self.lock:
                self.usb = info
                self.last_probe = time.monotonic()
                msg = " · ".join(info["errors"])
                if info["usb_ok"]:
                    issues = [axis for axis,row in info["axes"].items() if not row["homed"]]
                    msg = "USB 4/4 connected. Laser OFF at check. " + ("Not homed: " + " ".join(issues) if issues else "Verify travel limits before a scan.")
                self.report(state="IDLE" if info["usb_ok"] else "USB_ERROR", message=msg)
        with self.lock:
            self._idle()
            self.usb = {}
            self.last_probe = 0
            return self._queue("CHECKING","Checking Windows drivers and vendor APIs...",run)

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

    def approve(self, plan):
        with self.lock:
            self._idle()
            if not self.usb.get("usb_ok") or not self.last_probe or time.monotonic()-self.last_probe > 300:
                raise RuntimeError("Run Check USB first. The check is valid for five minutes.")
            plan.validate()
            for axis,row in self.usb["axes"].items():
                issues = [s for s in row["issues"] if s != "Read-only mode. Set software travel limits for all three axes."]
                if not row["homed"] or row["moving"] or issues:
                    raise RuntimeError(f"{axis} cannot start. {' '.join(issues) or 'Check homing and motion.'}")
                if abs(row["mm"]-plan.origin[axis]) > .0011:
                    raise RuntimeError("Start position differs from the last USB check.")
            code = "R-" + secrets.token_hex(5).upper()
            self.approval = (code,time.monotonic()+300,copy.deepcopy(plan))
            self.report(state="ARMED",message="Plan approved locally. Waiting for a one-time code valid for five minutes.",
                        point=0,total=plan.nx*plan.ny,session_id="",task_id="",simulated=False,
                        destination=transfer.DESTINATION)
            return code

    def start(self, code):
        with self.lock:
            self._expire()
            if not self.approval or not secrets.compare_digest(self.approval[0], code.strip()):
                raise RuntimeError("Invalid, used or expired code. Review the plan at the station.")
            plan = self.approval[2]
            self.approval = None
            self.last_probe = 0
            return self._scan(plan,False)

    def simulate(self):
        with self.lock:
            return self._scan(DEMO,True)

    def _scan(self, plan, simulated):
        self._idle()
        sid = session_id()
        folder = (self.data/"simulation" if simulated else self.data)/sid
        self.frame, self.history = None,[]
        self.display_kind = "Simulation" if simulated else "Acquisition"
        def run():
            acquire(folder, plan, simulated, self.cancel, self.report, checkpoint=self._checkpoint)
            with self.lock:
                if simulated:
                    self.report(state="SIMULATED",message=f"Simulation complete · 4 XY points · 40 focus frames · No upload · {sid}")
                    return
                if self.cancel.is_set():
                    self.report(state="STOPPED",message="Data saved. No upload submitted.")
                    return
                self.report(state="UPLOADING",message="Acquisition complete. Preparing upload.")
            self._upload(folder)
        return self._queue("SIMULATING" if simulated else "SCANNING",
            "Simulating without USB access." if simulated else "Checking instruments, start position and dark frame.",
            run, session_id=sid, point=0,total=plan.nx*plan.ny,simulated=simulated,
            task_id="",destination="" if simulated else transfer.DESTINATION)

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
            if self.approval:
                self.approval = None
                self.report(state="IDLE",message="Scan approval revoked.")
            elif self.active and self.state["state"] in ("SCANNING","SIMULATING","STOPPING","PAUSED","PAUSING","DARK","HOMING","MOVING"):
                self.cancel.set()
                self.hold.clear()
                self.report(state="STOPPING",message="Stopping. Verify the laser and motion at the instrument.")
            return self.snapshot()
