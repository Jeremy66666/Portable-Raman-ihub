"""Generate independent V2 preprocessing exports in the ML environment."""
from pathlib import Path
import json
import sys
from collections import Counter

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raman import ml_preprocess as processing


def export(payload, folder):
    records, curves = processing.process(payload, folder)
    grid = processing.v2.GRID.tolist()
    n = len(records)
    passed = sum(r["status"] == "PASS" for r in records)
    valid = sum(c is not None for c in curves)
    source = payload.get("dark_source_session_id")
    dark = f"Auto Focus {source}" if source else "this session"
    shift = payload["calibration_offset"]
    status = "calibrated" if payload["calibrated"] else "factory"
    message = [payload["session_id"], f"Dark from {dark} | {payload['dark_integration_ms']:g} ms",
               f"{status} axis {shift:+.3f} cm^-1 | 330-3200 cm^-1",
               f"{valid}/{n} processed | {passed}/{n} passed V2 QC"]
    issues = Counter()
    for row in records:
        reason = row["reason"]
        if reason:
            issues[reason.partition(" (")[0]] += 1
    message.extend(f"{count} rejected: {reason}" for reason, count in issues.items())
    bins = [r["peak_cm_1"] for r in records if r["peak_cm_1"] is not None]
    if bins:
        message.append(f"Strongest bins {min(bins):.2f} to {max(bins):.2f} cm^-1")
    message.append("Preview: point 1 | " + records[0]["status"] if curves[0] else
                   "Point 1 failed preprocessing. Only raw counts are available.")
    # Local HTML includes every point. The iHub message carries just the first pair.
    data = dict(session=payload["session_id"], offset=shift, axis_status=status,
                dark_source=source, dark_utc=payload.get("dark_utc"), dark_laser=payload.get("dark_laser_record"),
                axis=payload["shift_cm_1"], grid=grid, dark=payload["dark"], raw=payload["points"],
                qc=records, processed=valid, accepted=passed, curves=curves)
    template = Path(__file__).with_name("preprocess_view.html").read_text(encoding="utf-8")
    if template.count("%%REPORT_DATA%%") != 1:
        raise ValueError("Invalid report template.")
    serialized = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    with (folder / "report.html").open("x", encoding="utf-8", newline="\n") as file:
        file.write(template.replace("%%REPORT_DATA%%", serialized))
    return dict(message="\n".join(message), point_count=n, accepted=passed, rejected=n-passed,
                raw_shift=payload["shift_cm_1"], raw_counts=payload["points"][0],
                aligned_shift=grid if curves[0] else [], normalized=curves[0]["normalized"] if curves[0] else [])


if __name__ == "__main__":
    print(json.dumps(export(json.load(sys.stdin), Path(sys.argv[1])), allow_nan=False))
