"""Portable Raman broker integration. The service accepts no paths, powers or positions."""
import json
from concurrent.futures import Future, CancelledError
from pathlib import Path
from typing import Annotated
from intersect_sdk import (
    IntersectBaseCapabilityImplementation, IntersectCapabilityError,
    IntersectService, IntersectServiceConfig, ControlPlaneConfig, HierarchyConfig,
    get_schema_from_capability_implementations, intersect_message, intersect_status,
)
from pydantic import BaseModel, ConfigDict, Field
from .capabilities import RAMAN_SERVICE, TRANSFER_SERVICE
from .transfer import SESSION_ID

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "Portable_Raman_Config/ihub.local.json"
BROKER_ENV = ROOT / "Portable_Raman_Docker/.env"
HIERARCHY = HierarchyConfig(organization="vtech", facility="pcl", system="raman",
                            subsystem="station", service=RAMAN_SERVICE)


class Result(BaseModel):
    message: str


class FocusResult(Result):
    session_id: str
    confirmed_z_mm: float
    status: str


class FocusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    focus_id: str = Field(default="", pattern="^(?:[0-9a-f]{32})?$",
                          description="Assigned by the dedicated Campaign service. Leave blank.")


class TransferRequest(FocusRequest):
    focus_id: str = Field(default="", pattern="^(?:[0-9a-f]{32}|unlinked)?$",
                          description="Assigned from the Campaign connection. Leave blank.")
    session_id: str = Field(default="", pattern=f"^(?:{SESSION_ID.pattern})?$",
                            description="Leave blank for a linked Auto Focus or the local picker. An exact completed session ID requests a folder transfer to VT ARC.")


class TransferResult(Result):
    status: str
    session_id: str = ""
    task_id: str = ""
    arc_path: str = ""


class _Desktop(IntersectBaseCapabilityImplementation):
    def __init__(self, controller, show_window=None):
        super().__init__()
        self.control = controller
        self.show_window = show_window

    @intersect_status()
    def state(self) -> str:
        """Read station state. No command or USB access."""
        return self.control.snapshot()["state"]

    def _display(self, action, session_id="", focus_id=""):
        if self.show_window is None:
            raise IntersectCapabilityError("The station has no desktop window.")
        try:
            result = self.show_window(action=action, session_id=session_id, focus_id=focus_id)
            if not isinstance(result, Future):
                return result
            # Only this request thread waits. Tk, the instrument and broker heartbeats continue.
            try:
                return result.result(timeout=25*60)
            except CancelledError:
                raise RuntimeError("Auto Focus cancelled locally. No upload requested.") from None
            except TimeoutError:
                result.cancel()
                raise RuntimeError("Campaign wait expired. Check the controller and any active task before retrying.") from None
        except RuntimeError as exc:
            raise IntersectCapabilityError(str(exc)) from None


class Raman(_Desktop):
    """Open the local controller or review Auto Focus."""
    intersect_sdk_capability_name = "Portable_Raman"

    @intersect_message()
    def open_controller(self) -> Result:
        """Show the existing Raman Controller on the instrument PC. No USB or acquisition."""
        self._display("open_controller")
        return Result(message="Raman Controller shown on the instrument PC.")

    @intersect_message()
    def auto_focus(self, request: Annotated[FocusRequest, Field(default_factory=FocusRequest)]) -> FocusResult:
        """Wait for local approval, acquisition, shutdown, parking and saved files."""
        row = self._display("auto_focus", focus_id=request.focus_id)
        if row["state"] != "SAVED_LOCAL" or row.get("confirmed_z_mm") is None:
            if row["state"] == "LASER_FAULT":
                # A failed acquisition must never supply a session ID to the transfer node.
                detail = row["message"].replace(" · ", " - ")
                raise IntersectCapabilityError(f"LASER_FAULT. No upload. {detail} Local run {row['session_id']}.")
            raise IntersectCapabilityError(f"Auto Focus {row['state']}. No upload. {row['message']}")
        sid, z = row["session_id"], row["confirmed_z_mm"]
        return FocusResult(status="SAVED_LOCAL", session_id=sid, confirmed_z_mm=z,
                           message=f"Focus Z {z:.5f} mm. Saved locally in {sid}.")


class GlobusTransfer(_Desktop):
    """Review the current transfer plan or transfer completed measurements to VT ARC."""
    intersect_sdk_capability_name = "Globus_Transfer"

    @intersect_message()
    def globus_transfer(self, request: TransferRequest) -> TransferResult:
        """Transfer the completed folder and wait for verification, or open the local picker."""
        sid = request.session_id
        if request.focus_id == "unlinked":
            return TransferResult(status="LOCAL_ONLY",message="Transfer disconnected. No files sent.")
        if request.focus_id and not sid:
            raise IntersectCapabilityError("Missing Auto Focus session ID. No transfer requested.")
        row = self._display("globus_transfer", sid, request.focus_id)
        status = row.get("state", row.get("status"))
        if not sid and status in ("SELECT","EMPTY"):
            return TransferResult(**row)
        if status != "SUCCEEDED" or row.get("session_id") != sid or not row.get("task_id"):
            raise IntersectCapabilityError(f"Globus {status}. {row['message']}")
        path = row.get("destination") or row["arc_path"]
        focus = ""
        if request.focus_id:
            record = json.loads((self.control.data/sid/"completion.json").read_bytes())
            focus = f"Focus Z {record['zero_search']['confirmed_z_mm']:.5f} mm. "
        return TransferResult(status=status, session_id=sid, task_id=row["task_id"],arc_path=path,
                              message=f"{focus}Globus SUCCEEDED. {path} · Task {row['task_id']}")


# The installed iHub lifecycle parser registers a single capability per service.
# Both services share one local controller and the private Raman broker.
SERVICES = {Raman: HIERARCHY, GlobusTransfer: HIERARCHY.model_copy(update={"service": TRANSFER_SERVICE})}


def schema(implementation):
    return get_schema_from_capability_implementations([implementation], SERVICES[implementation])


def broker():
    """Use only the dedicated loopback broker and its own local credentials."""
    cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    item = cfg["broker"]
    if (item["host"], item["port"], item["protocol"]) != ("127.0.0.1", 5673, "amqp0.9.1"):
        raise RuntimeError("This station only accepts the Portable Raman broker at 127.0.0.1:5673.")
    if cfg["operator"]["restricted_broker_access_confirmed"] is not True:
        raise RuntimeError("Broker access restrictions have not been confirmed.")
    lines = BROKER_ENV.read_text(encoding="utf-8-sig").splitlines()
    def setting(key):
        matches = [line.partition("=")[2] for line in lines if line.startswith(key+"=")]
        if len(matches) != 1 or not matches[0].strip():
            raise RuntimeError("Missing or ambiguous Portable Raman broker credentials.")
        return matches[0]
    username = setting("BROKER_USERNAME")
    if username != item["username"] or username != "portable_raman":
        raise RuntimeError("Check the Portable Raman broker account.")
    password = setting("BROKER_PASSWORD")
    try:
        return ControlPlaneConfig(host=item["host"], port=item["port"], protocol=item["protocol"],
                                  username=username, is_root=item["is_root"], password=password)
    except (TypeError, ValueError):
        raise RuntimeError("Invalid Portable Raman broker settings.") from None


def serve(control, stop, notify, show_window=None):
    while not stop.is_set():
        services = []
        try:
            notify("Connecting")
            for cls, hierarchy in SERVICES.items():
                config = IntersectServiceConfig(hierarchy=hierarchy, brokers=[broker()], status_interval=60.0)
                instance = IntersectService([cls(control, show_window)], config)
                services.append(instance)
                instance.startup()
                if not instance.is_connected():
                    raise RuntimeError("Broker unavailable")
            notify("Connected")
            while not stop.wait(2):
                if any(not s.is_connected() or s.considered_unrecoverable() for s in services):
                    break
        except Exception as err:
            notify("Offline · " + type(err).__name__)
        finally:
            for instance in reversed(services):
                try:
                    instance.shutdown()
                except Exception:
                    pass
        if not stop.is_set():
            notify("Offline · retry in 15 s")
            stop.wait(15)
    notify("Disconnected")
