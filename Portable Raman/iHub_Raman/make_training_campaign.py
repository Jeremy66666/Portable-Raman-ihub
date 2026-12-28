"""Export a linear Raman ML training campaign without embedding scan lists or weights."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from bind_campaigns import _campaign, _id, _service
from raman.capabilities import TRAINING_STEPS
from raman.hub_health import BROKER_ID, local_session

TITLE = "07 Raman Training Pipeline"


def document(broker, metadata):
    metadata = deepcopy(metadata)
    spec = metadata["endpoints_schema"]
    if (metadata["name"] != "Machine_Learning" or str(metadata["broker_id"]) != str(broker)
            or metadata.get("lifecycle_error") or not set(TRAINING_STEPS) <= spec["endpoints"].keys()):
        raise ValueError("Check the current Raman ML training service.")
    spec.pop("x-raman-folders", None)
    doc = _campaign(str(broker), metadata, TRAINING_STEPS[-1], title=TITLE, description=(
        "Review replays the V2.2 training record without fitting. Set mode on training_data to Retrain "
        "only for a separate candidate. All three classifiers use the same spectra. The edges order the "
        "steps and pass the run identifier. No acquisition, upload or model replacement."))
    group, = doc["task_groups"]
    tasks = group["tasks"]
    tasks[-1]["manual_input_values"]["__visualization_name"] = "V2.2 training results"
    for operation in reversed(TRAINING_STEPS[:-1]):
        previous = _service(metadata, operation)
        current = tasks[0]
        current["task_dependencies"] = [previous["id"]]
        tasks.insert(0, previous)
        group["ui_edges"].insert(0, {
            "id": _id(), "source": previous["id"], "target": current["id"],
            "sourceHandle": "output-right", "targetHandle": "input-left",
            "data": {"horizontalDirection": "right", "data_mapping": [
                {"source_parameter": "training_id", "target_parameter": "training_id"}]},
        })
    tasks[0]["manual_input_values"] = {"mode": "Review"}
    for index, task in enumerate(tasks):
        task["ui_position"] = {"x": 60 + index * 460, "y": 120}
    return doc


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    with local_session() as hub:
        if hub.broker() != "connected":
            raise RuntimeError("Check Portable Raman Broker.")
        data = document(str(BROKER_ID), hub.capabilities()["Machine_Learning"])
    with (args.out / (TITLE + ".icmp")).open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
