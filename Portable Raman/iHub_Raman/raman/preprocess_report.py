"""Read one completed session and publish new, local-only V2 spectral diagnostics."""
from pathlib import Path
import json
import subprocess
from uuid import uuid4

from .machine_learning import PYTHON, read_frames
from .session_names import AUTO_ID
from .transfer import _regular, TransferError


def _attach_reference(root, payload):
    # Keep the established model inputs unchanged. Only the report needs provenance.
    path = root / payload["session_id"] / "dark.json"
    _regular(path)
    reference = json.loads(path.read_bytes())
    source = reference.get("source_session_id")
    if source is not None and (not isinstance(source, str) or not AUTO_ID.fullmatch(source)):
        raise ValueError("Invalid dark reference source.")
    if (reference.get("counts") != payload["dark"] or reference.get("session_id") != payload["session_id"]
            or reference.get("simulated") is not False or reference.get("shift_cm_1") != payload["shift_cm_1"]):
        raise ValueError("Saved dark reference changed while reading.")
    instrument = reference.get("instrument", {})
    if reference.get("laser") not in (None, "OFF") or instrument.get("laser_enabled") is True:
        raise ValueError("Inconsistent dark reference. Check the saved laser state.")
    ms = reference.get("integration_ms")
    exposure = instrument.get("exposure_us")
    if type(exposure) in (int, float):
        if ms is not None and abs(ms - exposure / 1000) > 1e-5:
            raise ValueError("Dark exposure differs from the saved detector integration.")
        ms = exposure / 1000
    if ms is None or any(meta["integration_ms"] != ms for meta in payload["metadata"]):
        raise ValueError("No matching integration time for the dark reference.")
    payload.update(dark_source_session_id=source, dark_integration_ms=ms,
                   dark_laser_record=reference.get("laser"), dark_utc=reference.get("utc"))


def preprocess_spectra(root, session_id):
    """Only the server chooses the destination, one directory per completed report."""
    payload = read_frames(root, session_id, v2=True)
    try:
        _attach_reference(root, payload)
        parent = root.parent / "Machine_Learning" / "preprocessing"
        parent.mkdir(parents=True, exist_ok=True)
        dest = parent / (session_id + "_" + uuid4().hex[:10])
        working = dest.with_suffix(".partial")
        working.mkdir()
        worker = Path(__file__).with_name("preprocess_worker.py")
        proc = subprocess.run([str(PYTHON), "-I", "-B", "-X", "utf8", str(worker), str(working)],
                              input=json.dumps(payload, allow_nan=False).encode(), capture_output=True,
                              timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode:
            detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            raise ValueError("08 export failed. " + (detail[-1][:280] if detail else "Check the ML worker."))
        result = json.loads(proc.stdout)
        n = len(payload["points"])
        if (result["point_count"] != n or result["accepted"] + result["rejected"] != n
                or len(result["raw_shift"]) != len(result["raw_counts"])
                or len(result["raw_counts"]) != 2048
                or len(result["normalized"]) != len(result["aligned_shift"])
                or len(result["normalized"]) not in (0, 1436)):
            raise ValueError("Inconsistent 08 preview or QC counts.")
        for name in ("report.html", "qc.csv", "detector.csv", "aligned.csv"):
            _regular(working / name)
        working.rename(dest)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("08 export timed out. Check the local ML environment.") from exc
    except (OSError, KeyError, TransferError) as exc:
        raise ValueError(f"Cannot export 08 diagnostics. {exc}") from exc
    result.update(session_id=session_id, report_folder=str(dest))
    result["message"] += f"\nAll points and CSV files\n{dest}\\report.html"
    return result
