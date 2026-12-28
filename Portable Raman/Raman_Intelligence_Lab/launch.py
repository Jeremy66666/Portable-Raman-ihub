"""Open the local Raman Intelligence Lab or request an idle shutdown."""
from __future__ import annotations

import argparse
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
import time


NAME = "Raman Intelligence Lab"
HOST, PORT = "127.0.0.1", 8767
ORIGIN = f"http://{HOST}:{PORT}"
HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("RAMAN_ROOT", HERE.parent)).resolve()
PYTHON = ROOT / "Machine_Learning" / ".venv" / "Scripts" / "python.exe"
LOG = HERE / "lab-server.log"


def health():
    """Only a refused connection counts as a free port."""
    conn = HTTPConnection(HOST, PORT, timeout=4)
    try:
        try:
            conn.connect()
        except ConnectionRefusedError:
            return None
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        body = response.read(8192)
        try:
            status = json.loads(body)
        except (ValueError, UnicodeError):
            status = None
        if (response.status != 200 or not isinstance(status, dict)
                or status.get("name") != NAME or "active" not in status):
            raise RuntimeError(f"Unexpected service on {ORIGIN}. No action taken.")
        return status
    finally:
        conn.close()


def start():
    if health() is not None:
        return
    if not PYTHON.is_file():
        raise RuntimeError(f"Missing Raman ML interpreter at {PYTHON}.")
    if not (HERE / "server.py").is_file():
        raise RuntimeError(f"Missing server.py in {HERE}.")
    with LOG.open("ab") as log:
        child = subprocess.Popen(
            [str(PYTHON), "-I", "-B", "-X", "utf8", "server.py"],
            cwd=HERE, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True,
        )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        time.sleep(0.3)
        if health() is not None:
            return
        if child.poll() is not None:
            raise RuntimeError(f"The server exited during startup. Check {LOG}.")
    raise RuntimeError(f"The server is still unavailable. Check {LOG}.")


def stop():
    status = health()
    if status is None:
        print(f"{NAME} is already stopped.")
        return
    if status["active"] is not None:
        raise RuntimeError("A Raman Lab job is running. Please wait for it to finish.")
    conn = HTTPConnection(HOST, PORT, timeout=5)
    try:
        conn.request("POST", "/api/stop", body=b"{}", headers={
            "Content-Type": "application/json", "X-Raman-Lab": "1",
        })
        response = conn.getresponse()
        response.read(8192)
        if response.status == 409:
            raise RuntimeError("A Raman Lab job is running. Please wait for it to finish.")
        if response.status not in (200, 202, 204):
            raise RuntimeError(f"Shutdown declined by the server (HTTP {response.status}).")
    finally:
        conn.close()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            if health() is None:
                print(f"{NAME} stopped.")
                return
        except (ConnectionResetError, ConnectionAbortedError):
            continue
    raise RuntimeError("Shutdown requested. Could not confirm the server stopped.")


def main():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--stop", action="store_true", help="Stop the idle web server")
    options.add_argument("--no-browser", action="store_true", help="Keep the browser closed")
    args = options.parse_args()
    if args.stop:
        stop()
    else:
        start()
        print(f"{NAME} is ready at {ORIGIN}/")
        if not args.no_browser:
            os.startfile(ORIGIN + "/")


if __name__ == "__main__":
    try:
        main()
    except (OSError, HTTPException, RuntimeError) as error:
        print(f"{NAME} | {error}", file=sys.stderr)
        sys.exit(1)
