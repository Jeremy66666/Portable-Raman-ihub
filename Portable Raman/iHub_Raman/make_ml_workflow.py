"""Create the two-branch Raman workflow for the dedicated iHub project."""
from copy import deepcopy
import json
from pathlib import Path

from bind_campaigns import _campaign, _id, _service
from raman.capabilities import WORKFLOW
from raman.hub_health import BROKER_ID, local_session

TITLE = "07 Raman Training Pipeline"


def document(broker, metadata):
    metadata = deepcopy(metadata)
    spec = metadata["endpoints_schema"]
    if (metadata["name"] != "Machine_Learning" or str(metadata["broker_id"]) != str(broker)
            or metadata.get("lifecycle_error") or not set(WORKFLOW) <= spec["endpoints"].keys()):
        raise ValueError("Update the Raman Machine Learning service first.")
    spec.pop("x-raman-folders", None)
    desc = ("Blank folders review the 15 training grids. Select up to three scans to run inference. "
            "Retrain applies advanced options only to new V2.2 candidates. Baselines keep the original split. "
            "Each row collects three independent predictions in its Text panel.")
    doc = _campaign(str(broker), metadata, WORKFLOW[0], title=TITLE, description=desc)
    group, = doc["task_groups"]
    tasks, edges = group["tasks"], group["ui_edges"]
    tasks.clear()
    edges.clear()

    def add(op, col, y, upstream=None):
        node = _service(metadata, op)
        node["ui_position"] = {"x": 48 + col * 468, "y": y}
        if upstream:
            node["task_dependencies"] = [upstream["id"]]
            edges.append({"id": _id(), "source": upstream["id"], "target": node["id"],
                          "sourceHandle": "output-right", "targetHandle": "input-left",
                          "data": {"horizontalDirection": "right", "data_mapping": [
                              {"source_parameter": "data_id", "target_parameter": "data_id"}]}})
        tasks.append(node)
        return node

    source = add("input_data", 0, 290)
    source["manual_input_values"] = {"session_id": ""}
    fit = add("train_models", 1, 290, source)
    fit["manual_input_values"] = {"mode": "Review"}
    previous_lane = None
    for ops, y, title in ((WORKFLOW[2:5], 56, "V2.2 results"), (WORKFLOW[5:], 524, "Baseline results")):
        parent = fit
        for col, op in enumerate(ops, 2):
            parent = add(op, col, y, parent)
            if col == 2 and previous_lane is not None:
                # The local orchestrator shares one AMQP channel. Serialize replies
                # without mapping any classifier predictions into the other lane.
                parent["task_dependencies"].append(previous_lane["id"])
                edges.append({"id": _id(), "source": previous_lane["id"], "target": parent["id"],
                              "sourceHandle": "output-right", "targetHandle": "input-left",
                              "data": {"horizontalDirection": "right", "isDependencyEdge": True,
                                       "data_mapping": []}})
        previous_lane = parent
        view = _campaign(str(broker), metadata, ops[-1], title=TITLE, description=desc)["task_groups"][0]
        text, edge = view["tasks"][1], view["ui_edges"][0]
        text["ui_position"] = {"x": 48 + 5 * 468, "y": y}
        text["task_dependencies"] = [parent["id"]]
        values = text["manual_input_values"]
        values["__visualization_name"] = title
        values["__visualization_config"]["input_mappings"]["text"]["sourceNodeId"] = parent["id"]
        edge["source"] = parent["id"]
        tasks.append(text)
        edges.append(edge)
    return doc


if __name__ == "__main__":
    with local_session() as hub:
        data = document(BROKER_ID, hub.capabilities()["Machine_Learning"])
    with Path(TITLE + ".icmp").open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
