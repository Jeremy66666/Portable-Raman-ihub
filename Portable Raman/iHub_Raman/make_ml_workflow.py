"""Create the two-branch Raman workflow for the dedicated iHub project."""
from copy import deepcopy
import json
from pathlib import Path

from bind_campaigns import _campaign, _id, _service
from raman.capabilities import WORKFLOW
from raman.hub_health import BROKER_ID, local_session

TITLE = "04 Raman Training Pipeline"
ANALYSIS_TITLE = "05 Raman Analysis and Baselines"


def document(broker, metadata, *, analysis=False, multilabel=False):
    """Keep the original template for the separate paper and legacy workflows."""
    metadata = deepcopy(metadata)
    spec = metadata["endpoints_schema"]
    if (metadata["name"] != "Machine_Learning" or str(metadata["broker_id"]) != str(broker)
            or metadata.get("lifecycle_error") or not set(WORKFLOW) <= spec["endpoints"].keys()):
        raise ValueError("Update the Raman Machine Learning service first.")
    spec.pop("x-raman-folders", None)
    desc = ("Blank folders review the 15 training grids. Select up to three scans to run inference. "
            "Retrain applies advanced options only to new V2.2 candidates. Baselines keep the original split. "
            "Each row collects three independent predictions in its Text panel.")
    if analysis:
        desc = ("@mix5 runs the five saved 0.5 mM + 0.5 mM grids. Or select one to three scans. "
                "Shared mixture screen, raw pure votes and pure-only baselines. No training.")
    if multilabel:
        from raman.ml_scan_report import MIX_SCANS
        schemas = spec.get("components", {}).get("schemas", {})
        properties = schemas.get("DataRequest", {}).get("properties", {})
        if not analysis or "Multi-label" not in properties.get("analysis_mode", {}).get("enum", ()):
            raise ValueError("05 requires the multi-label analysis endpoint.")
        desc = ("Compare three independent R6G and MB detectors with the original single-label "
                "baselines on the same spectra. Select 1-3 High 300 ms scans or enter @mix5. "
                "Keep Multi-label for V3.0. Baseline votes cannot identify mixtures. No training.")
    doc = _campaign(str(broker), metadata, WORKFLOW[0],
                    title=ANALYSIS_TITLE if analysis else TITLE, description=desc)
    group, = doc["task_groups"]
    tasks, edges = group["tasks"], group["ui_edges"]
    tasks.clear()
    edges.clear()

    spacing = 568 if multilabel else 468

    def add(op, col, y, upstream=None):
        node = _service(metadata, op)
        node["ui_position"] = {"x": 48 + col * spacing, "y": y}
        if upstream:
            node["task_dependencies"] = [upstream["id"]]
            edges.append({"id": _id(), "source": upstream["id"], "target": node["id"],
                          "sourceHandle": "output-right", "targetHandle": "input-left",
                          "data": {"horizontalDirection": "right", "data_mapping": [
                              {"source_parameter": "data_id", "target_parameter": "data_id"}]}})
        tasks.append(node)
        return node

    def add_panel(parent, title, x, y):
        view = _campaign(str(broker), metadata, parent["operation_id"], title=TITLE, description=desc)["task_groups"][0]
        text, edge = view["tasks"][1], view["ui_edges"][0]
        text["ui_position"] = {"x": x, "y": y}
        text["task_dependencies"] = [parent["id"]]
        values = text["manual_input_values"]
        values["__visualization_name"] = title
        values["__visualization_config"]["input_mappings"]["text"]["sourceNodeId"] = parent["id"]
        edge["source"] = parent["id"]
        tasks.append(text)
        edges.append(edge)

    source = add("input_data", 0, 580 if multilabel else 290)
    source["manual_input_values"] = {"session_id": "@mix5" if analysis else ""}
    if multilabel:
        source["manual_input_values"] = {"session_id": MIX_SCANS[2], "analysis_mode": "Multi-label"}
    fit = source
    if not analysis:
        fit = add("train_models", 1, 290, source)
        fit["manual_input_values"] = {"mode": "Review"}
    start = 1 if analysis else 2
    top = "Mixture and pure votes" if analysis else "V2.2 results"
    previous_lane = None
    labels = ("PCA-SVM | Analysis", "CNN | Analysis", "Transformer | Analysis")
    controls = "Original baselines | Single-label" if multilabel else "Baseline results"
    for is_analysis, ops, y, title in (
            (True, WORKFLOW[2:5], 555 if multilabel else 56, top),
            (False, WORKFLOW[5:], 1082 if multilabel else 524, controls)):
        parent = fit
        for col, op in enumerate(ops, start):
            parent = add(op, col, y, parent)
            if col == start and previous_lane is not None:
                # The local orchestrator shares one AMQP channel. Serialize replies
                # without mapping any classifier predictions into the other lane.
                parent["task_dependencies"].append(previous_lane["id"])
                edges.append({"id": _id(), "source": previous_lane["id"], "target": parent["id"],
                              "sourceHandle": "output-right", "targetHandle": "input-left",
                              "data": {"horizontalDirection": "right", "isDependencyEdge": True,
                                       "data_mapping": []}})
            if multilabel and is_analysis:
                # Each V3 endpoint returns only its own model's results.
                add_panel(parent, labels[col - start], parent["ui_position"]["x"] + 100, 28)
        previous_lane = parent
        if not multilabel or not is_analysis:
            # The final baseline message contains the votes of all three controls.
            add_panel(parent, title, 48 + (start + 3) * spacing, y)
    return doc


if __name__ == "__main__":
    with local_session() as hub:
        meta = hub.capabilities()["Machine_Learning"]
    for analysis, title in ((False, TITLE), (True, ANALYSIS_TITLE)):
        data = document(BROKER_ID, meta, analysis=analysis, multilabel=analysis)
        with Path(title + ".icmp").open("x", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
