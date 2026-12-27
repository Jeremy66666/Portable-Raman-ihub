"""Build local iHub Campaign Builder documents from one exported .icmp."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from copy import deepcopy
from pathlib import Path

# 04_Bind_Campaigns.cmd runs Python with -I, which excludes the script directory.
if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from raman.capabilities import CAPABILITIES as REGISTERED


# The four existing acquisition templates still accept the same two-node seed.
CAPABILITIES = {name: REGISTERED[name] for name in ("Portable_Raman", "Globus_Transfer")}
OWNER = {method: name for name, methods in CAPABILITIES.items() for method in methods}
SCANS = {
    "line_scan": ("04 Calibration Auto Focus Line Scan and Transfer", "X or Y line with adjustable point count"),
    "grid_scan": ("05 Calibration Auto Focus Grid Scan and Transfer", "grid with adjustable X and Y point counts"),
}
OPERATIONS = {
    "open_controller": ("00 Open Raman Controller",
                        "Show the Raman Controller on the instrument PC. This does not open USB devices, "
                        "start a scan, move a stage or change laser power. Run once per request."),
    "auto_focus": ("01 Auto Focus",
                   "Review and start Auto Focus on the instrument PC. Wait for the confirmed focus and local save."),
    "globus_transfer": ("02 Globus Transfer",
                        "Leave session_id blank to choose a measurement on the instrument PC. "
                        "Enter an exact completed session ID to transfer that folder to VT ARC and wait for verification. "
                        "Only SUCCEEDED confirms delivery."),
}


def _id():
    return str(uuid.uuid4())


def _validate(broker, metadata):
    if type(broker) not in (str, int) or not str(broker).strip():
        raise ValueError("Choose a connected INTERSECT instance in Campaign Builder and export again.")
    if not isinstance(metadata, dict) or metadata.keys() != CAPABILITIES.keys():
        raise ValueError("Export one Portable_Raman node and one Globus_Transfer node together.")
    services = set()
    for name, methods in CAPABILITIES.items():
        row = metadata[name]
        if (not isinstance(row, dict) or row.get("name") != name
                or type(row.get("service_id")) is not int or row["service_id"] <= 0):
            raise ValueError(f"{name} registration details are missing. Add the node again.")
        if str(row.get("broker_id")) != str(broker):
            raise ValueError(f"{name} does not match the selected INTERSECT instance.")
        services.add(row["service_id"])
        schema = row.get("endpoints_schema")
        endpoints = schema.get("endpoints") if isinstance(schema, dict) else None
        if not isinstance(endpoints, dict):
            raise ValueError(f"{name} is missing endpoint metadata.")
        if endpoints.keys() - methods:
            raise ValueError(f"{name} has outdated endpoints. Add a fresh node and export again.")
        # Older exports support 00–03 only. Never invent a missing endpoint.
        for method in (methods & OPERATIONS.keys()) | endpoints.keys():
            if not isinstance(endpoints.get(method), dict):
                raise ValueError(f"{name} lacks the {method} endpoint. Check the station version.")
    if len(services) != len(CAPABILITIES):
        raise ValueError("Use portable-raman and raman-globus-transfer on the same Raman broker.")


def site_binding(document):
    """Read only broker selection and registered service metadata from a seed."""
    if not isinstance(document, dict) or not isinstance(document.get("task_groups"), list):
        raise ValueError("Export an .icmp file from iHub Campaign Builder.")
    metadata = {}
    for group in document["task_groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("tasks"), list):
            raise ValueError("The campaign contains an invalid task group.")
        for task in group["tasks"]:
            name = task.get("capability") if isinstance(task, dict) else None
            if not isinstance(name, str) or name not in CAPABILITIES:
                continue
            if name in metadata:
                raise ValueError(f"Export only one {name} node.")
            operation = task.get("operation_id")
            if not isinstance(operation, str) or operation not in CAPABILITIES[name]:
                raise ValueError(f"Unknown operation for {name}. Add a fresh node and export again.")
            metadata[name] = task.get("capability_metadata")
    broker = document.get("selected_broker_id")
    _validate(broker, metadata)
    return broker, metadata


def _service(metadata, operation):
    service = {
        "id": _id(), "hierarchy": "capability", "capability": metadata["name"],
        "operation_id": operation, "task_dependencies": [],
        "event_name": None, "input": None, "output": None, "task_objectives": None,
        "ui_position": {"x": 60, "y": 120},
        "capability_metadata": deepcopy(metadata),
        "endpoint_channel": deepcopy(metadata["endpoints_schema"]["endpoints"][operation]),
    }
    if operation == "globus_transfer":
        service["manual_input_values"] = {"session_id": ""}
    return service


def _campaign(broker, metadata, operation, *, title=None, description=None):
    if title is None:
        title, description = OPERATIONS[operation]
    service = _service(metadata, operation)
    action, renderer = service["id"], _id()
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


def linked_campaign(broker, metadata, scan=None):
    """The orchestrator binds fresh IDs along the direct dependency edges."""
    doc = _campaign(broker, metadata["Globus_Transfer"], "globus_transfer")
    if scan is None:
        operations = ["auto_focus"]
        doc.update(name="03 Auto Focus and Transfer",
                   description="Approve Auto Focus on the instrument PC. After local saving, transfer the folder to VT ARC. "
                               "Text shows the confirmed Z, verified destination and Globus task ID on success.")
    else:
        operations = ["calibration", "auto_focus", scan]
        title, shape = SCANS[scan]
        doc.update(name=title, description="Review silicon calibration, then approve Auto Focus on the sample. "
                   f"Choose power, integration and spacing for the {shape} scan locally. After the scan is saved, "
                   "transfer its folder to VT ARC and show the transfer result.")
    group, = doc["task_groups"]
    tasks = group["tasks"]
    for op in reversed(operations):
        previous = _service(metadata["Portable_Raman"], op)
        target = tasks[0]
        target["task_dependencies"] = [previous["id"]]
        tasks.insert(0, previous)
        group["ui_edges"].insert(0, {
            "id": _id(), "source": previous["id"], "target": target["id"],
            "sourceHandle": "output-right", "targetHandle": "input-left",
            "data": {"horizontalDirection": "right", "isDependencyEdge": True, "data_mapping": []},
        })
    for index, task in enumerate(tasks):
        task["ui_position"]["x"] = 60 + index * (500 if scan else 450)
    return doc


def documents(broker, metadata):
    """Return independent Campaign Builder documents without file or network I/O."""
    _validate(broker, metadata)
    singles = [_campaign(broker, metadata[OWNER[operation]], operation) for operation in OPERATIONS]
    endpoints = metadata["Portable_Raman"]["endpoints_schema"]["endpoints"]
    scans = [linked_campaign(broker, metadata, op) for op in SCANS
             if "calibration" in endpoints and op in endpoints]
    return singles + [linked_campaign(broker, metadata)] + scans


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
    parser.add_argument("seed", nargs="?", help="Exported .icmp with Portable_Raman and Globus_Transfer")
    parser.add_argument("--output-parent", type=Path, help="Existing parent folder for the new documents")
    args = parser.parse_args()
    try:
        path = args.seed or input("Paste the path to an .icmp with one Portable_Raman node and one "
                                  "Globus_Transfer node, then press Enter.\n")
        folder = bind(path.strip().strip('"'), args.output_parent)
    except (OSError, ValueError, EOFError) as exc:
        print(f"Could not generate campaigns. {exc}", file=sys.stderr)
        return 1
    print(f"Created {len(list(folder.glob('*.icmp')))} campaigns in {folder}\n"
          "Upload the .icmp files to the same project. Run 00 for the controller, 01 for Auto Focus "
          "only, 02 for a saved folder or 03 for Auto Focus with transfer.")
    for name, shape in SCANS.values():
        if (folder / (name + ".icmp")).is_file():
            print(f"Run {name[:2]} for calibration, Auto Focus, a {shape} scan and transfer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
