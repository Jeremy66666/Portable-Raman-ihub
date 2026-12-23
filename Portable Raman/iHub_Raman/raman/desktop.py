"""Windows session primitives shared by the launcher and the instrument GUI."""
from contextlib import contextmanager
import _winapi as win

from .start_services import PROJECT_PATH
from .devices import SPECTROMETER

PROJECT = "http://localhost:8080" + PROJECT_PATH
STATION = r"Local\PCL_Raman_" + SPECTROMETER
# Held by the device owner through USB2_uninitialize, even after a UI timeout.
SDK = r"Local\PCL_C15471_" + SPECTROMETER + "_SDK"
LAUNCHER = STATION + "_Launcher"
ONLINE = STATION + "_Online"
RESTORE = STATION + "_Restore"
USB_REQUEST = STATION + "_UsbRequest"
USB_ACK = STATION + "_UsbReceived"
USB_DONE = STATION + "_UsbDone"
USB_OK = STATION + "_UsbOk"
STOPPING = STATION + "_ShutdownLock"
STOP_REQUEST = STATION + "_ShutdownRequest"
STOP_BLOCKED = STATION + "_ShutdownBlocked"
STOP_COMPLETE = STATION + "_ShutdownComplete"


@contextmanager
def unique(name):
    # The handle lifetime also covers device release when the user closes the window.
    handle = win.CreateMutexW(0, False, name)
    existing = win.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    try:
        yield not existing
    finally:
        win.CloseHandle(handle)


def running(name=None):
    handle = win.OpenMutexW(win.SYNCHRONIZE, False, name or STATION)
    if not handle:
        return False
    win.CloseHandle(handle)
    return True


@contextmanager
def usb_signals():
    """One local diagnostic request per exclusive launcher. No remote USB commands."""
    with (Signal(USB_REQUEST) as request, Signal(USB_ACK) as ack,
          Signal(USB_DONE, manual=True) as done, Signal(USB_OK, manual=True) as ok):
        yield request, ack, done, ok


class Signal:
    """Named session event. No credentials, commands or device data cross processes."""
    def __init__(self, name, *, manual=False):
        self.handle = win.CreateEventW(0, manual, False, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        win.CloseHandle(self.handle)

    def wait(self, ms=0):
        return win.WaitForSingleObject(self.handle, ms) == win.WAIT_OBJECT_0

    def set(self, active=True):
        (win.SetEvent if active else win.ResetEvent)(self.handle)
