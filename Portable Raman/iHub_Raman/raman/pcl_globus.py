"""Use the existing PCL CLI session without exposing its tokens to the Windows app."""
import json
import re
import subprocess
from types import SimpleNamespace

from .start_services import DOCKER, HIDDEN, STACK, local_context, _run


VOLUME = "pcl-jw-chat_jw_cli"


class PclError(RuntimeError):
    """Only fixed, operator-facing messages may cross this boundary."""


def image_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise PclError("Configure the installed PCL transfer image ID in globus.local.json.")
    return value


# One short-lived, noninteractive process per request. Only transfer metadata
# crosses stdin/stdout. No credentials, callbacks, shell or host directory mounts.
_WORKER = r"""
import json, sys
from globus_cli.login_manager import LoginManager

def request(client, op, data):
    if op == "stat":
        try:
            item = client.operation_stat(data["collection"], path=data["path"]).data
        except Exception as exc:
            if getattr(exc, "http_status", 0) == 404 and getattr(exc, "code", "") in (
                "ClientError.NotFound", "NotFound"
            ):
                return None
            raise
        return {"type": item["type"], "link_target": bool(item.get("link_target"))}
    if op == "list":
        entries = client.operation_ls(data["collection"], path=data["path"]).data["DATA"]
        return [{"name": i["name"], "type": i["type"], "size": i.get("size"),
                 "link_target": bool(i.get("link_target"))} for i in entries]
    if op == "submission_id":
        return {"value": client.get_submission_id()["value"]}
    if op == "submit":
        return {"task_id": client.submit_transfer(data)["task_id"]}
    if op == "task":
        result = client.get_task(data)
        return {k: result.get(k) for k in (
            "task_id", "status", "label", "source_endpoint_id", "destination_endpoint_id",
            "files_transferred", "files_skipped", "verify_checksum")}
    raise ValueError("Unknown operation")

try:
    op, data = json.load(sys.stdin)
    manager = LoginManager()
    try:
        reply = request(manager.get_transfer_client(), op, data)
    finally:
        manager.close()
    print(json.dumps({"result": reply}))
except Exception as exc:
    print(json.dumps({"error": type(exc).__name__}))
"""


class PclTransfer:
    def __init__(self, image):
        self.image = image_id(image)
        try:
            self.env = local_context()
            # Never let Docker initialize a fresh login in place of the shared one.
            name = _run([DOCKER, "volume", "inspect", "--format", "{{.Name}}", VOLUME], self.env)
        except RuntimeError:
            raise PclError("Check local Docker Desktop and the existing PCL Globus CLI volume.") from None
        if name != VOLUME:
            raise PclError("The PCL Globus CLI volume is unavailable.")

    def _request(self, op, data=None):
        # The CLI manages its own token refresh, as it does for the PCL service.
        cmd = [DOCKER, "run", "--rm", "-i", "--pull=never", "--read-only",
               "--user", "ihub", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--tmpfs", "/tmp:size=16m", "--mount",
               f"type=volume,src={VOLUME},dst=/home/ihub/.globus,volume-nocopy",
               "--entrypoint", "python", self.image, "-I", "-B", "-c", _WORKER]
        try:
            result = subprocess.run(cmd, input=json.dumps([op, data]).encode(), cwd=STACK,
                                    env=self.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=120, creationflags=HIDDEN, check=True)
            reply = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise PclError(f"PCL Globus {op} did not return a result. Check Docker and the "
                           "configured image. Resume the same session to check its task.") from None
        if "result" in reply:
            return reply["result"]
        kind = reply.get("error", "")
        if not re.fullmatch("[a-zA-Z0-9_]{1,64}", kind):
            kind = "RequestError"
        raise PclError(f"PCL Globus {op} failed ({kind}). Check the PCL CLI login, ARC consent "
                       "and collection access. Retry the same session.")

    def operation_stat(self, collection, *, path):
        return SimpleNamespace(data=self._request("stat", dict(collection=collection, path=path)))

    def operation_ls(self, collection, *, path):
        return SimpleNamespace(data={"DATA": self._request("list", dict(collection=collection, path=path))})

    def get_submission_id(self):
        return self._request("submission_id")

    def submit_transfer(self, data):
        # Match the SDK wire format. Never put its optional MISSING values in JSON.
        from globus_sdk import MISSING
        payload = {k: v for k, v in data.items() if v is not MISSING}
        payload["DATA"] = [{k: v for k, v in item.items() if v is not MISSING} for item in data["DATA"]]
        return self._request("submit", payload)

    def get_task(self, task_id):
        return self._request("task", task_id)
