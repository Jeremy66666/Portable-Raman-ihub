"""Bind calibration and measurement IDs along direct Raman campaign edges."""
from collections import Counter
from uuid import uuid4

from intersect_orchestrator.app.api.v1.endpoints.orchestrator.models.campaign import (
    Input, Output, Value,
)
from intersect_orchestrator.app.core.campaign_orchestrator import CampaignOrchestrator


RAMAN = ("vtech.pcl.raman.station.portable-raman", "Portable_Raman")
CALIBRATION = (*RAMAN, "calibration")
FOCUS = (*RAMAN, "auto_focus")
SCANS = {(*RAMAN, method) for method in ("grid_scan", "line_scan")}
MEASUREMENTS = SCANS | {FOCUS}
TRANSFER = ("vtech.pcl.raman.station.raman-globus-transfer", "Globus_Transfer", "globus_transfer")
MODELS = {("vtech.pcl.raman.station.raman-machine-learning", "Machine_Learning", method)
          for method in ("pca_svm", "pca_svm_v2", "cnn", "transformer", "baseline_pca_svm",
                         "baseline_cnn", "baseline_ramanformer", "baseline_compare")}


def _endpoint(task):
    return task.hierarchy, task.capability, task.operation_id


def _field(port, key):
    if port is None:
        return None, None
    ids = [v.id for v in port.values if v.var == key]
    prop = port.json_schema.get("properties", {}).get(key, {})
    if len(ids) > 1 or not isinstance(prop, dict):
        raise ValueError(f"Ambiguous {key} on the Raman connection.")
    return (ids[0] if ids else None), prop.get("default")


def _bind(port, kind, key, value_id, default=None):
    """Keep all existing unrelated mappings, including renderer output fields."""
    schema = port.json_schema if port else {"type": "object"}
    # Earlier Calibration blocks had no request payload.
    if schema.get("type") in (None, "null"):
        schema["type"] = "object"
    prop = {"type": "string"}
    if default is not None:
        prop["default"] = default
    schema.setdefault("properties", {})[key] = prop
    values = [v for v in port.values if v.var != key] if port else []
    values.append(Value(id=value_id, var=key))
    return kind(schema=schema, values=values)


def _connect(parent, target, key, sources):
    """INTERSECT resolves matching value UUIDs from this run's output."""
    incoming, manual = _field(target.input, key)
    outgoing, _ = _field(parent.output, key)
    if manual or (sources[incoming] and incoming != outgoing) or sources[outgoing] > 1:
        raise ValueError(f"Clear {key} and competing mappings on {target.operation_id} before connecting.")
    # Reuse an existing output for fan-out. Never supply a saved ID as a fallback.
    value = outgoing or uuid4()
    parent.output = _bind(parent.output, Output, key, value)
    target.input = _bind(target.input, Input, key, value)


def _require_unset(task, key, sources):
    current, manual = _field(task.input, key)
    if manual or sources[current]:
        raise ValueError(f"Clear {key} on {task.operation_id}. Only a connected step can supply it.")


def _link_transfer(measurement, transfer, sources):
    # Advertise the upload only on the acquisition immediately before it.
    link = uuid4().hex
    for task in (measurement, transfer):
        current, _ = _field(task.input, "focus_id")
        if sources[current]:
            raise ValueError("Remove the focus_id mapping. The connection supplies it.")
        task.input = _bind(task.input, Input, "focus_id", uuid4(), link)


def bind_campaign(campaign):
    # Scope changes to the submitted run. The saved editor document is untouched.
    run = campaign.model_copy(deep=True)
    tasks = [task for group in run.task_groups for task in group.tasks]
    sources = Counter(v.id for port in [*run.inputs, *(t.output for t in tasks)]
                      if port for v in port.values)
    for group in run.task_groups:
        by_id = {t.id: t for t in group.tasks}
        endpoints = {_endpoint(t) for t in group.tasks}
        # The editor may serialize tasks in any order. Identify silicon
        # calibrations consuming a completed search before binding any values.
        focus_refs = {}
        for cal in group.tasks:
            if _endpoint(cal) != CALIBRATION:
                continue
            parents = [by_id[d] for d in cal.task_dependencies if d in by_id
                       and _endpoint(by_id[d]) in MEASUREMENTS | {CALIBRATION}]
            if not parents:
                _require_unset(cal, "session_id", sources)
                continue
            if len(parents) != 1 or _endpoint(parents[0]) != FOCUS:
                raise ValueError("Connect one Auto Focus to Calibration to reuse its silicon repeat.")
            focus_refs[cal.id] = parents[0].id
        paired = set()
        for target in group.tasks:
            endpoint = _endpoint(target)
            dependencies = [by_id[d] for d in target.task_dependencies if d in by_id]
            if endpoint == CALIBRATION:
                if target.id not in focus_refs:
                    continue
                parents = [by_id[focus_refs[target.id]]]
            elif endpoint == FOCUS:
                parents = [t for t in dependencies if _endpoint(t) == CALIBRATION]
                if not parents and (CALIBRATION not in endpoints or target.id in focus_refs.values()):
                    _require_unset(target, "calibration_id", sources)
                    continue
                if len(parents) != 1 or parents[0].id in focus_refs or target.id in focus_refs.values():
                    raise ValueError("Connect Calibration directly before or after Auto Focus.")
                _connect(parents[0], target, "calibration_id", sources)
                continue
            elif endpoint in SCANS:
                parents = [t for t in dependencies if _endpoint(t) in MEASUREMENTS | {CALIBRATION}]
                if not parents and not endpoints & {FOCUS, CALIBRATION}:
                    # A standalone scan holds the current height. Never fall back
                    # to this mode for a broken Auto Focus or Calibration edge.
                    _require_unset(target, "session_id", sources)
                    _require_unset(target, "calibration_id", sources)
                    continue
                if len(parents) != 1 or (parents[0].id not in focus_refs and _endpoint(parents[0]) != FOCUS):
                    raise ValueError("Connect one Auto Focus to the scan, directly or through Calibration.")
                if parents[0].id in focus_refs:
                    _connect(parents[0], target, "calibration_id", sources)
                else:
                    _require_unset(target, "calibration_id", sources)
            elif endpoint == TRANSFER or endpoint in MODELS:
                if endpoint == TRANSFER and any(_endpoint(t) == CALIBRATION for t in dependencies):
                    raise ValueError("Connect Globus Transfer after the final measurement, not Calibration.")
                parents = [t for t in dependencies if _endpoint(t) in MEASUREMENTS
                           or (endpoint in MODELS and _endpoint(t) == TRANSFER)]
                if not parents:
                    incoming, session = _field(target.input, "session_id")
                    if not session and not sources[incoming]:
                        if endpoint in MODELS:
                            raise ValueError("Machine Learning needs a session ID or a direct measurement or transfer connection.")
                        # A disconnected picker must not interrupt the instrument dialog.
                        if endpoints & (MEASUREMENTS | {CALIBRATION}):
                            target.input = _bind(target.input, Input, "focus_id", uuid4(), "unlinked")
                    continue
                if len(parents) != 1:
                    raise ValueError(f"Connect exactly one source to {target.operation_id}.")
            else:
                continue
            parent = parents[0]
            if endpoint not in MODELS:
                if parent.id in paired:
                    raise ValueError("Keep a single acquisition path and connect Globus Transfer after the final measurement.")
                paired.add(parent.id)
            _connect(parent, target, "session_id", sources)
            if endpoint == TRANSFER:
                _link_transfer(parent, target, sources)
    return run


class RamanOrchestrator(CampaignOrchestrator):
    def submit_campaign(self, campaign):
        return super().submit_campaign(bind_campaign(campaign))


if __name__ == "__main__":
    from intersect_orchestrator.__main__ import main
    from intersect_orchestrator.app.core.environment import settings

    if not settings.PRODUCTION or settings.SERVER_WORKERS != 1:
        raise RuntimeError("Raman requires one production worker for the in-memory campaign state.")
    # In v0.1.4 the ASGI lifespan creates the orchestrator from this module attribute.
    from intersect_orchestrator.app import main as server
    server.CampaignOrchestrator = RamanOrchestrator
    main()
