"""Optional paired readout of one completed local session, without acquiring data."""
import argparse
import csv
from pathlib import Path
import re

from raman import machine_learning as ml

ROOT = Path(__file__).resolve().parents[1]


def compare(session_id, sample_id, substrate_id):
    data = ml.read_frames(ROOT / "sessions", session_id, v2=True)
    results = [ml.predict(model, ROOT / "sessions", session_id) for model in ("pca_svm", "pca_svm_v2")]
    folder = ROOT / "Machine_Learning" / "comparisons"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (session_id + ".csv")
    with path.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["session_id", "started_utc", "sample_id", "substrate_id", "point",
                         "x_mm", "y_mm", "z_mm", "power", "integration_ms", "axis_offset_cm_1",
                         "model", "threshold", *ml.TARGETS, "candidates", "reason"])
        for info in data["metadata"]:
            pos = info["position_mm"] or {}
            for result in results:
                row = result["points"][info["xy_index"] - 1]
                writer.writerow([session_id, data["started_utc"], sample_id, substrate_id, row["point"],
                                 *(pos.get(axis) for axis in "XYZ"), info["power"], info["integration_ms"],
                                 data["calibration_offset"], result["model"],
                                 ml.THRESHOLD if result["model"] == "pca_svm" else ml.V2_THRESHOLD,
                                 *(row["scores"] or [None]*3), "+".join(row["candidates"]), row["reason"]])
    return path


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("session_id")
    cli.add_argument("--sample-id", required=True)
    cli.add_argument("--substrate-id", required=True)
    args = cli.parse_args()
    for value in (args.sample_id, args.substrate_id):
        if not re.fullmatch(r"\w[\w.-]{0,79}", value):
            cli.error("Use letters, digits, underscores, hyphens or dots. Start with a letter or digit.")
    print(compare(args.session_id, args.sample_id, args.substrate_id))
