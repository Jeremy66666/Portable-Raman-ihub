"""Stationary acquisition with mocked instruments only."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import call, Mock, patch

from raman import controller, reference, workflow
from raman.spectrometer import Power
from raman.ihub import Raman
from station import Station


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctl = controller.Controller(self.base)
        self.motor = self.enterContext(patch.object(reference, "Kinesis"))
        self.sensor = self.enterContext(patch.object(reference, "Spectrometer"))
        self.stage = self.motor.return_value.__enter__.return_value
        self.spec = self.sensor.return_value.__enter__.return_value
        self.spec.info = dict(model=workflow.ID[0], serial=workflow.ID[1], laser_enabled=False,
                              pixels=2048, adc_bits=16, saturation=65535)
        self.spec.last_steps = []
        self.spec.capture.side_effect = [[1200]*2048, [1202]*2048]
        self.axes = {a:dict(model="KDC101", serial=s, homed=False, moving=False, enabled=True,
                            faults=[], counts=123, age_ms=10, status_bits=0x80000000)
                     for a,s in reference.SERIALS.items()}
        self.stage.status.return_value = self.axes
        self.ctl.usb = dict(axes=self.axes, sensor=self.spec.info.copy(), usb_ok=True)
        self.ctl.last_probe = time.monotonic()
        self.upload = self.enterContext(patch.object(controller.transfer,"upload"))
        self.addCleanup(self.finish)

    def finish(self):
        if hasattr(self.ctl, "thread"):
            self.ctl.thread.join(5)
            self.assertFalse(self.ctl.thread.is_alive())
        self.stage.move.assert_not_called()
        self.stage.home.assert_not_called()
        self.stage.manual_move.assert_not_called()
        self.upload.assert_not_called()

    def run_check(self, state):
        self.ctl.silicon_check(self.ctl.reference_ready())
        self.ctl.thread.join(5)
        result = self.ctl.snapshot()
        self.assertEqual(result["state"], state, result)
        self.assertFalse(result["simulated"])
        self.assertEqual(result["destination"], "")
        return self.base/"silicon_checks"/result["session_id"]

    def test_usb_limit_overrides_homed_feedback(self):
        for axis, row in self.axes.items():
            row.update(homed=True, status_bits=0x90300505 if axis == "X" else 0x90300504)
        info = dict(self.ctl.usb, errors=[])
        with patch.object(controller, "inspect", return_value=info):
            self.ctl.check()
            self.ctl.thread.join(5)
        state = self.ctl.snapshot()
        self.assertEqual(state["state"], "LIMIT_ACTIVE")
        self.assertIn("Hardware limit active: X", state["message"])
        with self.assertRaisesRegex(RuntimeError, "X controller"):
            self.ctl.reference_ready()
        with self.assertRaisesRegex(RuntimeError, "Hardware limit"):
            self.ctl.approve(workflow.DEMO)
        self.motor.assert_not_called()
        self.sensor.assert_not_called()

    def test_controller_software_limit_blocks_approval(self):
        self.axes["Y"].update(homed=True, status_bits=0x90300504)
        with patch.object(controller, "inspect", return_value=dict(self.ctl.usb, errors=[])):
            self.ctl.check()
            self.ctl.thread.join(5)
        self.assertIn("limit flags: Y", self.ctl.snapshot()["message"])
        with self.assertRaisesRegex(RuntimeError, "limit flags"):
            self.ctl.approve(workflow.DEMO)
        self.motor.assert_not_called()
        self.sensor.assert_not_called()

    def test_single_pair_is_local_only(self):
        folder = self.run_check("REFERENCE_SAVED")
        self.assertEqual(self.spec.capture.call_args_list, [call(dark=True),call(dark=False)])
        self.assertFalse(json.loads((folder/"screening.json").read_text())["detected"])
        self.assertEqual(json.loads((folder/"stationary.json").read_text())["counts"], [1202]*2048)
        self.assertEqual(json.loads((folder/"dark.json").read_text())["counts"], [1200]*2048)
        self.assertEqual(self.ctl.display_kind, "Stationary Si check")
        self.assertFalse(hasattr(Raman, "silicon_check"))
        with self.assertRaises(RuntimeError):
            self.ctl.retry(folder)
        with self.assertRaises(RuntimeError):
            self.ctl.reference_ready()

    def test_saturated_baseline(self):
        self.spec.capture.side_effect = [[65535]*2048]
        folder = self.run_check("ERROR")
        self.spec.capture.assert_called_once_with(dark=True)
        self.assertFalse((folder/"stationary.json").exists())

    def test_cancel_between_frames(self):
        def stop(*, dark):
            self.assertTrue(dark)
            self.ctl.stop()
            return [1200]*2048
        self.spec.capture.side_effect = stop
        self.run_check("STOPPED")
        self.spec.capture.assert_called_once_with(dark=True)

    def test_controller_recheck(self):
        self.stage.status.side_effect = [self.axes, dict(self.axes,Z=dict(self.axes["Z"], counts=500))]
        self.run_check("ERROR")
        self.spec.capture.assert_called_once_with(dark=True)

    def test_exposure_error_no_retry(self):
        def fail(*,dark):
            if dark:
                return [1200]*2048
            self.ctl.stop()
            raise RuntimeError("OFF unconfirmed")
        self.spec.capture.side_effect = fail
        self.run_check("ERROR")
        self.assertIn("OFF unconfirmed",self.ctl.snapshot()["message"])
        self.assertEqual(self.spec.capture.call_count,2)

    def test_stale_or_moving_refused(self):
        for change in [dict(moving=True), dict(age_ms=1000), dict(faults=["fault"]),dict(enabled=False)]:
            with patch.dict(self.axes["Z"],change), self.assertRaises(RuntimeError):
                self.ctl.reference_ready()
        reviewed = self.ctl.reference_ready()
        self.ctl.last_probe -= 301
        with self.assertRaises(RuntimeError):
            self.ctl.silicon_check(reviewed)
        self.motor.assert_not_called()
        self.sensor.assert_not_called()

    def test_wrong_serial_blocked(self):
        self.spec.info["serial"] = "wrong"
        self.run_check("ERROR")
        self.spec.capture.assert_not_called()

    def test_cancel_is_default(self):
        app=Mock(ctl=self.ctl, power_pending_reset=False)
        app.power.get.return_value=Power.MIDDLE.label
        with patch("station.messagebox.askokcancel",return_value=False) as confirm:
            self.assertIsNone(Station.review_laser_on(app))
        self.assertEqual(confirm.call_args.kwargs["default"],"cancel")
        self.assertIn(Power.MIDDLE.label,confirm.call_args.args[1])
        app.power.set.assert_called_once_with(Power.LOW.label)
        self.sensor.assert_not_called()
        self.motor.assert_not_called()
