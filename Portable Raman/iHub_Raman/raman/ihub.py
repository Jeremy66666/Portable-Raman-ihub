"""Portable Raman broker integration. The service accepts no paths, powers or positions."""
import json
from concurrent.futures import Future, CancelledError
from pathlib import Path
from typing import Annotated, Literal
from intersect_sdk import (
    IntersectBaseCapabilityImplementation, IntersectCapabilityError,
    IntersectService, IntersectServiceConfig, ControlPlaneConfig, HierarchyConfig,
    get_schema_from_capability_implementations, intersect_message, intersect_status,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .capabilities import RAMAN_SERVICE, TRANSFER_SERVICE, ML_SERVICE
from .machine_learning import PYTHON as ML_PYTHON, compare, predict
from . import ml_pure
from .ml_training import TrainingRun
from .ml_flow import Workflow
from .session_names import AUTO_ID, SESSION_ID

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


class CalibrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(default="", pattern=f"^(?:{AUTO_ID.pattern})?$",
                            description="Leave blank. A connected Auto Focus supplies its silicon repeat.")

    # Old standalone Calibration nodes send null. Keep a named request here
    # because INTERSECT keys all Annotated inputs by the same schema name.
    @model_validator(mode="before")
    @classmethod
    def standalone(cls, data):
        return {} if data is None else data


class CalibrationResult(Result):
    session_id: str = ""
    calibration_id: str = Field(pattern="^[0-9a-f]{32}$")
    offset_cm_1: float


class LinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    focus_id: str = Field(default="", pattern="^(?:[0-9a-f]{32})?$",
                          description="Assigned by the dedicated Campaign service. Leave blank.")


class FocusRequest(LinkRequest):
    calibration_id: str = Field(default="", pattern="^(?:[0-9a-f]{32})?$",
                                description="Leave blank. A connected Calibration supplies this ID.")


class ScanRequest(LinkRequest):
    calibration_id: str = Field(default="", pattern="^(?:[0-9a-f]{32})?$",
                                description="Assigned only when Calibration follows Auto Focus.")
    session_id: str = Field(default="", pattern=f"^(?:{AUTO_ID.pattern})?$",
                            description="Connect Auto Focus to reuse its plane, or leave blank to hold the current Z.")

    @model_validator(mode="before")
    @classmethod
    def standalone(cls, data):
        return {} if data is None else data


class ScanResult(FocusResult):
    confirmed_z_mm: float | None
    manual_z_mm: float | None = None
    focus_session_id: str
    point_count: int


class TransferRequest(LinkRequest):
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

    def _display(self, action, session_id="", focus_id="", **options):
        if self.show_window is None:
            raise IntersectCapabilityError("The station has no desktop window.")
        try:
            result = self.show_window(action=action, session_id=session_id, focus_id=focus_id, **options)
            if not isinstance(result, Future):
                return result
            # Only this request thread waits. Tk, the instrument and broker heartbeats continue.
            try:
                # Include the local review, continuous XY interval and export.
                return result.result(timeout=(60 if action == "grid_scan" else 25)*60)
            except CancelledError:
                raise RuntimeError(f"{action.replace('_',' ').title()} cancelled locally. No upload requested.") from None
            except TimeoutError:
                result.cancel()
                raise RuntimeError("Campaign wait expired. Check the controller and any active task before retrying.") from None
        except RuntimeError as exc:
            raise IntersectCapabilityError(str(exc)) from None


class Raman(_Desktop):
    """Open the local controller and review acquisitions at the instrument."""
    intersect_sdk_capability_name = "Portable_Raman"

    @intersect_message()
    def open_controller(self) -> Result:
        """Show the existing Raman Controller on the instrument PC. No USB or acquisition."""
        self._display("open_controller")
        return Result(message="Raman Controller shown on the instrument PC.")

    @intersect_message()
    def calibration(self, request: CalibrationRequest) -> CalibrationResult:
        """Review the connected Auto Focus silicon repeat or a standalone reference. Continue after Apply."""
        sid = request.session_id
        row = self._display("calibration", sid)
        if (row.get("state") != "APPLIED" or not row.get("calibration_id")
                or row.get("session_id", "") != sid):
            raise IntersectCapabilityError("Calibration was not applied. Check the station.")
        offset = row["offset_cm_1"]
        return CalibrationResult(session_id=sid, calibration_id=row["calibration_id"], offset_cm_1=offset,
                                 message=f"Silicon calibration applied. Offset {offset:+.3f} cm^-1.")

    @intersect_message()
    def auto_focus(self, request: Annotated[FocusRequest, Field(default_factory=FocusRequest)]) -> FocusResult:
        """Wait for local approval, acquisition, verified shutdown and a saved focus plane."""
        options = {"calibration_id": request.calibration_id} if request.calibration_id else {}
        row = self._display("auto_focus", focus_id=request.focus_id, **options)
        if row["state"] != "SAVED_LOCAL" or row.get("confirmed_z_mm") is None:
            if row["state"] == "LASER_FAULT":
                # A failed acquisition must never supply a session ID to the transfer node.
                detail = row["message"].replace(" · ", " - ")
                raise IntersectCapabilityError(f"LASER_FAULT. No upload. {detail} Local run {row['session_id']}.")
            raise IntersectCapabilityError(f"Auto Focus {row['state']}. No upload. {row['message']}")
        sid, z = row["session_id"], row["confirmed_z_mm"]
        return FocusResult(status="SAVED_LOCAL", session_id=sid, confirmed_z_mm=z,
                           message=f"Focus Z {z:.5f} mm. Saved locally in {sid}.")

    def _scan(self, operation, request):
        if request.calibration_id and not request.session_id:
            raise IntersectCapabilityError("Missing Auto Focus for the linked calibration.")
        options = {"calibration_id": request.calibration_id} if request.calibration_id else {}
        row = self._display(operation, request.session_id, request.focus_id, **options)
        manual = not request.session_id
        z = row.get("manual_z_mm" if manual else "confirmed_z_mm")
        count = row.get("total")
        if (row.get("state") != "SAVED_LOCAL" or row.get("scan_type") != operation
                or type(count) is not int or not 1 <= count <= (100 if operation == "line_scan" else 400)
                or type(row.get("point")) is not int or row["point"] != count or z is None
                or not row.get("session_id") or row["session_id"] == request.session_id):
            raise IntersectCapabilityError(f"{operation} incomplete. No upload. {row.get('message','')}")
        sid = row["session_id"]
        source = "current" if manual else "focus"
        return ScanResult(session_id=sid, focus_session_id=request.session_id, point_count=count,
                          confirmed_z_mm=None if manual else z, manual_z_mm=z if manual else None,
                          status="SAVED_LOCAL",
                          message=f"{operation} saved {count} points at {source} Z {z:.5f} mm in {sid}.")

    @intersect_message()
    def grid_scan(self, request: ScanRequest) -> ScanResult:
        """Set X and Y point counts locally at fixed Z. Continuous illumination includes XY moves."""
        return self._scan("grid_scan", request)

    @intersect_message()
    def line_scan(self, request: ScanRequest) -> ScanResult:
        """Set line axis and point count locally at fixed Z. Continuous illumination includes moves."""
        return self._scan("line_scan", request)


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
            raise IntersectCapabilityError("Missing acquisition session ID. No transfer requested.")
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
            if "zero_search" in record:
                focus = f"Focus Z {record['zero_search']['confirmed_z_mm']:.5f} mm. "
            else:
                ref = record["plan"]["reference"]
                source, z = (("manual", ref["manual_z_mm"]) if "manual_z_mm" in ref
                             else ("focus", ref["confirmed_z_mm"]))
                focus = f"{record['scan_type']} {record['point_count']} points at {source} Z {z:.5f} mm. "
        return TransferResult(status=status, session_id=sid, task_id=row["task_id"],arc_path=path,
                              message=f"{focus}Globus SUCCEEDED. {path} · Task {row['task_id']}")


class MLRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(default="", pattern=f"^(?:{SESSION_ID.pattern})?$",
                              description="Completed local session ID. Leave blank for a direct scan, Auto Focus or transfer connection.")


class PureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(default="", pattern=f"^(?:{SESSION_ID.pattern})?$",
                            description="Exact completed High 300 ms scan name in sessions, Test_Data or Data_Base.")


Truth = Literal["Unknown", "R6G", "MB", "DI Water"]


class PureComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(default="", pattern=f"^(?:@reference|{SESSION_ID.pattern})?$",
                            description="Select or type a scan folder. Use @reference to replay the three 01 scans.")
    truth: Truth = Field(default="Unknown", description="True sample for scan 1. Unknown skips accuracy.")
    session_id_2: str = Field(default="", pattern=f"^(?:{SESSION_ID.pattern})?$", description="Optional second scan name.")
    truth_2: Truth = Field(default="Unknown", description="Ground truth for scan 2.")
    session_id_3: str = Field(default="", pattern=f"^(?:{SESSION_ID.pattern})?$", description="Optional third scan name.")
    truth_3: Truth = Field(default="Unknown", description="Ground truth for scan 3.")


class DataRequest(PureComparisonRequest):
    analysis_mode: Literal["Standard", "Multi-label"] = Field(
        default="Standard", description="Multi-label runs independent R6G and MB detectors on selected scans.")
    session_id: str = Field(default="", pattern=f"^(?:@paper03|@mix5|@reference|{SESSION_ID.pattern})?$",
                            description="Scan folder, @mix5 for five mixed grids, @reference for pure 01 scans, or @paper03 for the paper pilot.")

    @model_validator(mode="before")
    @classmethod
    def default_grids(cls, data):
        return {} if data is None else data


class DataLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data_id: str = Field(pattern="^[a-f0-9]{32}$", description="Connect data_id from the preceding ML node.")


class TrainModelsRequest(DataLink):
    mode: Literal["Review", "Retrain"] = Field(
        default="Review", description="Retrain saves a separate V2.2 candidate. Baselines stay fixed.")
    advanced: str = Field(default="", max_length=2048, description="V2.2 training options")


class DataResult(Result):
    data_id: str


class TrainingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["Review", "Retrain"] = Field(
        default="Review", description="Review verifies V2.2 without training. Retrain saves a separate candidate.")

    @model_validator(mode="before")
    @classmethod
    def default_review(cls, data):
        return {} if data is None else data


class TrainingLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    training_id: str = Field(pattern="^[a-f0-9]{32}$", description="Connect the preceding 07 step.")


class TrainingResult(Result):
    training_id: str


class PointPrediction(BaseModel):
    point: int
    scores: list[float]
    candidates: list[str]
    reason: str


class MLResult(Result):
    session_id: str
    model: str
    targets: list[str]
    points: list[PointPrediction]


class ComparisonResult(Result):
    session_id: str
    point_count: int
    rejected: int
    report_file: str


class PreprocessResult(Result):
    session_id: str
    point_count: int
    accepted: int
    rejected: int
    report_folder: str
    raw_shift: list[float]
    raw_counts: list[float]
    aligned_shift: list[float]
    normalized: list[float]


class MachineLearning(IntersectBaseCapabilityImplementation):
    """Analyze saved spectra at each measured position without any device access."""
    intersect_sdk_capability_name = "Machine_Learning"

    def __init__(self, controller, show_window=None):
        super().__init__()
        self.sessions = controller.data
        self.folder_schema = None
        self._training = TrainingRun()
        self._workflow = Workflow(self.sessions, self._training)

    @intersect_status()
    def state(self) -> str:
        """Report environment availability without starting the worker."""
        if self.folder_schema is not None:
            from .ml_picker import catalog
            try:
                self.folder_schema["x-raman-folders"] = catalog(self.sessions)
            except (OSError, ValueError):
                # Directory access must never interrupt broker registration.
                self.folder_schema.pop("x-raman-folders", None)
        return "Installed" if ML_PYTHON.is_file() else "Missing Machine_Learning environment"

    def _flow(self, action, *args):
        try:
            return DataResult(**action(*args))
        except (ValueError, OSError) as exc:
            raise IntersectCapabilityError(str(exc)) from None

    @intersect_message()
    def input_data(self, request: DataRequest) -> DataResult:
        """Blank uses the 15 training grids. Select up to three folders for analysis only."""
        return self._flow(self._workflow.inputs, request)

    @intersect_message()
    def train_models(self, request: TrainModelsRequest) -> DataResult:
        """Review saved results or fit a separate V2.2 candidate on the 15 grids."""
        return self._flow(self._workflow.train, request.data_id, request.mode, request.advanced)

    @intersect_message()
    def analysis_pca_svm(self, request: DataLink) -> DataResult:
        """PCA-SVM uses V3.0 dye detection in Multi-label and V2.2 for Standard and training review."""
        return self._flow(self._workflow.evaluate, request.data_id, "analysis_pca_svm")

    @intersect_message()
    def analysis_cnn(self, request: DataLink) -> DataResult:
        """CNN uses V3.0 dye detection in Multi-label and V2.2 for Standard and training review."""
        return self._flow(self._workflow.evaluate, request.data_id, "analysis_cnn")

    @intersect_message()
    def analysis_transformer(self, request: DataLink) -> DataResult:
        """Transformer uses V3.0 dye detection in Multi-label and V2.2 for Standard and training review."""
        return self._flow(self._workflow.evaluate, request.data_id, "analysis_transformer")

    @intersect_message()
    def baseline_svm(self, request: DataLink) -> DataResult:
        """PCA-SVM uses adapted dye detection in Multi-label and the pure baseline for Standard and training review."""
        return self._flow(self._workflow.evaluate, request.data_id, "baseline_svm")

    @intersect_message()
    def baseline_deepcnn(self, request: DataLink) -> DataResult:
        """DeepCNN uses adapted dye detection in Multi-label and the pure baseline for Standard and training review."""
        return self._flow(self._workflow.evaluate, request.data_id, "baseline_deepcnn")

    @intersect_message()
    def baseline_transformer(self, request: DataLink) -> DataResult:
        """RamanFormer uses adapted dye detection in Multi-label and the pure baseline for Standard and training review."""
        return self._flow(self._workflow.evaluate, request.data_id, "baseline_transformer")

    def _step(self, operation, request):
        try:
            return TrainingResult(**self._training.advance(operation, **request.model_dump()))
        except ValueError as exc:
            raise IntersectCapabilityError(str(exc)) from None

    @intersect_message()
    def training_data(self, request: TrainingRequest) -> TrainingResult:
        """Review saved V2.2 data or opt into training a new candidate using the same 15 grids."""
        return self._step("training_data", request)

    @intersect_message()
    def prepare_spectra(self, request: TrainingLink) -> TrainingResult:
        """Pair darks, check the detector, remove baseline, align and scale all 6,000 spectra."""
        return self._step("prepare_spectra", request)

    @intersect_message()
    def split_grids(self, request: TrainingLink) -> TrainingResult:
        """Check whole-grid train, validation and test groups and verify the source fingerprints."""
        return self._step("split_grids", request)

    @intersect_message()
    def fit_pca_svm(self, request: TrainingLink) -> TrainingResult:
        """Review or fit the PCA-SVM and calibrate water QC on the training grids."""
        return self._step("fit_pca_svm", request)

    @intersect_message()
    def fit_cnn(self, request: TrainingLink) -> TrainingResult:
        """Review or train the CNN on the same spectra, then select an epoch by validation."""
        return self._step("fit_cnn", request)

    @intersect_message()
    def fit_transformer(self, request: TrainingLink) -> TrainingResult:
        """Review or train the Transformer on the same spectra and validation groups."""
        return self._step("fit_transformer", request)

    @intersect_message()
    def test_holdout(self, request: TrainingLink) -> TrainingResult:
        """Evaluate the three models and review decisions on the fixed retrospective holdout."""
        return self._step("test_holdout", request)

    @intersect_message()
    def refit_all(self, request: TrainingLink) -> TrainingResult:
        """Verify the original 6,000-point refit or train a separate candidate. Never deploy."""
        return self._step("refit_all", request)

    def _predict(self, model, request):
        try:
            run = ml_pure.predict if model in ml_pure.ALIASES else predict
            return MLResult(**run(model, self.sessions, request.session_id))
        except ValueError as exc:
            raise IntersectCapabilityError(str(exc)) from None

    @intersect_message()
    def pca_svm(self, request: PureRequest) -> MLResult:
        """PCA-SVM for High 300 ms pure R6G, methylene blue or DI water. Labels only."""
        return self._predict("pca_svm", request)

    @intersect_message()
    def pca_svm_v2(self, request: PureRequest) -> MLResult:
        """Alias for the current High 300 ms pure-sample PCA-SVM."""
        return self._predict("pca_svm_v2", request)

    @intersect_message()
    def cnn(self, request: PureRequest) -> MLResult:
        """CNN for High 300 ms pure R6G, methylene blue or DI water. Labels only."""
        return self._predict("cnn", request)

    @intersect_message()
    def transformer(self, request: PureRequest) -> MLResult:
        """Transformer for High 300 ms pure R6G, methylene blue or DI water. Labels only."""
        return self._predict("transformer", request)

    @intersect_message()
    def cnn_v2(self, request: PureRequest) -> MLResult:
        """Alias for the current High 300 ms pure-sample CNN."""
        return self._predict("cnn_v2", request)

    @intersect_message()
    def transformer_v2(self, request: PureRequest) -> MLResult:
        """Alias for the current High 300 ms pure-sample Transformer."""
        return self._predict("transformer_v2", request)

    @intersect_message()
    def pure_compare(self, request: PureComparisonRequest) -> ComparisonResult:
        """Compare three V2.2 models on up to three calibrated High 300 ms scans."""
        try:
            sid = request.session_id
            if sid == ml_pure.REFERENCE:
                if (request.session_id_2 or request.session_id_3 or
                        any(v != "Unknown" for v in (request.truth, request.truth_2, request.truth_3))):
                    raise ValueError("For the 01 replay, clear the other folders and leave truth as Unknown.")
                entries = None
            else:
                entries = [(sid, request.truth), (request.session_id_2, request.truth_2),
                           (request.session_id_3, request.truth_3)]
            return ComparisonResult(**ml_pure.compare(self.sessions, sid, entries=entries))
        except ValueError as exc:
            raise IntersectCapabilityError(str(exc)) from None

    @intersect_message()
    def baseline_pca_svm(self, request: MLRequest) -> MLResult:
        """Literature PCA and RBF-SVM control. No engineered bands or projection features."""
        return self._predict("baseline_pca_svm", request)

    @intersect_message()
    def baseline_cnn(self, request: MLRequest) -> MLResult:
        """Liu-style DeepCNN adapted to three Raman mixture labels."""
        return self._predict("baseline_cnn", request)

    @intersect_message()
    def baseline_ramanformer(self, request: MLRequest) -> MLResult:
        """RamanFormer classifier adapted to three mixture labels."""
        return self._predict("baseline_ramanformer", request)

    @intersect_message()
    def baseline_compare(self, request: MLRequest) -> ComparisonResult:
        """Compare V2.1 and three literature controls on one session. Save pointwise CSV locally."""
        try:
            return ComparisonResult(**compare(self.sessions, request.session_id))
        except ValueError as exc:
            raise IntersectCapabilityError(str(exc)) from None

    @intersect_message()
    def preprocess_spectra(self, request: MLRequest) -> PreprocessResult:
        """Preview point one before and after processing. Export all spectra and V2 quality checks locally."""
        from .preprocess_report import preprocess_spectra

        try:
            return PreprocessResult(**preprocess_spectra(self.sessions, request.session_id))
        except ValueError as exc:
            raise IntersectCapabilityError(str(exc)) from None


# The installed iHub lifecycle parser registers a single capability per service.
SERVICES = {Raman: HIERARCHY,
            GlobusTransfer: HIERARCHY.model_copy(update={"service": TRANSFER_SERVICE}),
            MachineLearning: HIERARCHY.model_copy(update={"service": ML_SERVICE})}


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
                config = IntersectServiceConfig(hierarchy=hierarchy, brokers=[broker()],
                                                status_interval=30.0 if cls is MachineLearning else 60.0)
                implementation = cls(control, show_window)
                instance = IntersectService([implementation], config)
                if cls is MachineLearning:
                    # In the installed SDK, startup and polling serialize this dictionary
                    # immediately after state(). Keep mutable data out of the request schema.
                    doc = getattr(instance, "_schema", None)
                    if isinstance(doc, dict):
                        info = doc.get("capabilities", {}).get("Machine_Learning")
                        if isinstance(info, dict):
                            implementation.folder_schema = info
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
