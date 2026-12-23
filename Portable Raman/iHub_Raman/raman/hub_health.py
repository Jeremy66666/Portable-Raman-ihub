"""Verify just the Portable Raman subscription in the local iHub installation."""
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
from http.cookies import SimpleCookie
import json
import time

from .start_services import DOCKER, PROJECT_PATH, _run, local_context


# Pinned to this project's registration, never the shared development broker.
BROKER_ID = 2
SERVICE_ID = 16
_BROKER = f"brokers/{BROKER_ID}"
_EXPECTED = dict(id=BROKER_ID, label="Portable Raman Broker",
                 project_id=PROJECT_PATH.rsplit("/", 1)[1],
                 hostIP="portable-raman-broker", port="5672", protocol="amqp0.9.1",
                 orchestratorUrl="http://portable-raman-orchestrator:8000")


class Hub:
    def __init__(self):
        self.headers = {"Host": "localhost:8080"}

    def request(self, method, path):
        # No redirects, proxies, browser cookies or stored login credentials.
        conn = HTTPConnection("127.0.0.1", 8080, timeout=12)
        try:
            conn.request(method, "/api/v1/" + path, headers=self.headers)
            response = conn.getresponse()
            data = response.read()
            if path == "auth/":
                if response.status in (200, 302, 303, 307):
                    for entry, value in response.getheaders():
                        if entry.lower() == "set-cookie":
                            jar = SimpleCookie(value)
                            if "IHUB_SESSION" in jar and jar["IHUB_SESSION"].value:
                                self.headers["Cookie"] = "IHUB_SESSION=" + jar["IHUB_SESSION"].coded_value
                                return
                raise RuntimeError("Local iHub sign-in unavailable. Check the local iHub account.")
            if path == "auth/logout":
                return
            if method == "PATCH" and response.status in (400, 409) and b"already connected" in data.lower():
                return False
            if response.status not in (200, 201, 204):
                raise RuntimeError(f"iHub {method} {path} returned HTTP {response.status}.")
            if method in ("PATCH", "DELETE"):
                return True
            try:
                return json.loads(data)
            except ValueError:
                raise RuntimeError("Invalid local iHub status response.") from None
        except (OSError, HTTPException) as exc:
            raise RuntimeError(f"Local iHub did not respond to {method} {path}.") from exc
        finally:
            conn.close()

    def broker(self):
        row = self.request("GET", _BROKER)
        if not isinstance(row, dict) or any(row.get(k) != v for k, v in _EXPECTED.items()):
            raise RuntimeError("Portable Raman broker identity mismatch. No broker changes made.")
        if not isinstance(row.get("status"), str):
            raise RuntimeError("Missing Portable Raman broker status.")
        return row["status"]

    def capability(self):
        rows = self.request("GET", f"capabilities/{SERVICE_ID}")
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise RuntimeError("Unexpected iHub capability response.")
        matches = [r for r in rows if isinstance(r, dict) and r.get("name") == "Portable_Raman"
                   and r.get("service_id") == SERVICE_ID and r.get("broker_id") == BROKER_ID]
        if len(matches) != 1:
            raise RuntimeError("Unexpected Portable Raman capability registration. Check the project.")
        return matches[0]

    def connect(self):
        self.broker()
        return self.request("PATCH", f"brokers/connect/{BROKER_ID}")


@contextmanager
def local_session():
    hub = Hub()
    hub.request("GET", "auth/")
    try:
        yield hub
    finally:
        try:
            hub.request("POST", "auth/logout")
        except RuntimeError:
            pass
        hub.headers.clear()


def subscription(env):
    text = _run([DOCKER, "exec", _EXPECTED["hostIP"], "rabbitmqctl", "-q",
                 "list_queues", "name", "consumers", "messages_ready",
                 "messages_unacknowledged"], env, timeout=18)
    columns = ["name", "consumers", "messages_ready", "messages_unacknowledged"]
    valid_listing = False
    for line in text.splitlines():
        fields = line.split()
        if fields == columns:
            valid_listing = True
        if fields and fields[0] == "ihub":
            if len(fields) != 4 or not all(x.isdigit() for x in fields[1:]):
                raise RuntimeError("Invalid iHub queue status. Check the Portable Raman broker.")
            return int(fields[1]), int(fields[2]) + int(fields[3])
    if not valid_listing:
        raise RuntimeError("Could not read Portable Raman queues. Check RabbitMQ.")
    return 0, 0


def age(row):
    try:
        stamp = datetime.fromisoformat(row["last_lifecycle_message"])
        # The local server serializes UTC timestamps without a UTC suffix.
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - stamp).total_seconds()
    except (KeyError, ValueError, TypeError):
        return float("inf")


def ensure_subscription(hub, report):
    env = local_context()
    status = hub.broker()
    consumers, _ = subscription(env)
    if status == "connected" and consumers:
        report("iHub is listening on the Portable Raman broker.")
        return
    report("Restoring the Portable Raman subscription in iHub...")
    connected = hub.connect()
    # A stopped RabbitMQ container can leave a stale "connected" record.
    # Only detach the validated Raman subscription, never the broker registration.
    if not connected and not subscription(env)[0] and hub.broker() == "connected":
        report("Reconnecting the inactive Portable Raman subscription...")
        try:
            hub.request("DELETE", f"brokers/disconnect/{BROKER_ID}")
        finally:
            for attempt in range(3):
                try:
                    hub.connect()
                    break
                except RuntimeError:
                    if attempt == 2:
                        raise
                    time.sleep(1)
    for _ in range(5):
        if subscription(env)[0] and hub.broker() == "connected":
            report("iHub is listening on the Portable Raman broker.")
            return
        time.sleep(1)
    raise RuntimeError("No iHub consumer on the Portable Raman broker. Check INTERSECT Servers.")


def wait_online(hub, report, *, started=None, timeout=75):
    env = local_context()
    deadline = time.monotonic() + timeout
    while True:
        row = hub.capability()
        elapsed = age(row)
        fresh = -5 <= elapsed <= 125 and (started is None or elapsed <= time.time() - started + 2)
        if not row.get("lifecycle_error") and fresh and hub.broker() == "connected":
            consumers, pending = subscription(env)
            if consumers and pending == 0:
                report(f"Portable_Raman ONLINE in iHub. Last update {max(0, elapsed):.0f} s ago.")
                return
        if time.monotonic() >= deadline:
            raise RuntimeError("No recent Portable_Raman status in iHub. Check INTERSECT Servers.")
        time.sleep(1)
