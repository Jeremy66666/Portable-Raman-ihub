"""Build the read-only iHub pilot from current Raman metadata."""
from pathlib import Path
import json
from make_ml_workflow import document, BROKER_ID, local_session
from raman.capabilities import WORKFLOW

NAME = "06 Raman Paper Trial"
DESCRIPTION = ("One held-out R6G + MB grid (03). Raw pure votes, a separate shared mixture "
               "screen, existing controls and the Liu CNN pilot. No training or device actions.")


def paper_campaign(metadata):
    result = document(BROKER_ID, metadata, analysis=True)
    result.update(name=NAME,description=DESCRIPTION)
    group, = result["task_groups"]
    tasks = group["tasks"]
    allowed = [k for k in WORKFLOW if k != "train_models"]
    if (len(tasks) != 9 or [t["operation_id"] for t in tasks if t["hierarchy"]=="capability"] != allowed
            or not all(t["capability"] == "Machine_Learning" or t["operation_id"] == "text-renderer"
                       for t in tasks)):
        raise ValueError("Unexpected 06 node layout.")
    tasks[0]["manual_input_values"] = {"session_id":"@paper03"}
    tasks[-1]["manual_input_values"]["__visualization_name"] = "Existing baselines and paper trial"
    return result


if __name__ == "__main__":
    with local_session() as hub:
        data = paper_campaign(hub.capabilities()["Machine_Learning"])
    target = Path(__file__).resolve().parent/"portable_Raman_campaigns"/(NAME + ".icmp")
    body = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
    with target.open("xb") as stream:
        stream.write(body)
    import hashlib
    print(data["name"], data["id"], hashlib.sha256(body).hexdigest())

