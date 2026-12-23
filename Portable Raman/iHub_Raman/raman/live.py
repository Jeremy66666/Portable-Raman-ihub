"""Local manual spectra with independent monitor and single-frame requests."""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from . import calibration
from .motion import COUNTS_PER_MM
from .wheel import WheelTrack
from .spectrometer import validate_integration
from .workflow import AXIS, save, timestamp


class LiveFrames:
    """One in-flight frame and at most one single-shot save. No device commands."""

    def __init__(self, folder, power, profile, position, display, notify, *, wheel=None,
                 integration_ms=100, start_monitor=False):
        self.wheel = WheelTrack(wheel) if wheel is not None else None
        self.single_position = None
        self.folder = folder
        self.power = power
        self.profile = profile
        self.axis = calibration.apply_axis(AXIS, profile)
        self.position = dict(position)
        self.display = display
        self.notify = notify
        self.lock = Lock()
        self.integration_ms = validate_integration(integration_ms)
        self.monitor_session = start_monitor
        self.monitor = start_monitor
        self.waiting = self.busy = False
        self.count = 0
        self.stop_trigger = None
        self.writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="raman-save")

    def note_stop(self, source, detail):
        """Keep the first local cause separate from any subsequent SDK error."""
        with self.lock:
            if self.stop_trigger is None:
                self.stop_trigger = dict(utc=timestamp(), source=source, detail=str(detail))

    def status(self):
        with self.lock:
            return self.monitor, self.busy

    def stable(self):
        with self.lock:
            return self.wheel is None or self.wheel.settled()

    def observe(self, rows, *, fixed=False):
        with self.lock:
            self.wheel.observe(rows, fixed=fixed)

    def toggle(self):
        with self.lock:
            if not self.busy:
                self.monitor = not self.monitor
            return self.monitor

    def single(self):
        with self.lock:
            if self.busy or (self.wheel and not self.wheel.settled()):
                return False
            if self.wheel:
                self.single_position = dict(self.wheel.encoders)
            self.waiting = self.busy = True
            return True

    def request(self):
        with self.lock:
            if self.wheel and (self.waiting or self.monitor):
                self.wheel.begin()
            if self.waiting:
                self.waiting = False
                return "single"
            return "monitor" if self.monitor else None

    def receive(self, kind, pixels, info):
        self.count += 1
        with self.lock:
            xyz = self.wheel.finish() if self.wheel else None
            if kind == "monitor" and not self.monitor:
                return
            rejected = bool(xyz and kind == "single" and (
                not self.wheel.settled() or any(item["moving"] or
                    max(abs(item[k] - self.single_position[a]) for k in ("min","max")) > 5
                    for a,item in xyz.items())))
            preview = self.monitor
            if rejected:
                self.busy = False
        if rejected:
            self.notify("Single Scan discarded because the position changed.")
            if not preview:
                return
            kind = "monitor"
        dark = self.power is None
        frame = dict(phase="dark" if dark else "manual", acquisition=kind,
                     session_id=self.folder.name, frame_index=self.count,
                     utc=timestamp(), counts=pixels, shift_cm_1=self.axis,
                     calibration=self.profile, reviewed_counts=self.position,
                     integration_ms=self.integration_ms,
                     instrument_at_open=dict(info), simulated=False,
                     optical_output_verified=False, saturated=max(pixels) >= info["saturation"])
        if not dark:
            frame.update(self.power.metadata)
        title = "Single Scan" if kind == "single" else "Live Monitor"
        title += f" #{self.count} · {self.integration_ms} ms" + (" (dark)" if dark else f" · {self.power.label}")
        if xyz:
            frame.update(manual_xyz=True, xyz_readback_counts=xyz, measured_counts=dict(self.wheel.encoders),
                         reviewed_limits_mm=self.wheel.plan.bounds())
            if any(item["moving"] for item in xyz.values()):
                title += " · Moving"
        if frame["saturated"]:
            title += " · SATURATED"
        self.display(frame, title)
        if kind == "single":
            # Never do filesystem work in the USB supervision loop.
            self.writer.submit(self._write, frame)

    def _write(self, frame):
        path = self.folder / f"single_{frame['frame_index']:06d}.json"
        try:
            save(path, frame)
        except Exception as exc:
            self.notify(f"Single Scan save failed. {exc}")
        else:
            self.notify(f"Single Scan saved to {path}")
        finally:
            with self.lock:
                self.busy = False

    def close(self):
        # The caller has already closed the detector and checked shutdown.
        self.writer.shutdown(wait=True)
        with self.lock:
            interrupted = self.busy
            self.monitor = self.waiting = self.busy = False
        if interrupted:
            self.notify("Single Scan ended before a complete frame was saved.")
