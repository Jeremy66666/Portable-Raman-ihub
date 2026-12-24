"""Close an idle local station and stop only its three verified containers."""
import argparse
from contextlib import contextmanager
import ntpath
import re
import sys
import time

from raman.desktop import (LAUNCHER, SDK, STOPPING, STOP_REQUEST, STOP_BLOCKED, STOP_COMPLETE,
                           Signal, running, unique)
from raman.start_services import DEDICATED, DOCKER, FORMAT, OWNERS, ROOT, _run, local_context

PENDING = ROOT / "sessions" / "laser_checks" / "manual_pending.json"
FIELDS = FORMAT + '|{{.Label "com.docker.compose.service"}}|{{.ID}}'
ORCHESTRATOR_GRACE_SECONDS = 15


def report(message):
    print(message, flush=True)


def inventory(env):
    """Use full IDs to prevent a replacement container from receiving a stop."""
    found = {}
    output = _run([DOCKER, "ps", "-a", "--no-trunc", "--format", FIELDS], env)
    for line in output.splitlines():
        name, state, _, owner, directory, service, cid = line.split("|")
        if name not in DEDICATED:
            continue
        project, folder = OWNERS[name]
        if (owner != project or service != name or name in found or
                ntpath.normcase(ntpath.normpath(directory)) != ntpath.normcase(str(folder)) or
                not re.fullmatch("[0-9a-f]{64}", cid)):
            raise RuntimeError(f"Unexpected service ownership or installation path for {name}.")
        if state not in ("running", "created", "exited", "restarting"):
            raise RuntimeError(f"Review {name} in Docker Desktop. State: {state}.")
        found[name] = (state, cid)
    return found


def report_pending():
    if PENDING.is_file():
        report("Laser shutdown remains unverified. The fault record is retained. "
               "Verify OFF is required before reuse.")


def require_sdk_idle():
    if running(SDK):
        raise RuntimeError("The Raman SDK is still in use. Check hardware shutdown on site. "
                           "No process was terminated.")


def close_controller():
    if not running():
        report("Raman controller is already closed.")
        return
    report("Requesting a normal exit from the idle controller...")
    with (Signal(STOP_REQUEST) as request, Signal(STOP_BLOCKED) as blocked,
          Signal(STOP_COMPLETE) as complete):
        blocked.set(False)
        complete.set(False)
        deadline = time.monotonic() + 25
        request.set()
        try:
            while running():
                if blocked.wait(150):
                    raise RuntimeError("Controller declined shutdown. Check active jobs, approvals, "
                                       "dialogs and laser status in the station. Services left running.")
                if time.monotonic() >= deadline:
                    raise RuntimeError("No clean exit confirmed. Check the station. Services left running.")
            if not complete.wait():
                raise RuntimeError("The station exited without confirming shutdown. Services left running.")
        finally:
            request.set(False)
    report("Raman controller closed.")


@contextmanager
def exclusive(name):
    with unique(name) as acquired:
        if not acquired:
            raise RuntimeError("A Portable Raman start or stop is in progress. Wait for it to finish.")
        yield


def stop():
    with exclusive(LAUNCHER), exclusive(STOPPING):
        report_pending()
        require_sdk_idle()
        close_controller()
        require_sdk_idle()
        if running():
            raise RuntimeError("The station is still open.")
        env = local_context()
        initial = inventory(env)
        for name in reversed(DEDICATED):
            row = initial.get(name)
            if not row or row[0] in ("exited", "created"):
                report(f"{name} is already stopped or absent.")
                continue
            require_sdk_idle()
            if running() or inventory(env).get(name) != row:
                raise RuntimeError("Station or Docker state changed during shutdown. Check again.")
            # Docker owns the grace period. Timing out the CLI alone leaves the
            # server waiting on background tasks and never reaches the broker.
            grace = -1
            if name == "portable-raman-orchestrator":
                grace = ORCHESTRATOR_GRACE_SECONDS
                report(f"Stopping {name}... Docker will end this service if it takes over {grace} s.")
            else:
                report(f"Stopping {name}...")
            _run([DOCKER, "stop", "--timeout", str(grace), row[1]], env, timeout=60)
            if inventory(env).get(name) != ("exited", row[1]):
                raise RuntimeError(f"Could not verify shutdown of {name}.")
            report(f"Stopped {name}.")
        require_sdk_idle()
        if running() or any(row[0] not in ("exited", "created") for row in inventory(env).values()):
            raise RuntimeError("Some Portable Raman components are still running.")
        report("Portable Raman software stopped. Shared iHub, EBL, Docker Desktop and Globus left untouched.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Show status without starting or stopping anything.")
    args = parser.parse_args()
    try:
        if args.check:
            report("Raman controller: " + ("open" if running() else "closed"))
            report("Raman SDK: " + ("in use" if running(SDK) else "idle"))
            report_pending()
            rows = inventory(local_context())
            for name in DEDICATED:
                report(f"{name}: {rows.get(name, ('absent',))[0]}")
        else:
            stop()
    except (OSError, RuntimeError, ValueError) as exc:
        report(f"Shutdown check failed. {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
