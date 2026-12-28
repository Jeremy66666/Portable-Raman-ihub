"""Offline tests for the local motion preview and station worker."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import ANY, patch

from raman import controller
from raman.manual import ManualCommand, prepare
from raman.motion import COUNTS_PER_MM, SERIALS, MotionError
from raman.workflow import DEMO, ID


def feedback():
    return {axis: dict(serial=serial, model="KDC101", enabled=True, homed=False,
                       moving=False, faults=[], counts=0, mm=0, backlash_counts=0)
            for axis, serial in SERIALS.items()}


class ManualPreviewTests(unittest.TestCase):
    def setUp(self):
        self.rows = feedback()
        self.rows["X"].update(homed=True, counts=34555, mm=34555 / COUNTS_PER_MM)

    def test_both_step_directions_and_absolute_target(self):
        start = self.rows["X"]["mm"]
        for key, mm, target in (("+", start + .01, 34901), ("-", start - .01, 34209), ("move", 1.5, 51832)):
            with self.subTest(key=key):
                command = prepare("X", key, self.rows, step=".01", target="1.5", low="0", high="2")
                self.assertEqual(command, ManualCommand("X", "move", 34555, mm, (0, 2)))
                self.assertIn(SERIALS["X"], command.confirmation())
                self.assertIn(f"{target:,}", command.confirmation())

    def test_home_is_independent_of_step_target_and_scan_bounds(self):
        for axis in "XYZ":
            command = prepare(axis, "home", self.rows, step="bad", target="4", low="", high="")
            self.assertIsNone(command.target_mm)
            self.assertIsNone(command.limits)
            self.assertIn(SERIALS[axis], command.confirmation())
            notice = command.confirmation().casefold()
            self.assertIn("full travel beyond manual limits", notice)
            self.assertIn("verify laser off", notice)
        with self.assertRaises(ValueError):
            ManualCommand("Y", "home", 0, 1, (0, 2)).validate(self.rows)

    def test_bad_input_unhomed_position_and_limit_guards(self):
        for step in ("", "0", "-1", "nan", "inf", "0.000001"):
            with self.subTest(step=step), self.assertRaises(ValueError):
                prepare("X", "+", self.rows, step=step, low="0", high="2")
        for target in ("", "nan", "inf", "1", "-0.1", "2.1"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                prepare("X", "move", self.rows, target=target, low="0", high="2")
        for low, high in (("", ""), ("nan", "2"), ("2", "1"), ("-1", "2"),
                          ("0", "25"), ("1.1", "2")):
            with self.subTest(low=low, high=high), self.assertRaises((ValueError, MotionError)):
                prepare("X", "move", self.rows, target="1.5", low=low, high=high)
        with self.assertRaisesRegex(ValueError, "Home Y"):
            prepare("Y", "+", self.rows, step=".01", low="0", high="2")
        self.rows["X"]["backlash_counts"] = 10
        with self.assertRaisesRegex(MotionError, "backlash"):
            prepare("X", "move", self.rows, target="1.9999", low="0", high="2")

    def test_invalid_mapping_fault_or_busy_axis_prevents_home(self):
        for change in (dict(serial="other"), dict(model="unknown"), dict(enabled=False),
                       dict(faults=["Controller fault"]), dict(moving=True)):
            rows = feedback()
            rows["Y"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                prepare("Z", "home", rows)
        with self.assertRaises(ValueError):
            prepare("A", "home", self.rows)


class ManualWorkerTests(unittest.TestCase):
    def setUp(self):
        self.motor = self.enterContext(patch.object(controller, "Kinesis"))
        self.stage = self.motor.return_value.__enter__.return_value
        self.sensor = self.enterContext(patch.object(controller, "Spectrometer"))
        self.device = self.sensor.return_value.__enter__.return_value
        self.device.info = dict(model=ID[0], serial=ID[1], pixels=2048, adc_bits=16, laser_enabled=False)
        no_access = AssertionError("Unexpected USB, scan or upload request")
        self.inspect = self.enterContext(patch.object(controller, "inspect", side_effect=no_access))
        self.acquire = self.enterContext(patch.object(controller, "acquire", side_effect=no_access))
        self.position = self.enterContext(patch.object(controller.reference, "read_manual_position",
                                                       side_effect=no_access))
        self.upload = self.enterContext(patch.object(controller.transfer, "upload", side_effect=no_access))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctl = controller.Controller(folder / "sessions")
        self.ctl.usb = dict(usb_ok=True, axes=feedback())
        self.ctl.last_probe = time.monotonic()
        self.home = prepare("Y", "home", self.ctl.usb["axes"])
        self.addCleanup(self.finish)

    def finish(self):
        if self.ctl.active:
            self.ctl.stop()
        if hasattr(self.ctl, "thread"):
            self.ctl.thread.join(5)
            self.assertFalse(self.ctl.thread.is_alive())
        self.device.capture.assert_not_called()
        self.inspect.assert_not_called()
        self.acquire.assert_not_called()
        self.position.assert_not_called()
        self.upload.assert_not_called()

    def joined(self, state):
        self.ctl.thread.join(5)
        self.assertFalse(self.ctl.active)
        self.assertIsNone(self.ctl.motion_axis)
        self.assertEqual(self.ctl.motion_rows, {})
        result = self.ctl.snapshot()
        self.assertEqual(result["state"], state, result["message"])
        return result

    def test_one_axis_home_then_step_uses_the_final_readback(self):
        self.ctl.report(simulated=True, total=4, point=4, session_id="old")
        rows = feedback()
        rows["Y"].update(homed=True, counts=1, mm=1 / COUNTS_PER_MM)
        self.stage.home.return_value = rows
        self.assertEqual(self.ctl.manual(self.home)["state"], "HOMING")
        state = self.joined("IDLE")
        self.assertEqual((state["simulated"], state["point"], state["session_id"]), (False, 0, ""))
        self.stage.home.assert_called_once_with("Y", progress=ANY)
        self.stage.manual_move.assert_not_called()
        self.assertTrue(self.ctl.usb["axes"]["Y"]["homed"])
        self.assertFalse(self.ctl.usb["axes"]["X"]["homed"])
        step = prepare("Y", "+", self.ctl.usb["axes"], step=".01", low="0", high="2")
        final = feedback()
        final["Y"].update(homed=True, counts=347, mm=347 / COUNTS_PER_MM)
        self.stage.manual_move.return_value = final
        self.assertEqual(self.ctl.manual(step)["state"], "MOVING")
        self.joined("IDLE")
        self.stage.manual_move.assert_called_once_with("Y", step.target_mm, (0, 2), 1, progress=ANY)
        self.assertEqual(self.ctl.usb["axes"]["Y"]["counts"], 347)
        self.assertGreater(self.ctl.last_probe, 0)

    def test_stale_missing_changed_or_armed_station_never_opens_devices(self):
        for stamp, ok in ((0, True), (time.monotonic()-301, True), (time.monotonic(), False)):
            self.ctl.last_probe = stamp
            self.ctl.usb["usb_ok"] = ok
            with self.assertRaisesRegex(RuntimeError, "Check USB"):
                self.ctl.manual(self.home)
        self.ctl.usb["usb_ok"] = True
        self.ctl.usb["axes"]["Y"]["counts"] = 123
        with self.assertRaisesRegex(ValueError, "position changed"):
            self.ctl.manual(self.home)
        self.ctl.approval = ("code", time.monotonic()+60, DEMO, {})
        with self.assertRaisesRegex(RuntimeError, "approval"):
            self.ctl.manual(self.home)
        self.motor.assert_not_called()
        self.sensor.assert_not_called()

    def test_laser_off_readback_required_before_home(self):
        self.device.info["laser_enabled"] = True
        self.ctl.manual(self.home)
        self.assertIn("laser OFF", self.joined("ERROR")["message"])
        self.stage.home.assert_not_called()
        self.stage.manual_move.assert_not_called()
        self.assertFalse(self.ctl.last_probe)

    def test_failed_home_is_never_retried(self):
        self.stage.home.side_effect = MotionError("Home feedback missing.")
        self.ctl.manual(self.home)
        self.assertIn("feedback missing", self.joined("ERROR")["message"])
        with self.assertRaisesRegex(RuntimeError, "Check USB"):
            self.ctl.manual(self.home)
        self.stage.home.assert_called_once()

    def test_progress_exclusion_and_stop(self):
        entered = threading.Event()
        def block(axis, *, progress):
            rows = feedback()
            rows[axis].update(counts=99, moving=True)
            progress(rows)
            entered.set()
            if not self.motor.call_args.kwargs["cancel"].wait(5):
                raise AssertionError("Stop did not reach the stage.")
            raise MotionError("Motion cancelled.")
        self.stage.home.side_effect = block
        self.ctl.manual(self.home)
        self.assertTrue(entered.wait(3))
        self.assertEqual(self.ctl.motion_axis, "Y")
        self.assertEqual(self.ctl.motion_rows["Y"]["counts"], 99)
        self.assertEqual(self.ctl.usb["axes"]["Y"]["counts"], 0)
        for start in (lambda: self.ctl.manual(self.home), self.ctl.check, self.ctl.dark,
                      self.ctl.check_manual_position, lambda: self.ctl.review_home(DEMO)):
            with self.assertRaisesRegex(RuntimeError, "active"):
                start()
        self.motor.assert_called_once()
        self.sensor.assert_called_once()
        self.assertEqual(self.ctl.stop()["state"], "STOPPING")
        self.joined("STOPPED")
        self.assertFalse(self.ctl.last_probe)
