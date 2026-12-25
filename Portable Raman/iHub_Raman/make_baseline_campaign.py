"""Export a standalone read-only analysis Campaign from a live local ML registration."""
import argparse
import json
from pathlib import Path

from bind_campaigns import _campaign
from raman.capabilities import COMPARE
from raman.hub_health import BROKER_ID, local_session

TITLE = "06 Baseline vs V2"


def document(broker, metadata):
    endpoints = metadata["endpoints_schema"]["endpoints"]
    if (metadata["name"] != "Machine_Learning" or str(metadata["broker_id"]) != str(broker)
            or not isinstance(endpoints.get(COMPARE), dict) or metadata.get("lifecycle_error")):
        raise ValueError("Need the updated Machine_Learning registration for this Raman broker")
    # Use the same text mapping as a single acquisition without inserting any device node.
    doc = _campaign(broker, metadata, COMPARE, title=TITLE,
                    description="Enter one completed local session_id. Compare V2.1 with PCA-SVM, "
                                "DeepCNN and RamanFormer. Results stay on this PC.")
    action, renderer = doc["task_groups"][0]["tasks"]
    action["manual_input_values"] = {"session_id": ""}
    renderer["manual_input_values"]["__visualization_name"] = "Baseline vs V2"
    return doc


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    with local_session() as hub:
        hub.broker()
        data = document(str(BROKER_ID), hub.capabilities()["Machine_Learning"])
    with (args.out / (TITLE + ".icmp")).open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
