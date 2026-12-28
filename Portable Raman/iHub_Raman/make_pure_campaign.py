"""Export only 06. Requires the current local Raman ML registration."""
import argparse
import json
from pathlib import Path

from bind_campaigns import _campaign
from raman.capabilities import PURE_COMPARE
from raman.hub_health import BROKER_ID, local_session

TITLE = "06 Raman Pure Model Comparison"


def document(broker, metadata):
    endpoints = metadata["endpoints_schema"]["endpoints"]
    if (metadata["name"] != "Machine_Learning" or str(metadata["broker_id"]) != str(broker)
            or not isinstance(endpoints.get(PURE_COMPARE), dict) or metadata.get("lifecycle_error")):
        raise ValueError("The current Raman pure model service must be online.")
    doc = _campaign(broker, metadata, PURE_COMPARE, title=TITLE,
                    description="Select or type 1-3 saved scan folders in Inputs. Choose the true samples for accuracy. "
                    "Use @reference for the three 01 training scans.")
    action, text = doc["task_groups"][0]["tasks"]
    action["capability_metadata"]["endpoints_schema"].pop("x-raman-folders", None)
    action["manual_input_values"] = {"session_id": ""}
    text["manual_input_values"]["__visualization_name"] = "PCA-SVM | CNN | Transformer"
    return doc


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    with local_session() as hub:
        if hub.broker() != "connected":
            raise RuntimeError("Check Portable Raman Broker.")
        data = document(str(BROKER_ID), hub.capabilities()["Machine_Learning"])
    with (args.out / (TITLE + ".icmp")).open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
