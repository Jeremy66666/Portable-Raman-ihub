"""Upload one completed Raman acquisition using the Portable Raman Globus SDK.

Only allowlisted measurement files enter a single Globus task. The EBL watcher
owns subdirectories at the source, so transfer copies stay flat and the session
folder exists on ARC. Local receipts and instrument locks are never sent.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .pcl_globus import PclError, PclTransfer as _client, image_id
from .session_names import AUTO_ID, SESSION_ID, valid_session


DESTINATION = "/pcl_photonics/Portable-Raman/"
ARC = "8e804f3a-5bac-4b6d-9836-bcd5b9c133ec"
CONFIG = Path(__file__).resolve().parents[2] / "Portable_Raman_Config" / "globus.local.json"
STAGING = Path(r"D:\PCL\PCL_Data")
RECEIPT = "globus_folder_receipt.json"
_BUSY = threading.Lock()


class TransferError(RuntimeError):
    """A message safe to show to the operator."""


def _require(condition, message):
    if not condition:
        raise TransferError(message)


def _uuid(value):
    return str(uuid.UUID(str(value).strip()))


def _settings():
    # Only the verified Raman destination and public collection IDs are allowed.
    route = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    _require(route["destination_path"] == DESTINATION, "Check the configured Raman destination folder.")
    registration = Path("Globus Connect/client-id.txt")
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    path = local / registration
    if not path.is_file():
        path = Path.home() / "AppData/Local" / registration
    _require(path.is_file(), "Register Globus Connect Personal on this computer first.")
    source = _uuid(path.read_text(encoding="utf-8-sig"))
    _require(source == _uuid(route["source_collection"]) and source != ARC,
             "The local Globus collection differs from the one configured for Portable Raman.")
    _require(_uuid(route["destination_collection"]) == ARC, "Check the VT ARC Projects collection ID.")
    _require(STAGING.is_dir() and not _link(STAGING), f"Check the Globus staging folder at {STAGING}.")
    return source, image_id(route.get("pcl_image_id"))


def check():
    """Local registration and dependency check only. Never opens a browser."""
    result = dict(destination=DESTINATION, staging=str(STAGING), online_checked=False)
    try:
        import globus_sdk
        source, _ = _settings()
        return dict(result, ok=True, source_collection=source, sdk=globus_sdk.__version__,
                    message="Local settings match. Use Check Globus to verify PCL access.")
    except Exception as exc:
        return dict(result, ok=False, message=_error(exc))


def _error(exc):
    # Do not copy raw HTTP bodies, OAuth callback URLs or token errors to iHub.
    if isinstance(exc, (TransferError, PclError)):
        return str(exc)
    if isinstance(exc, ImportError):
        return "Globus SDK is missing. Start the app with the Portable Raman Python environment."
    if isinstance(exc, FileNotFoundError):
        if exc.filename:
            return f"Could not find {exc.filename}."
        return "A required file is missing. Check the Portable Raman settings and session files."
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "Check the format of the Portable Raman settings, scan files and Globus receipt."
    code = str(getattr(exc, "code", ""))
    kind = code if re.fullmatch(r"[A-Za-z.]{1,60}", code) else type(exc).__name__
    return (f"Globus could not finish the request ({kind}). Check the PCL CLI session, "
            f"Globus Connect Personal, read access to {STAGING} and write access to ARC. "
            "Then retry the same session.")


def _mapped(path):
    """Windows GCP maps D:/folder to /D/folder."""
    if os.name == "nt":
        _require(path.is_absolute() and len(path.drive) == 2,
                 "Use an absolute path on a local drive for the Globus staging folder.")
        return "/" + path.drive[0].upper() + "/" + "/".join(path.parts[1:])
    return path.as_posix()


def _stat(client, collection, path):
    return client.operation_stat(collection, path=path).data


def _directory(client, collection, path):
    info = _stat(client, collection, path)
    _require(info and info["type"] == "dir" and not info.get("link_target"),
             f"Globus cannot access {path}. Check folder permissions.")


def _destination(client):
    # Require the operator's existing collection directory. Never recreate an old route.
    _directory(client, ARC, DESTINATION.rstrip("/"))


def login():
    """Optional read-only network preflight. No files are created or sent."""
    try:
        with _BUSY:
            source, image = _settings()
            client = _client(image)
            _directory(client, source, _mapped(STAGING))
            _destination(client)
            return dict(ok=True, destination=DESTINATION, destination_exists=True,
                        message=f"PCL Globus login verified. Source and VT ARC {DESTINATION} are accessible.")
    except Exception as exc:
        raise TransferError(_error(exc)) from None


def _link(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0)
                                     & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _regular(path):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not _link(path)
             and info.st_size > 0, f"Check {path.name}. Uploads require nonempty, regular files without links.")
    return info.st_size, info.st_mtime_ns, info.st_ino


def _scan_light(session, data):
    """Validate the whole XY interval once, including the separate OFF record."""
    from .focus_light import verified_interval
    from .spectrometer import Power

    path = session / "illumination.json"
    _require("illumination" in data and os.path.lexists(path), "Missing scan illumination record.")
    _regular(path)
    plan, light = data["plan"], data["illumination"]
    _require(isinstance(light, dict) and light == json.loads(path.read_bytes()),
             "The scan and illumination records differ.")
    count = data["point_count"]
    power = Power.__members__.get(plan["power"])
    steps = light.get("laser_steps")
    _require(power is not None and light.get("power") == data.get("laser") == power.name
             and plan.get("axis") in (("XY",) if data["scan_type"] == "grid_scan" else ("X", "Y"))
             and light.get("mode") == "continuous_" + power.name.lower()
             and type(plan["integration_ms"]) is int and 100 <= plan["integration_ms"] <= 10000
             and light.get("integration_ms") == plan["integration_ms"]
             and light.get("session_id") == session.name and light.get("operation") == data["scan_type"]
             and all(type(light.get(k)) is int and light[k] == count for k in ("frames", "frame_limit"))
             and light.get("off_verified") is True and light.get("stop_at_final_frame") is True
             and not light.get("stream_error") and not light.get("stop_trigger")
             and isinstance(steps, list) and all(isinstance(step, str) for step in steps)
             and any(step.endswith(" ms Auto Focus final frame acquired") for step in steps)
             and verified_interval(steps, power, count, live=True),
             "The scan interval or final laser shutdown could not be verified.")


def _measurement(session):
    """Read the completion marker without loading spectra on the desktop thread."""
    _require(valid_session(session.name) and session.is_dir() and not _link(session)
             and not _link(session.parent), "Invalid Raman session folder.")
    _require(not os.path.lexists(session / "incomplete.json"), "Incomplete measurements stay local.")
    manual = session.parent.name == "laser_checks"
    if manual:
        _require(AUTO_ID.fullmatch(session.name), "Invalid manual session ID.")
    marker = session / ("readback.json" if manual else "completion.json")
    first = _regular(marker)
    data = json.loads(marker.read_text(encoding="utf-8-sig"))
    _require(isinstance(data, dict), "Invalid measurement record.")
    if manual:
        _require(data.get("mode") == "manual_xyz" and data.get("simulated") is False
                 and data.get("laser_off_readback") is True and data.get("enable_readback") is True
                 and data.get("finished_utc") and not os.path.lexists(session.parent / "manual_pending.json")
                 and any(session.glob("single_*.json")), "Select a closed manual session with saved Single Scans.")
        return "Single Scan", marker, first, data
    _require(data.get("status") == "COMPLETED" and data.get("simulated") is False
             and data.get("session_id") == session.name, "Only completed instrument scans can be uploaded.")
    if not AUTO_ID.fullmatch(session.name):
        _require(data.get("scan_type") in ("line_scan", "grid_scan")
                 and data["plan"].get("scan_name") == session.name, "Invalid named scan record.")
    if "scan_type" in data:
        kind = {"line_scan": "Line Scan", "grid_scan": "Grid Scan"}.get(data["scan_type"])
        plan = data["plan"]
        sized = "nx" in plan or "ny" in plan
        if sized:
            from .linked_scan import validate_shape
            try:
                nx, ny = validate_shape(data["scan_type"], plan.get("axis"), plan.get("nx"), plan.get("ny"))
            except ValueError as exc:
                raise TransferError("Invalid saved scan dimensions.") from exc
            points = nx * ny
        else:
            # Before adjustable scans, these dimensions were implicit in the operation.
            points = 10 if kind == "Line Scan" else 100
        ref = plan["reference"]
        if "manual_z_mm" in ref:
            if set(ref) == {"manual_z_mm"}:
                _require(ref["manual_z_mm"] == plan["origin"]["Z"]
                         and plan["limits"]["Z"][0] <= ref["manual_z_mm"] <= plan["limits"]["Z"][1],
                         "Invalid fixed-Z scan record.")
            else:
                # Older manual line runs retracted between samples.
                _require(kind == "Line Scan" and set(ref) == {"manual_z_mm", "maximum", "clearance"}
                         and 0 < ref["clearance"] < ref["manual_z_mm"] < ref["maximum"],
                         "Invalid manual line record.")
        else:
            _require(AUTO_ID.fullmatch(ref["session_id"]) and ref["session_id"] != session.name
                     and 0 < ref["confirmed_z_mm"] <= ref["maximum"], "Invalid linked scan record.")
        _require(kind and "zero_search" not in data and plan["operation"] == data["scan_type"]
                 and type(data.get("point_count")) is int and data["point_count"] == points
                 and data.get("focus_count") == 0,
                 "Invalid linked scan record.")
        if sized or "illumination" in data or os.path.lexists(session / "illumination.json"):
            _scan_light(session, data)
        return kind, marker, first, data
    return "Auto Focus" if "zero_search" in data else "Scan", marker, first, data


def _unconfirmed_files(session):
    """Explicit archival only. A clean negative focus result is never a completed scan."""
    _require(AUTO_ID.fullmatch(session.name) and session.is_dir() and not _link(session)
             and not _link(session.parent) and session.parent.name == "sessions"
             and not os.path.lexists(session.parent / "laser_checks/manual_pending.json"),
             "Check the real session directory and shutdown record.")
    names = ("incomplete.json", "home_z.json", "dark.json", "illumination.json")
    files = {session / name: _regular(session / name) for name in names}
    record, home, dark, light = (json.loads(path.read_bytes()) for path in files)
    _require(record.get("status") == "FOCUS_UNCONFIRMED" and record["simulated"] is False
             and not record["shutdown_error"] and not record["scan_error"]
             and not record["unchecked_repeat"] and light == record["illumination"]
             and light["session_id"] == session.name and light["off_verified"] is True
             and light.get("sdk_off_utc") and not light.get("stop_trigger") and not light.get("stream_error")
             and home == record["home_z"] and dark["session_id"] == session.name
             and dark["simulated"] is False and len(dark["counts"]) == len(dark["shift_cm_1"]) == 2048,
             "Archive requires an unconfirmed focus result with verified shutdown and no faults.")
    coarse, fine, repeat = (record[k+"_saved"] for k in ("coarse", "fine", "repeat"))
    _require(all(type(v) is int for v in (coarse, fine, repeat))
             and 5 <= coarse == record["coarse_planned"] <= 501 and 0 <= fine <= 11
             and repeat in (0,1) and light["frames"] == coarse + fine + repeat,
             "Focus frame count mismatch.")
    for i in range(1, light["frames"] + 1):
        phase = "coarse" if i <= coarse else "fine" if i <= coarse+fine else "point"
        path = session / ("rejected_repeat.json" if phase == "point" else f"focus_{i:04d}.json")
        files[path] = _regular(path)
        frame = json.loads(path.read_bytes())
        _require(frame["session_id"] == session.name and frame["phase"] == phase
                 and frame["simulated"] is False and frame["stream_frame"] == i and len(frame["counts"]) == 2048,
                 "Focus frame identity mismatch.")
    _require(set(session.iterdir()) - {session/".globus.lock", session/"globus_unconfirmed_receipt.json",
                                      session/"globus_unconfirmed_folder_receipt.json"}
             == set(files), "Unexpected files in unconfirmed session. Check the session before archiving.")
    return files


def _check_scan_frames(session, data):
    """Read spectra only during upload, never while populating the session picker."""
    plan = data["plan"]
    light = data.get("illumination")
    ref = plan["reference"]

    def valid_frame(frame):
        counts = frame.get("counts")
        return (frame.get("session_id") == session.name and frame.get("simulated") is False
                and frame.get("integration_ms") == plan["integration_ms"]
                and isinstance(counts, list) and len(counts) == 2048
                and all(type(v) is int and 0 <= v <= 65535 for v in counts))

    if light:
        dark = json.loads((session / "dark.json").read_bytes())
        _require(isinstance(dark, dict) and valid_frame(dark) and dark.get("laser") == "OFF"
                 and ("source_session_id" not in dark or dark["source_session_id"] == ref.get("session_id")),
                 "Invalid scan dark reference.")
    for index in range(1, data["point_count"] + 1):
        point = json.loads((session / f"point_{index:04d}.json").read_bytes())
        _require(isinstance(point, dict), f"Invalid scan record at point {index}.")
        if not light:
            # Old scans stored individual shots. Never downgrade a stream with missing evidence.
            _require("stream_frame" not in point and "illumination" not in point,
                     "Missing continuous scan record.")
            continue
        if "manual_z_mm" in ref:
            source = point.get("manual_z_mm") == ref["manual_z_mm"] and "focus_session_id" not in point
        else:
            source = point.get("focus_session_id") == ref["session_id"] and "manual_z_mm" not in point
        indices = dict(stream_frame=index, xy_index=index, acquired_frames=1, saved_frame=1)
        _require(source and valid_frame(point) and point.get("phase") == "point" and "laser_steps" not in point
                 and point.get("power") == plan["power"] and point.get("scan_axis") == plan["axis"]
                 and point.get("illumination") == light["mode"]
                 and all(type(point.get(k)) is int and point[k] == v for k, v in indices.items()),
                 f"Invalid continuous scan measurement at point {index}.")


def _files(session):
    kind, marker, first, data = _measurement(session)
    if kind == "Single Scan":
        files = {}
        for path in sorted(session.glob("single_*.json")):
            _require(re.fullmatch(r"single_[0-9]{6,}\.json", path.name), "Invalid Single Scan name.")
            files[path] = _regular(path)
            frame = json.loads(path.read_text(encoding="utf-8-sig"))
            _require(isinstance(frame, dict), "Invalid Single Scan record.")
            index = frame.get("frame_index")
            _require(frame.get("session_id") == session.name and frame.get("simulated") is False
                     and frame.get("acquisition") == "single" and frame.get("phase") == "manual"
                     and type(index) is int and 0 < index <= data["detector_frames"]
                     and path.name == f"single_{index:06d}.json"
                     and frame.get("power") == data["power"]
                     and frame.get("integration_ms") == data["integration_ms"]
                     and frame.get("instrument_at_open") == data["instrument_at_open"]
                     and all(isinstance(frame.get(k), list) and len(frame[k]) == 2048
                             for k in ("counts", "shift_cm_1")),
                     "Check the saved Single Scan and its session record.")
        _require(files and _regular(marker) == first, "Manual session changed. Check the saved spectra.")
        # Keep shutdown evidence, the receipt and any unrelated files on this PC.
        return files
    names = ["completion.json", "dark.json", "spectra.csv"]
    if "scan_type" in data and "illumination" in data:
        names.append("illumination.json")
    if "zero_search" in data:
        names.append("z_search.csv")
        names.extend(name for name in ("home_z.json", "illumination.json")
                     if os.path.lexists(session / name))
    for kind in ("point", "focus"):
        count = data.get(kind + "_count")
        minimum = 0 if kind == "focus" and "scan_type" in data else 1
        _require(type(count) is int and count >= minimum and
                 sum(1 for _ in session.glob(kind + "_*.json")) == count,
                 f"The number of {kind} files differs from the count in completion.json.")
        names.extend(f"{kind}_{index:04d}.json" for index in range(1, count + 1))
    files = {session / name: _regular(session / name) for name in names}
    if "scan_type" in data:
        _check_scan_frames(session, data)
    _require(first == files[marker], "The completion record changed during verification.")
    return files


def _check_legacy(session, unconfirmed=False):
    """A previous ZIP is a different transfer. Never turn a pending task into a new submission."""
    name = "globus_unconfirmed_receipt.json" if unconfirmed else "globus_receipt.json"
    path = session / name
    if not os.path.lexists(path):
        return False
    _regular(path)
    row = json.loads(path.read_bytes())
    suffix = "_FOCUS_UNCONFIRMED.zip" if unconfirmed else ".zip"
    _require(row.get("session_id") == session.name and row.get("destination_collection") == ARC
             and row.get("destination") == DESTINATION + session.name + suffix
             and row.get("status") in ("SUCCEEDED", "FAILED") and _uuid(row["task_id"]),
             "Check the previous ZIP task in Globus Activity before requesting a folder.")
    return row["status"] == "SUCCEEDED"


def _summary(session):
    kind, _, stamp, _ = _measurement(session)
    status, task = "READY", ""
    receipt = session / RECEIPT
    if os.path.lexists(receipt):
        _regular(receipt)
        row = json.loads(receipt.read_bytes())
        status = row["status"]
        task = _uuid(row["task_id"]) if row.get("task_id") else ""
        _require(row["session_id"] == session.name and row["destination_collection"] == ARC
                 and row["source_path"] == _mapped(STAGING)
                 and row["destination"] == DESTINATION + session.name + "/"
                 and status in ("SUBMITTING", "SUBMITTED", "ACTIVE", "FAILED", "SUCCEEDED")
                 and (task or status == "SUBMITTING") and re.fullmatch("[0-9a-f]{64}", row["sha256"])
                 and _uuid(row["submission_id"]),
                 "Check the local Globus folder receipt.")
    elif _check_legacy(session):
        status = "ZIP ONLY"
    return stamp[1], dict(folder=session, kind=kind, status=status, task_id=task)


def results(root, session_id=""):
    """List locally finished runs or select exactly one. Never accept a path from iHub."""
    _require(not session_id or valid_session(session_id), "Use a Raman session ID, not a path.")
    if not root.is_dir():
        _require(not session_id, "No local Raman sessions.")
        return []
    _require(not _link(root), "Check the local Raman sessions directory.")
    found = {}
    for parent in (root, root / "laser_checks"):
        if not parent.is_dir() or _link(parent):
            continue
        for folder in ([parent / session_id] if session_id else parent.iterdir()):
            if not valid_session(folder.name) or not folder.is_dir():
                continue
            try:
                row = _summary(folder)
            except (OSError, ValueError, TypeError, KeyError, TransferError):
                if session_id:
                    raise TransferError("No valid completion record or receipt for this session.") from None
                continue
            _require(folder.name not in found, "Duplicate Raman session ID. Check the local folders.")
            found[folder.name] = row
    _require(not session_id or found, "No completed measurement with that session ID.")
    return [row for _, row in sorted(found.values(), key=lambda pair: pair[0], reverse=True)]


def _digest(path):
    _regular(path)
    sha = hashlib.sha256()
    with path.open("rb") as fp:
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def _manifest(files):
    # The allowlist comes from the completed measurement, never a recursive walk.
    return {path.name: (files[path][0], _digest(path)) for path in sorted(files)}


def _staged(label, name):
    return STAGING / (label + "__" + name)


def _stage(session, label, manifest):
    """Publish immutable flat files. EBL watches every child directory in STAGING."""
    for name, (_, digest) in manifest.items():
        target = _staged(label, name)
        if not os.path.lexists(target):
            temp = STAGING / (label + "." + uuid.uuid4().hex + ".part")
            try:
                with (session / name).open("rb") as src, temp.open("xb") as dest:
                    for block in iter(lambda: src.read(1024 * 1024), b""):
                        dest.write(block)
                _require(_digest(temp) == digest, f"{name} changed during staging.")
                if os.name == "nt":
                    temp.rename(target)  # Windows refuses replacement.
                else:
                    os.link(temp, target)
            finally:
                temp.unlink(missing_ok=True)
        _require(_digest(target) == digest, f"Conflicting staged file for {name}. No files replaced.")


def _cleanup(label, manifest, progress):
    # Only discard matching transfer copies after a verified success.
    for name, (_, digest) in manifest.items():
        path = _staged(label, name)
        try:
            if _digest(path) == digest:
                path.unlink()
            else:
                progress(f"Changed transfer copy retained: {path.name}")
        except (OSError, TransferError):
            progress(f"Could not clean up transfer copy: {path.name}")


@contextmanager
def _session_lock(session):
    with (session / ".globus.lock").open("a+b") as fp:
        fp.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise TransferError("Another process is handling this Globus upload.") from None
        yield


def _save(path, row):
    temp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as fp:
            json.dump(row, fp, indent=2, ensure_ascii=False)
            fp.flush()
            os.fsync(fp.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _verify_folder(client, destination, manifest):
    entries = client.operation_ls(ARC, path=destination).data["DATA"]
    expected = {name: size for name, (size, _) in manifest.items()}
    actual = {item["name"]: item["size"] for item in entries
              if item["type"] == "file" and not item.get("link_target")}
    _require(len(entries) == len(expected) and actual == expected,
             "Globus could not verify all file names and sizes in the ARC folder.")


def _payload(row, manifest):
    import globus_sdk
    data = globus_sdk.TransferData(
        row["source_collection"], ARC, submission_id=_uuid(row["submission_id"]),
        label=row["session_id"], verify_checksum=True, encrypt_data=True,
        sync_level="exists", delete_destination_extra=False, skip_source_errors=False,
        notify_on_succeeded=False, notify_on_failed=False,
    )
    for name in manifest:
        data.add_item(_mapped(_staged(row["folder_name"], name)), row["destination"] + name,
                      recursive=False)
    return data


def _run(session, files, timeout, progress, *, unconfirmed=False):
    source, image = _settings()
    _check_legacy(session, unconfirmed)
    receipt = session / ("globus_unconfirmed_folder_receipt.json" if unconfirmed else RECEIPT)
    label = session.name + ("_FOCUS_UNCONFIRMED" if unconfirmed else "")
    progress(f"Verifying {len(files)} measurement files for {label}/")
    manifest = _manifest(files)
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    verify = _unconfirmed_files if unconfirmed else _files
    _require(files == verify(session), "The measurement changed while preparing the transfer.")
    row = dict(session_id=session.name, folder_name=label, sha256=digest, file_count=len(files),
               bytes=sum(size for size, _ in manifest.values()),
               source_collection=source, source_path=_mapped(STAGING),
               destination_collection=ARC, destination=DESTINATION + label + "/")
    if os.path.lexists(receipt):
        _regular(receipt)
        saved = json.loads(receipt.read_bytes())
        _require(all(saved.get(k) == v for k, v in row.items()),
                 "The Globus receipt does not match the current files or destination.")
        row.update(submission_id=_uuid(saved["submission_id"]), status=saved["status"],
                   task_id=_uuid(saved["task_id"]) if saved.get("task_id") else None,
                   failed_tasks=[_uuid(t) for t in saved.get("failed_tasks", [])])
        _require(row["status"] in ("SUBMITTING", "SUBMITTED", "ACTIVE", "FAILED", "SUCCEEDED")
                 and bool(row["task_id"]) == (row["status"] != "SUBMITTING"),
                 "Check the existing Globus task and folder receipt.")
        if row["status"] == "SUCCEEDED":
            return row

    progress("Using the existing PCL Globus CLI login.")
    client = _client(image)
    if row.get("status") == "FAILED":
        _require(client.get_task(row["task_id"])["status"] == "FAILED",
                 "Check the original task in Globus Activity before retrying.")
        row["failed_tasks"].append(row.pop("task_id"))
        row.pop("submission_id")
    if not row.get("task_id"):
        if not row.get("submission_id"):
            progress("Checking the local Globus source and VT ARC destination.")
            _directory(client, source, row["source_path"])
            _destination(client)
            _require(_stat(client, ARC, row["destination"].rstrip("/")) is None,
                     "This session already exists on ARC. Check the existing folder before retrying.")
        progress(f"Staging {len(files)} files for one folder transfer.")
        _stage(session, label, manifest)
        _require(files == verify(session), "The measurement changed during staging.")
        if not row.get("submission_id"):
            row.update(submission_id=_uuid(client.get_submission_id()["value"]),
                       task_id=None, status="SUBMITTING")
            _save(receipt, row)
        # Reuse the exact submission ID after a lost response.
        task = client.submit_transfer(_payload(row, manifest))
        row.update(task_id=_uuid(task["task_id"]), status="SUBMITTED")
        _save(receipt, row)

    progress("Globus is transferring and verifying task " + row["task_id"])
    deadline = time.monotonic() + timeout
    while True:
        task = client.get_task(row["task_id"])
        _require(task["task_id"] == row["task_id"] and task["source_endpoint_id"] == source
                 and task["destination_endpoint_id"] == ARC and task["label"] == session.name,
                 "The Globus task does not match this scan.")
        status = task["status"]
        if status == "SUCCEEDED":
            _require(task["files_transferred"] == len(manifest) and task["files_skipped"] == 0
                     and task["verify_checksum"] is True and _manifest(verify(session)) == manifest
                     and all(_digest(_staged(label, name)) == sha for name, (_, sha) in manifest.items()),
                     "Globus skipped files or the source changed. Check the folder on ARC.")
            _verify_folder(client, row["destination"], manifest)
        if row["status"] != status:
            row["status"] = status
            _save(receipt, row)
        if status == "SUCCEEDED":
            _cleanup(label, manifest, progress)
        remaining = deadline - time.monotonic()
        if status != "ACTIVE" or remaining <= 0:
            return row
        time.sleep(min(remaining, 4))


def upload(session_dir, *, timeout=300, progress=None, unconfirmed=False):
    """Submit or resume one real run. Timeout limits task polling.

    ACTIVE means the task is still running. A subsequent call checks the same
    task. A subsequent call after a confirmed FAILED state starts a fresh task
    only if there is no conflicting destination. No background scanning.
    """
    try:
        session = Path(session_dir).absolute()
        _require(type(unconfirmed) is bool, "Specify the intended archive type.")
        files = _unconfirmed_files(session) if unconfirmed else _files(session)
        with _BUSY, _session_lock(session):
            return _run(session, files, timeout, progress or (lambda text: None), unconfirmed=unconfirmed)
    except Exception as exc:
        raise TransferError(_error(exc)) from None
