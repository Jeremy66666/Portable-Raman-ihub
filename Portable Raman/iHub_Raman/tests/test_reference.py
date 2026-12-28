"""Stationary preflight requirements shared by manual control and recovery."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from raman import controller, motion, reference, workflow
from raman.spectrometer import Power
from station import Station


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctl = controller.Controller(self.base / "sessions")
        self.motor = self.enterContext(patch.object(reference, "Kinesis"))
        self.sensor = self.enterContext(patch.object(reference, "Spectrometer"))
        self.axes = {a:dict(model="KDC101", serial=s, homed=False, moving=False, enabled=True,
                            faults=[], counts=123, age_ms=10, status_bits=0x80000000)
                     for a,s in reference.SERIALS.items()}
        info = dict(model=workflow.ID[0], serial=workflow.ID[1], laser_enabled=False,
                    pixels=2048, adc_bits=16, saturation=65535)
        self.ctl.usb = dict(axes=self.axes, sensor=info, usb_ok=True)
        self.ctl.last_probe = time.monotonic()
        self.upload = self.enterContext(patch.object(controller.transfer,"upload"))
        self.addCleanup(self.finish)

    def finish(self):
        if hasattr(self.ctl, "thread"):
            self.ctl.thread.join(5)
            self.assertFalse(self.ctl.thread.is_alive())
        self.motor.assert_not_called()
        self.sensor.assert_not_called()
        self.upload.assert_not_called()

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
        with self.assertRaisesRegex(RuntimeError, "X controller hardware limit active"):
            self.ctl.reference_ready()
        with self.assertRaisesRegex(RuntimeError, "Hardware limit"):
            self.ctl.review_home(workflow.DEMO)

    def test_controller_software_limit_blocks_approval(self):
        self.axes["Y"].update(homed=True, status_bits=0x90300504)
        with patch.object(controller, "inspect", return_value=dict(self.ctl.usb, errors=[])):
            self.ctl.check()
            self.ctl.thread.join(5)
        self.assertIn("limit flags: Y", self.ctl.snapshot()["message"])
        with self.assertRaisesRegex(RuntimeError, "limit flags"):
            self.ctl.review_home(workflow.DEMO)

    def test_controller_recheck(self):
        counts = reference.stationary(self.axes)
        near = dict(self.axes, Z=dict(self.axes["Z"], counts=counts["Z"] + 5))
        self.assertEqual(reference.stationary(near, counts)["Z"], counts["Z"] + 5)
        changed = dict(self.axes, Z=dict(self.axes["Z"], counts=counts["Z"] + 6))
        with self.assertRaisesRegex(RuntimeError, "Z position changed"):
            reference.stationary(changed, counts)

    def test_stale_or_moving_refused(self):
        for change in [dict(moving=True), dict(age_ms=1000), dict(faults=["fault"]),dict(enabled=False)]:
            with patch.dict(self.axes["Z"],change), self.assertRaises(RuntimeError):
                self.ctl.reference_ready()
        self.ctl.reference_ready()
        self.ctl.last_probe -= 301
        with self.assertRaisesRegex(RuntimeError, "Check USB"):
            self.ctl.reference_ready()

    def test_wrong_serial_blocked(self):
        self.ctl.usb["sensor"]["serial"] = "wrong"
        with self.assertRaisesRegex(RuntimeError, "serial number"):
            self.ctl.reference_ready()

    def manual_review(self):
        """Use the completed USB snapshot and the real approval logic, without Tk or USB."""
        worker = self.enterContext(patch.object(self.ctl, "thread", create=True))
        worker.is_alive.return_value = False
        app = Station.__new__(Station)
        app.ctl = self.ctl
        app.power, app.integration = Mock(), Mock()
        app.power.get.return_value = Power.MIDDLE.label
        app.integration.get.return_value = "321"
        app.laser, app.ld_btn = Mock(), Mock()
        app.pending_review = app.review_panel = app.wheel_limits = None
        app.laser_ready = None
        app.laser_deadline = time.monotonic() + 30
        app.local_window = Mock(return_value=True)
        app.start_manual = Mock()
        return app

    def test_unhomed_manual_review_keeps_laser_off(self):
        app = self.manual_review()
        app.review_laser_on(Power.MIDDLE, 321)
        self.assertIn("Not homed", app.laser.append.call_args.args[0])
        self.assertIsNone(app.laser_deadline)
        self.assertIsNone(app.laser_ready)
        app.ld_btn.state.assert_called_with(["disabled"])
        app.laser_on()
        app.start_manual.assert_not_called()

    def prepare_approval(self):
        lo, hi = motion.UNSET_STAGE_LIMITS
        for row in self.axes.values():
            row.update(homed=True, mm=row["counts"] / motion.COUNTS_PER_MM,
                       status_bits=0x90300500, controller_limits_set=False,
                       controller_configuration=motion.Z_HOME_PROFILE.copy(),
                       stage_min_counts=lo, stage_max_counts=hi, travel_mode=1, issues=[])
        app = self.manual_review()
        app.review_laser_on(Power.MIDDLE, 321)
        self.assertIsNotNone(app.laser_ready)
        self.assertIs(app.laser_ready.usb, self.ctl.usb)
        self.assertEqual(app.laser_ready.ms, 321)
        self.assertIs(app.laser_ready.reviewed[2], Power.MIDDLE)
        app.start_manual.assert_not_called()
        return app

    def test_off_cancels_approval_before_explicit_on(self):
        app = self.prepare_approval()
        app.end_manual()
        self.assertIsNone(app.laser_ready)
        self.assertIsNone(app.laser_deadline)
        app.ld_btn.state.assert_called_with(["disabled"])
        app.laser_on()
        app.start_manual.assert_not_called()

    def test_new_usb_snapshot_invalidates_manual_approval(self):
        app = self.prepare_approval()
        self.ctl.usb = self.ctl.usb.copy()
        with self.assertRaisesRegex(RuntimeError, "Approval expired"):
            app.laser_on()
        self.assertIsNone(app.laser_ready)
        app.laser_on()
        app.start_manual.assert_not_called()
