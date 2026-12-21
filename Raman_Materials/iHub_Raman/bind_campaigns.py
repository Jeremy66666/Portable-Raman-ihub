"""Build four local iHub Campaign Builder documents from one exported .icmp."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from copy import deepcopy
from pathlib import Path


CAPABILITY = "Portable_Raman"
OPERATIONS = {
    "get_status": ("01 Raman Status", "Check instrument status, scan progress and Globus transfer results."),
    "simulate": ("02 Raman Simulation",
                 "Simulate autofocus and data acquisition without moving the stage or uploading data to Globus."),
    "start_scan": ("03 Raman Start Scan",
                   "Start a live scan. Approve the scan on the instrument computer and enter the one-time "
                   "code in the run_code field under Custom. Set Campaign iterations to 1. "
                   "Use Raman Status to check scan progress and transfer results."),
    "stop_scan": ("04 Raman Stop Scan",
                  "Request a stop for the current scan. At the instrument, check stage motion and laser status. "
                  "Use the hardware emergency stop in an emergency."),
}


def _id():
    return str(uuid.uuid4())


def _validate(broker, metadata):
    if type(broker) not in (str, int) or not str(broker).strip():
        raise ValueError("Choose a connected INTERSECT instance in Campaign Builder and export again.")
    if (not isinstance(metadata, dict) or metadata.get("name") != CAPABILITY
            or type(metadata.get("service_id")) is not int):
        raise ValueError("Portable_Raman registration details are missing. Add the service node again.")
    bound = metadata.get("broker_id")
    if bound is not None and str(bound) != str(broker):
        raise ValueError("The service node belongs to a different INTERSECT instance.")
    schema = metadata.get("endpoints_schema")
    endpoints = schema.get("endpoints") if isinstance(schema, dict) else None
    for method in OPERATIONS:
        if not isinstance(endpoints, dict) or not isinstance(endpoints.get(method), dict):
            raise ValueError(f"Portable_Raman lacks the {method} endpoint. "
                             "Check the service version on the instrument computer.")


def site_binding(document):
    """Read only broker selection and registered service metadata from a seed."""
    if not isinstance(document, dict) or not isinstance(document.get("task_groups"), list):
        raise ValueError("Export an .icmp file from iHub Campaign Builder.")
    nodes = []
    for group in document["task_groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("tasks"), list):
            raise ValueError("The campaign contains an invalid task group.")
        for task in group["tasks"]:
            if isinstance(task, dict) and task.get("capability") == CAPABILITY and task.get("operation_id"):
                nodes.append(task)
    if len(nodes) != 1:
        raise ValueError("Export a campaign with one Portable_Raman service node. We recommend get_status.")
    broker = document.get("selected_broker_id")
    metadata = nodes[0].get("capability_metadata")
    _validate(broker, metadata)
    return broker, metadata


def _campaign(broker, metadata, operation):
    title, description = OPERATIONS[operation]
    action, renderer = _id(), _id()
    service = {
        "id": action, "hierarchy": "capability", "capability": CAPABILITY,
        "operation_id": operation, "task_dependencies": [],
        "event_name": None, "input": None, "output": None, "task_objectives": None,
        "ui_position": {"x": 60, "y": 120},
        "capability_metadata": deepcopy(metadata),
        "endpoint_channel": deepcopy(metadata["endpoints_schema"]["endpoints"][operation]),
    }
    if operation == "start_scan":
        # Always blank, even if someone exported a previously armed start node.
        service["manual_input_values"] = {"run_code": ""}
    text = {
        "id": renderer, "hierarchy": "renderer", "capability": "Renderer",
        "operation_id": "text-renderer", "task_dependencies": [action],
        "event_name": None, "input": None, "output": None, "task_objectives": None,
        "ui_position": {"x": 550, "y": 120},
        "manual_input_values": {
            "__visualization_name": "Raman response",
            "__visualization_config": {"input_mappings": {"text": {
                "sourceNodeId": action, "sourcePath": "message",
            }}},
        },
    }
    edge = {
        "id": _id(), "source": action, "target": renderer,
        "sourceHandle": "output-right", "targetHandle": "input-left",
        "data": {"horizontalDirection": "right",
                 "data_mapping": [{"source_parameter": "message", "target_parameter": "text"}]},
    }
    group = {"id": _id(), "tasks": [service, text], "group_dependencies": [],
             "objectives": [], "ui_edges": [edge]}
    return {"id": _id(), "run_id": _id(), "name": title, "user": "system",
            "description": description, "selected_broker_id": broker, "task_groups": [group],
            "objectives": None, "inputs": [], "outputs": []}


def documents(broker, metadata):
    """Return independent Campaign Builder documents without file or network I/O."""
    _validate(broker, metadata)
    return [_campaign(broker, metadata, operation) for operation in OPERATIONS]


def write_campaigns(broker, metadata, output_parent):
    """Render into a new subdirectory. Never overwrite an earlier binding."""
    files = {doc["name"] + ".icmp": json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
             for doc in documents(broker, metadata)}
    output = Path(tempfile.mkdtemp(prefix="Raman_iHub_Campaigns-", dir=Path(output_parent).resolve()))
    for name, data in files.items():
        (output / name).write_text(data, encoding="utf-8")
    return output


def bind(seed_path, output_parent=None):
    seed = Path(seed_path)
    if seed.suffix.lower() != ".icmp" or not seed.is_file():
        raise ValueError("Select an .icmp file exported from iHub.")
    broker, metadata = site_binding(json.loads(seed.read_text(encoding="utf-8-sig")))
    return write_campaigns(broker, metadata, output_parent or seed.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", nargs="?", help="Exported Portable_Raman .icmp")
    parser.add_argument("--output-parent", type=Path, help="Existing parent folder for the new documents")
    args = parser.parse_args()
    try:
        path = args.seed or input("Paste the path to the .icmp file containing the Portable_Raman node "
                                  "and press Enter to generate the campaigns.\n")
        folder = bind(path.strip().strip('"'), args.output_parent)
    except (OSError, ValueError, EOFError) as exc:
        print(f"Could not generate campaigns. {exc}", file=sys.stderr)
        return 1
    print(f"Created four campaigns in {folder}\n"
          "Upload all four .icmp files to Project Files in the same iHub project. Try 01 and 02 first.\n"
          "Campaign 03 requests a live scan. Enter the one-time code from the instrument computer "
          "in the run_code field under Custom. Set Campaign iterations to 1.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
