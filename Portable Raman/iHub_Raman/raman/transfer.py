"""Upload one completed Raman acquisition using the Portable Raman Globus SDK.

The EBL watcher consumes subdirectories. Stage a single ZIP at the root of
the existing GCP data directory, never a directory or an EBL ready marker.
The acquisition directory and its private transfer receipt stay local.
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
import zipfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path


DESTINATION = "/pcl_photonics/raman_workflows/"
ARC = "8e804f3a-5bac-4b6d-9836-bcd5b9c133ec"
CONFIG = Path(__file__).resolve().parents[2] / "Portable_Raman_Config" / "globus.local.json"
STAGING = Path(r"D:\PCL\PCL_Data")
RECEIPT = "globus_receipt.json"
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
    return source, _uuid(route["client_id"])


def check():
    """Local registration and dependency check only. Never opens a browser."""
    result = dict(destination=DESTINATION, staging=str(STAGING), online_checked=False)
    try:
        import globus_sdk
        source, _ = _settings()
        return dict(result, ok=True, source_collection=source, sdk=globus_sdk.__version__,
                    message="Local settings match. Keep Globus Connect Personal running "
                            "and sign in to verify access.")
    except Exception as exc:
        return dict(result, ok=False, message=_error(exc))


def _error(exc):
    # Do not copy raw HTTP bodies, OAuth callback URLs or token errors to iHub.
    if isinstance(exc, TransferError):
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
    return (f"Globus could not finish the request ({kind}). Check browser authorization, "
            f"Globus Connect Personal, read access to {STAGING} and write access to ARC. "
            "Then retry the same session.")


@lru_cache(maxsize=1)
def _connection(client_id):
    # Native browser login. Access and refresh tokens are never stored on disk.
    import globus_sdk
    from globus_sdk.login_flows import LocalServerLoginFlowManager

    class PrivateLogin(LocalServerLoginFlowManager):
        @contextmanager
        def background_local_server(self):
            with super().background_local_server() as server:
                # BaseHTTPRequestHandler logs the entire OAuth redirect URL to
                # stderr by default. Suppress it even under pythonw.exe.
                class QuietHandler(server.RequestHandlerClass):
                    def log_message(self, *args):
                        pass

                server.RequestHandlerClass = QuietHandler
                timer = threading.Timer(300, server.return_code, args=(TimeoutError(),))
                timer.daemon = True
                timer.start()
                try:
                    yield server
                finally:
                    timer.cancel()
                    server.shutdown()
                    server.server_close()

    config = globus_sdk.GlobusAppConfig(login_flow_manager=PrivateLogin, token_storage="memory",
                                        request_refresh_tokens=False, auto_redrive_gares=True)
    app = globus_sdk.UserApp("PCL Raman", client_id=client_id, config=config)
    return app, globus_sdk.TransferClient(app=app)


def _client(client_id):
    app, client = _connection(client_id)
    if app.login_required():
        app.login()
    return client


def _mapped(path):
    """Windows GCP maps D:/folder to /D/folder."""
    if os.name == "nt":
        _require(path.is_absolute() and len(path.drive) == 2,
                 "Use an absolute path on a local drive for the Globus staging folder.")
        return "/" + path.drive[0].upper() + "/" + "/".join(path.parts[1:])
    return path.as_posix()


def _stat(client, collection, path):
    try:
        return client.operation_stat(collection, path=path).data
    except Exception as exc:
        if getattr(exc, "code", "") == "ClientError.NotFound" and getattr(exc, "http_status", 0) == 404:
            return None
        raise


def _directory(client, collection, path):
    info = _stat(client, collection, path)
    _require(info and info["type"] == "dir" and not info.get("link_target"),
             f"Globus cannot access {path}. Check folder permissions.")


def _destination(client):
    folder = DESTINATION.rstrip("/")
    info = _stat(client, ARC, folder)
    if info is None:
        # Globus creates missing parents on successful file submission.
        _directory(client, ARC, "/pcl_photonics")
        return False
    _require(info["type"] == "dir" and not info.get("link_target"),
             f"Check that {folder} is a directory on ARC.")
    return True


def login():
    """Optional read-only network preflight. No files are created or sent."""
    try:
        with _BUSY:
            source, client_id = _settings()
            client = _client(client_id)
            _directory(client, source, _mapped(STAGING))
            exists = _destination(client)
            return dict(ok=True, destination=DESTINATION, destination_exists=exists,
                        message="Signed in to Globus. The source and ARC folders are accessible." if exists else
                        "Signed in to Globus. The ARC parent folder is accessible. "
                        "The first transfer requires permission to create the destination folder.")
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


def _files(session):
    _require(re.fullmatch(r"raman_[0-9]{8}_[0-9]{6}_[a-f0-9]{8}", session.name)
             and session.is_dir() and not _link(session), "Invalid Raman session folder.")
    marker = session / "completion.json"
    first = _regular(marker)
    data = json.loads(marker.read_text(encoding="utf-8-sig"))
    _require(data.get("status") == "COMPLETED" and data.get("simulated") is False
             and data.get("session_id") == session.name, "Only completed instrument scans can be uploaded.")
    names = ["completion.json", "dark.json", "spectra.csv"]
    if "zero_search" in data:
        names.append("z_search.csv")
    for kind in ("point", "focus"):
        count = data.get(kind + "_count")
        _require(type(count) is int and count > 0 and
                 sum(1 for _ in session.glob(kind + "_*.json")) == count,
                 f"The number of {kind} files differs from the count in completion.json.")
        names.extend(f"{kind}_{index:04d}.json" for index in range(1, count + 1))
    files = {session / name: _regular(session / name) for name in names}
    _require(first == files[marker], "The completion record changed during verification.")
    return files


def _digest(path):
    _regular(path)
    sha = hashlib.sha256()
    with path.open("rb") as fp:
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def _freeze(session, files, expected_hash):
    """Deterministic ZIP. Never upload a directory or a user-supplied archive."""
    final = STAGING / (session.name + ".zip")
    temp = STAGING / (session.name + "." + uuid.uuid4().hex + ".part")
    try:
        with zipfile.ZipFile(temp, "x") as archive:
            for path in files:
                # ZipInfo's fixed timestamp makes retries independent of mtimes.
                info = zipfile.ZipInfo(path.name)
                info.compress_type = zipfile.ZIP_DEFLATED
                with archive.open(info, "w") as dest, path.open("rb") as src:
                    for block in iter(lambda: src.read(1024 * 1024), b""):
                        dest.write(block)
        _require(files == _files(session), "The scan files are still changing. Retry once all files are saved.")
        digest = _digest(temp)
        _require(not expected_hash or digest == expected_hash,
                 "The recorded scan data changed. Keep the original transfer receipt and check the files.")
        if final.exists():
            _require(_digest(final) == digest,
                     "Upload stopped. A staged ZIP with the same name contains different data.")
        else:
            # On Windows rename refuses to replace a concurrently created file.
            if os.name == "nt":
                temp.rename(final)
            else:
                os.link(temp, final)
                temp.unlink()
        return final, digest
    finally:
        temp.unlink(missing_ok=True)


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


def _verify_file(client, collection, path, size):
    item = _stat(client, collection, path)
    _require(item and item["type"] == "file" and not item.get("link_target")
             and item["size"] == size, f"Globus could not verify the file and its size at {path}.")


def _submit(client, row):
    import globus_sdk
    data = globus_sdk.TransferData(
        row["source_collection"], ARC, submission_id=_uuid(row["submission_id"]),
        label=row["session_id"], verify_checksum=True, encrypt_data=True,
        sync_level="exists", delete_destination_extra=False, skip_source_errors=False,
        notify_on_succeeded=False, notify_on_failed=False,
    )
    data.add_item(row["source_path"], row["destination"], recursive=False)
    return _uuid(client.submit_transfer(data)["task_id"])


def _run(session, files, timeout, progress):
    source, client_id = _settings()
    receipt = session / RECEIPT
    saved = {}
    if receipt.exists():
        _regular(receipt)
        saved = json.loads(receipt.read_text(encoding="utf-8"))
        _require(saved.get("submission_id") and saved.get("sha256"),
                 "The transfer receipt is incomplete. Check Globus Activity.")
    progress("Verifying instrument data and preparing the ZIP archive")
    archive, digest = _freeze(session, files, saved.get("sha256"))
    row = dict(session_id=session.name, sha256=digest, bytes=archive.stat().st_size,
               source_collection=source, source_path=_mapped(archive),
               destination_collection=ARC, destination=DESTINATION + archive.name)
    if saved:
        _require(all(saved.get(k) == v for k, v in row.items()),
                 "The Globus receipt does not match the current scan or destination.")
        row.update(submission_id=_uuid(saved["submission_id"]), status=saved["status"],
                   task_id=_uuid(saved["task_id"]) if saved.get("task_id") else None,
                   failed_tasks=[_uuid(t) for t in saved.get("failed_tasks", [])])
        if row["status"] == "SUCCEEDED" and row["task_id"]:
            return row

    progress("Connecting to Globus. Complete authorization in your browser if prompted.")
    client = _client(client_id)
    if row.get("status") == "FAILED":
        # A new attempt is permitted only after a confirmed terminal failure.
        _require(row.get("task_id") and client.get_task(row["task_id"])["status"] == "FAILED",
                 "Check the original task in Globus Activity before retrying.")
        row["failed_tasks"].append(row.pop("task_id"))
        row.pop("submission_id")
    if not row.get("task_id"):
        if not row.get("submission_id"):
            _verify_file(client, source, row["source_path"], row["bytes"])
            if _destination(client):
                _require(_stat(client, ARC, row["destination"]) is None,
                         "ARC already has a file with this name. Check the original transfer.")
            row.update(submission_id=_uuid(client.get_submission_id()["value"]),
                       task_id=None, status="SUBMITTING")
            # Preserve the ID before the POST. A lost response replays this
            # exact submission, even if the remote file now exists.
            _save(receipt, row)
        _require(row["status"] == "SUBMITTING" and _digest(archive) == digest,
                 "The transfer status or staged ZIP archive changed.")
        row.update(task_id=_submit(client, row), status="SUBMITTED")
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
            _require(task["files_transferred"] == 1 and task["files_skipped"] == 0
                     and task["verify_checksum"] is True and _digest(archive) == digest,
                     "Globus may have skipped the file or the data may have changed. Check the copy on ARC.")
            _verify_file(client, ARC, row["destination"], row["bytes"])
        if row["status"] != status:
            row["status"] = status
            _save(receipt, row)
        remaining = deadline - time.monotonic()
        if status != "ACTIVE" or remaining <= 0:
            return row
        time.sleep(min(remaining, 4))


def upload(session_dir, *, timeout=300, progress=None):
    """Submit or resume one real run. Timeout limits polling, not OAuth.

    ACTIVE means the task is still running. A subsequent call checks the same
    task. A subsequent call after a confirmed FAILED state starts a fresh task
    only if there is no conflicting destination. No background scanning.
    """
    try:
        session = Path(session_dir).absolute()
        files = _files(session)
        with _BUSY, _session_lock(session):
            return _run(session, files, timeout, progress or (lambda text: None))
    except Exception as exc:
        raise TransferError(_error(exc)) from None
