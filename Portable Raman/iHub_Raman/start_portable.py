"""Local one-click launcher for the Portable Raman project."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

import psutil

from raman.desktop import LAUNCHER, ONLINE, PROJECT, RESTORE, Signal, running, unique, usb_signals
from raman.diagnostics import viewer_running
from raman.hub_health import ensure_subscription, local_session, wait_online
from raman.start_services import ensure_services

ROOT = Path(__file__).resolve().parent
GLOBUS = Path(r"D:\PCL\Globus Connect Personal\bin\globus_connect_personal.exe")
APP = Path(sys.executable).with_name("pythonw.exe")
LOG = ROOT / "station.err.log"


def report(text):
    print(text, flush=True)


def background(args, *, stderr=subprocess.DEVNULL):
    return subprocess.Popen(args, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=stderr, close_fds=True, creationflags=(
                                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS))


def globus_running():
    return any((p.info["name"] or "").lower() == GLOBUS.name.lower()
               for p in psutil.process_iter(["name"]))


def ensure_globus():
    # Optional for a local session. Leave interactive authorization in the controller.
    if globus_running():
        return True
    if not GLOBUS.is_file():
        return False
    report("Starting Globus Connect Personal in the background...")
    background([GLOBUS, "/bg"])
    for _ in range(12):
        time.sleep(.25)
        if globus_running():
            return True
    return False


def wait_for_viewer():
    if not viewer_running():
        return
    report("Raman Spectrum Viewer is open. Verify shutdown at the instrument, then close "
           "the Viewer. Waiting up to 45 seconds for USB access...")
    deadline = time.monotonic() + 45
    while viewer_running():
        if time.monotonic() >= deadline:
            raise RuntimeError("Raman Spectrum Viewer is still open. Close it before restarting.")
        time.sleep(0.5)
    time.sleep(1)


def start_controller(*, usb_mode):
    """Only the explicit diagnostic command waits for a fresh USB result."""
    verify = usb_mode == "verify"
    with Signal(ONLINE, manual=True) as online, usb_signals() as (request, ack, done, ok):
        child = None
        started = None
        if verify:
            request.set(False)
            ack.set(False)
            done.set(False)
            ok.set(False)
        if running():
            report("Using the existing Raman controller.")
            with Signal(RESTORE) as restore:
                restore.set()
        else:
            # With no flag the desktop runs its own background check, subject to its fault lock.
            flags = {"auto": [], "skip": ["--wait-for-usb"], "verify": ["--launcher-check"]}[usb_mode]
            report("Opening the controller without USB access..." if usb_mode == "skip" else
                   "Opening the Raman controller...")
            started = time.time()
            online.set(False)
            with LOG.open("ab") as log:
                child = background([APP, "-E", "-s", "-B", "-X", "utf8", ROOT / "station.py", *flags],
                                   stderr=log)
        if verify:
            report("Waiting for a fresh USB check from the controller...")
            request.set()
        try:
            deadline = time.monotonic() + 50
            while not online.wait(300):
                if child is not None and child.poll() is not None:
                    raise RuntimeError(f"The controller closed during startup. Check {LOG}.")
                if time.monotonic() >= deadline:
                    raise RuntimeError("The controller has not connected to the Portable Raman broker. "
                                       "Check its status bar and the Docker services.")
            report("Raman controller connected to its own broker.")
            if verify:
                if not ack.wait(12000):
                    raise RuntimeError("No response to this USB request. Check the controller window.")
                deadline = time.monotonic() + 75
                while not done.wait(300):
                    if not running() or time.monotonic() >= deadline:
                        raise RuntimeError("No USB result received. Check the local controller window.")
                if not ok.wait():
                    raise RuntimeError("USB readiness not confirmed. See the controller for device, "
                                       "job or safety messages. Close any other instrument software.")
                report("USB 4/4 verified. C15471 SDK readback OFF. X, Y and Z stationary.")
            return started
        finally:
            if verify:
                request.set(False)


def launch(browser=True, *, maintenance=False):
    with unique(LAUNCHER) as first:
        if not first:
            raise RuntimeError("A Portable Raman start or stop is already in progress.")
        # Reopening iHub must not initiate USB access, even if the window closes during startup.
        if maintenance:
            usb_mode = "skip"
        elif not browser:
            usb_mode = "verify"
        elif running() or viewer_running():
            usb_mode = "skip"
        else:
            usb_mode = "auto"
        ensure_services(report)
        if usb_mode == "verify":
            wait_for_viewer()
        if not maintenance:
            try:
                ready = ensure_globus()
            except (OSError, psutil.Error):
                ready = False
            report("Globus Connect Personal is running." if ready else
                   "Globus Connect Personal unavailable. Check it before uploading.")
        with local_session() as hub:
            ensure_subscription(hub, report)
            started = start_controller(usb_mode=usb_mode)
            wait_online(hub, report, started=started)
        with Signal(ONLINE, manual=True) as online:
            if not running() or not online.wait():
                raise RuntimeError("The controller disconnected during startup. Check the station.")
        if browser and not maintenance:
            report("Opening Portable Raman in iHub. Check device readiness separately in the controller.")
            os.startfile(PROJECT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Require a fresh USB check without opening a browser tab.")
    parser.add_argument("--maintenance", action="store_true", help="Check the live broker and UI without automatic USB, Globus or browser startup.")
    args = parser.parse_args()
    try:
        launch(browser=not args.no_browser, maintenance=args.maintenance)
    except (OSError, RuntimeError, subprocess.SubprocessError, psutil.Error) as exc:
        report(f"Startup failed. {exc}")
        if not running():
            report("For local use, open 02_Start_Raman_iHub.cmd in the controller folder.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
