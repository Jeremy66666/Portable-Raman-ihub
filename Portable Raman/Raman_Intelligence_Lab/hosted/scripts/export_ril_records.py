"""Build a read-only Raman history snapshot from the six audited local records."""
import json
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parents[1]
LAB = HERE.parent
OUT = HERE / "private-export" / "records"
sys.path.insert(0, str(LAB))
import lab_data
import verify_replay


BLOCKED = re.compile(
    r"(?:[a-z]:[/\\]|\\\\|/Users/|/home/|/tmp/|[a-z]+://|@|\b(?:localhost|127\.0\.0\.1)\b"
    r"|\b(?:password|secret|hostname|access_token|api_key|serial_number|machine_id)\b)",
    re.I,
)


def check_strings(value):
    if isinstance(value, dict):
        for key, item in value.items():
            check_strings(key)
            check_strings(item)
    elif isinstance(value, list):
        for item in value:
            check_strings(item)
    elif isinstance(value, str) and BLOCKED.search(value):
        raise ValueError("Unexpected local identifier or secret field in record. Check before exporting.")


def snapshot():
    ref = json.loads(verify_replay.REF.read_bytes())
    ids = verify_replay.replay_ids(ref)
    audit = verify_replay.verify(ids, ref)
    # Keep the original, verified iHub audit timestamp in the snapshot.
    for key, value in audit.items():
        if key != "verified_at" and value != ref["audit"][key]:
            raise ValueError(f"Audit changed for {key}.")
    jobs = [json.loads((LAB / "runs" / f"{key}.json").read_bytes()) for key in ids]
    if len(jobs) != 6 or any(job["status"] != "completed" for job in jobs):
        raise ValueError("The saved review and five prediction batches are required.")
    history = lab_data.history()
    review = jobs[0]["result"]
    if history["selection"] != review["history"] or any(
        history[key] != review["report"][key] for key in ("validation", "holdout", "replay")
    ):
        raise ValueError("The saved training review does not match the deployed model reports.")
    sessions = {s["id"]: s["label"] for s in lab_data.catalog() if s["training"]}
    expected = {(session, n) for session in sessions for n in range(1, 401)}
    if len(sessions) != 15:
        raise ValueError("Expected 15 training scans.")
    for job in jobs[1:]:
        scans = {s["session"]: s["truth"] for s in job["result"]["scans"]}
        if len(scans) != 3 or scans != {
            s["session_id"]: s["truth"] for s in job["request"]["selections"]
        }:
            raise ValueError("Prediction batch has inconsistent scan labels.")
        for row in job["result"]["rows"]:
            session = row["session"]
            if sessions[session] != row["ground_truth"] or scans[session] != row["ground_truth"]:
                raise ValueError("Incorrect training label.")
            expected.remove((session, row["point"]))
    if expected:
        raise ValueError("Missing replay spectra.")
    summaries = sorted(
        [{k: v for k, v in job.items() if k != "result"} for job in jobs],
        key=lambda job: job["started"], reverse=True,
    )
    output = {"reference.json": ref, "history.json": history, "runs.json": summaries}
    output.update({f"{job['id']}.json": job for job in jobs})
    check_strings(output)
    return output


if __name__ == "__main__":
    data = snapshot()
    OUT.mkdir(exist_ok=True, parents=True)
    if OUT.resolve() != OUT or {p.name for p in OUT.iterdir()} - data.keys():
        raise ValueError("Use a dedicated records directory.")
    total = 0
    for name, payload in data.items():
        target = OUT / name
        if target.resolve() != target:
            raise ValueError("Cannot write redirected files.")
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
        total += target.write_bytes(encoded)
        if json.loads(target.read_bytes()) != payload:
            raise ValueError(f"JSON mismatch in {name}.")
    print(f"Verified {len(data)} records files, {total:,} bytes.")
