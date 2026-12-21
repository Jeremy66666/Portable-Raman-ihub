"""Local one-click launcher for the Portable Raman project."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

import psutil

from raman.desktop import LAUNCHER, ONLINE, PROJECT, RESTORE, Signal, running, unique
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


def start_controller(*, wait_for_usb=False):
    with Signal(ONLINE, manual=True) as online:
        child = None
        if running():
            report("Using the existing Raman controller.")
            with Signal(RESTORE) as restore:
                restore.set()
        else:
            report("Opening the controller without USB access..." if wait_for_usb else
                   "Opening the Raman controller and checking USB status...")
            flags = ["--wait-for-usb"] if wait_for_usb else []
            with LOG.open("ab") as log:
                child = background([APP, "-E", "-s", "-B", "-X", "utf8", ROOT / "station.py", *flags],
                                   stderr=log)
        deadline = time.monotonic() + 50
        while not online.wait(300):
            if child is not None and child.poll() is not None:
                raise RuntimeError(f"The controller closed during startup. Check {LOG}.")
            if time.monotonic() >= deadline:
                raise RuntimeError("The controller has not connected to the Portable Raman broker. "
                                   "Check its status bar and the Docker services.")
        report("Raman controller connected to its own broker.")


def launch(browser=True, *, maintenance=False):
    with unique(LAUNCHER) as first:
        if not first:
            report("A Portable Raman start or stop is already in progress.")
            return
        ensure_services(report)
        if maintenance:
            start_controller(wait_for_usb=True)
            return
        try:
            ready = ensure_globus()
        except (OSError, psutil.Error):
            ready = False
        report("Globus Connect Personal is running." if ready else
               "Globus Connect Personal unavailable. Check it before uploading.")
        start_controller()
        if browser:
            report("Opening the portable_Raman project...")
            os.startfile(PROJECT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Start without opening a browser tab.")
    parser.add_argument("--maintenance", action="store_true", help="Check the live broker and UI without automatic USB, Globus or browser startup.")
    args = parser.parse_args()
    try:
        launch(browser=not args.no_browser, maintenance=args.maintenance)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        report(f"Startup failed. {exc}")
        report("For local use, open 02_Start_Raman_iHub.cmd in the controller folder.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
