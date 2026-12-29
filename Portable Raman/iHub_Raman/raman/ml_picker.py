"""iHub scan names and completion fingerprints. Never read spectra here."""
from collections import Counter
from hashlib import sha256
import json
import os

from . import ml_pure as pure
from .session_names import valid_session
from .transfer import _link, _regular, TransferError


def _completion_hash(child):
    try:
        if os.path.lexists(child / "incomplete.json"):
            return None
        _regular(child / "dark.json")
        marker = child / "completion.json"
        _regular(marker)
        raw = marker.read_bytes()
        data = json.loads(raw)
        if (data.get("status") not in ("COMPLETED", "DATASET") or data.get("simulated") is not False
                or data.get("session_id") != child.name):
            return None
        for run in data.get("acquisitions", [data]):
            plan = run.get("plan") or {}
            if (run.get("laser", plan.get("power")) != "HIGH"
                    or plan.get("integration_ms", run.get("integration_ms", 300)) != 300
                    or run.get("calibration") is None):
                return None
        return sha256(raw).hexdigest()
    except (TransferError, OSError, ValueError, TypeError, AttributeError):
        return None


def catalog(root):
    """Advertise only unambiguous completed scan names on the local Raman broker."""
    seen, candidates = Counter(), []
    for source, parent in pure.scan_parents(root):
        for child in parent.iterdir():
            if not valid_session(child.name):
                continue
            seen[child.name.casefold()] += 1
            try:
                if not _link(child) and child.is_dir():
                    digest = _completion_hash(child)
                    if digest:
                        candidates.append((-child.stat().st_mtime, child.name, source, digest))
            except OSError:
                continue  # The scan may have been moved while we read the directory.
    result = {"sessions": [], "database": [], "completion_sha256": {}}
    for _, name, source, digest in sorted(candidates):
        if seen[name.casefold()] == 1:
            # Existing iHub clients match Browse and List against these two arrays.
            # Keep analysis-only folders out of the training database group.
            result["database" if source == "Data_Base" else "sessions"].append(name)
            if source == "Test_Data":
                result.setdefault("test_data", []).append(name)
            result["completion_sha256"][name] = digest
    return result
