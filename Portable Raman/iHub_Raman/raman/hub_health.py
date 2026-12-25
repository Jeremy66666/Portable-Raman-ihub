"""Verify just the Portable Raman subscription in the local iHub installation."""
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
from http.cookies import SimpleCookie
import json
import time

from .capabilities import CAPABILITIES, RAMAN_SERVICE, TRANSFER_SERVICE, ML_SERVICE
from .start_services import DOCKER, PROJECT_PATH, _run, local_context


# Pinned to this project's registration, never the shared development broker.
BROKER_ID = 2
SERVICE_ID = 16
_STATION = dict(broker_id=BROKER_ID, organization="vtech", facility="pcl",
                system="raman", subsystem="station")
_SERVICES = {RAMAN_SERVICE: "Portable_Raman", TRANSFER_SERVICE: "Globus_Transfer",
             ML_SERVICE: "Machine_Learning"}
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

    def capabilities(self):
        services = self.request("GET", f"services/{BROKER_ID}")
        if not isinstance(services, list):
            raise RuntimeError("Unexpected iHub services response.")
        ids = {}
        for service in services:
            if not isinstance(service, dict) or not isinstance(service.get("name"), str):
                raise RuntimeError("Invalid iHub service registration.")
            name, sid = service["name"], service.get("id")
            if name not in _SERVICES:
                continue
            if (name in ids or type(sid) is not int or sid <= 0
                    or (name == RAMAN_SERVICE and sid != SERVICE_ID)
                    or (name != RAMAN_SERVICE and sid == SERVICE_ID) or sid in ids.values()
                    or any(service.get(k) != v for k, v in _STATION.items())):
                raise RuntimeError(f"Unexpected {name} service registration. Check the station and broker.")
            ids[name] = sid

        matches = {}
        for service, sid in ids.items():
            rows = self.request("GET", f"capabilities/{sid}")
            if isinstance(rows, dict):
                rows = [rows]
            if not isinstance(rows, list):
                raise RuntimeError("Unexpected iHub capability response.")
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                    raise RuntimeError("Invalid iHub capability registration.")
                name = row["name"]
                if name not in CAPABILITIES:
                    continue
                if (name != _SERVICES[service] or name in matches or row.get("service_id") != sid
                        or row.get("broker_id") != BROKER_ID):
                    raise RuntimeError(f"Unexpected {name} registration. Check the service and broker.")
                matches[name] = row
        return matches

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


def check_capabilities(rows, *, started=None):
    """Return the oldest heartbeat age, or the first registration issue."""
    oldest = 0
    for name, required in CAPABILITIES.items():
        if name not in rows:
            return None, f"{name} is missing from the Portable Raman broker."
        row = rows[name]
        elapsed = age(row)
        if (row.get("lifecycle_error") or not -5 <= elapsed <= 125
                or (started is not None and elapsed > time.time() - started + 2)):
            return None, f"No current iHub heartbeat for {name}."
        schema = row.get("endpoints_schema")
        endpoints = schema.get("endpoints") if isinstance(schema, dict) else None
        if not isinstance(endpoints, dict) or set(endpoints) != required:
            return None, f"Unexpected {name} endpoints. Check the station version."
        oldest = max(oldest, elapsed)
    return oldest, ""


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
        elapsed, issue = check_capabilities(hub.capabilities(), started=started)
        if not issue and hub.broker() == "connected":
            consumers, pending = subscription(env)
            if consumers and pending == 0:
                report(f"{', '.join(CAPABILITIES)} ONLINE in iHub. Oldest update {elapsed:.0f} s ago.")
                return
        if time.monotonic() >= deadline:
            raise RuntimeError(issue or "Portable Raman broker or subscription not ready. Check INTERSECT Servers.")
        time.sleep(1)
