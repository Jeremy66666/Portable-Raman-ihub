"""Portable Raman broker integration. The service accepts no paths, powers or positions."""
import json
from pathlib import Path
from intersect_sdk import (
    IntersectBaseCapabilityImplementation, IntersectCapabilityError,
    IntersectService, IntersectServiceConfig, ControlPlaneConfig, HierarchyConfig,
    get_schema_from_capability_implementations, intersect_message, intersect_status,
)
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "Portable_Raman_Config/ihub.local.json"
BROKER_ENV = ROOT / "Portable_Raman_Docker/.env"
HIERARCHY = HierarchyConfig(organization="vtech", facility="pcl", system="raman",
                            subsystem="station", service="portable-raman")


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_code: str = Field(pattern=r"^R-[0-9A-F]{10}$", description="One-time code from the local Raman station")


class Result(BaseModel):
    state: str
    message: str
    session_id: str
    point: int
    total: int
    simulated: bool
    task_id: str
    destination: str


class Raman(IntersectBaseCapabilityImplementation):
    """Autofocus at each XY position and submit completed spectroscopy data to Globus."""
    intersect_sdk_capability_name = "Portable_Raman"

    def __init__(self, controller):
        super().__init__()
        self.control = controller

    def _call(self, method, *args):
        try:
            return Result.model_validate(method(*args))
        except (ValueError, RuntimeError) as exc:
            raise IntersectCapabilityError(str(exc)) from None

    @intersect_status()
    def state(self) -> str:
        """Read station state. No command or USB access."""
        return self.control.snapshot()["state"]

    @intersect_message()
    def get_status(self) -> Result:
        """Read the last station update, point count and Globus receipt."""
        return self._call(self.control.snapshot)

    @intersect_message()
    def simulate(self) -> Result:
        """Retired. Old campaigns cannot trigger acquisitions."""
        raise IntersectCapabilityError("Simulation is disabled. No hardware command was sent.")

    @intersect_message()
    def start_scan(self, request: Request) -> Result:
        """Start the approved local plan once. Query get_status for completion."""
        return self._call(self.control.start, request.run_code)

    @intersect_message()
    def stop_scan(self) -> Result:
        """Cancel acquisition or revoke an unused approval. Verify shutdown locally."""
        return self._call(self.control.stop)


def schema():
    return get_schema_from_capability_implementations([Raman], HIERARCHY)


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


def service(control):
    config = IntersectServiceConfig(hierarchy=HIERARCHY, brokers=[broker()], status_interval=60.0)
    return IntersectService([Raman(control)],config)


def serve(control, stop, notify):
    while not stop.is_set():
        instance = None
        try:
            notify("Connecting")
            instance = service(control)
            instance.startup()
            if not instance.is_connected():
                raise RuntimeError("Broker unavailable")
            notify("Connected")
            while not stop.wait(2):
                if not instance.is_connected() or instance.considered_unrecoverable():
                    break
        except Exception as err:
            notify("Offline · " + type(err).__name__)
        finally:
            if instance is not None:
                try:
                    instance.shutdown()
                except Exception:
                    pass
        if not stop.is_set():
            notify("Offline · retry in 15 s")
            stop.wait(15)
    notify("Disconnected")
