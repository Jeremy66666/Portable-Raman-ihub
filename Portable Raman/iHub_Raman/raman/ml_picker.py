"""Campaign 06 scan names and completion fingerprints. Never read spectra here."""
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
    parents = [root]
    db = root.parent / "Data_Base"
    if db.is_dir() and not _link(db):
        parents.extend(db / label for label in pure.LABELS)
    seen, candidates = Counter(), []
    for parent in parents:
        if not parent.is_dir() or _link(parent):
            continue
        for child in parent.iterdir():
            if not valid_session(child.name):
                continue
            seen[child.name.casefold()] += 1
            try:
                if not _link(child) and child.is_dir():
                    digest = _completion_hash(child)
                    if digest:
                        candidates.append((parent != root, -child.stat().st_mtime, child.name, digest))
            except OSError:
                continue  # The scan may have been moved while we read the directory.
    result = {"sessions": [], "database": [], "completion_sha256": {}}
    for stored, _, name, digest in sorted(candidates):
        if seen[name.casefold()] == 1:
            result["database" if stored else "sessions"].append(name)
            result["completion_sha256"][name] = digest
    return result
