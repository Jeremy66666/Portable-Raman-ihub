"""Replay the station's KDC101 status pattern against a fake DLL. No USB."""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from raman import manual, motion, workflow
from tests import test_motion
from tests.test_workflow import FastCancel


CONFIG = dict(soft_mode=1, cw_hardware=2, ccw_hardware=2,
              cw_position=103665, ccw_position=34555, home_direction=2,
              home_switch=1, home_velocity=772970, home_offset=10366)
X, Y, Z = (test_motion.TEST_SERIALS[a].encode() for a in "XYZ")


class QtCompatibilityTests(unittest.TestCase):
    def setUp(self):
        test_motion.MotionTests.setUp(self)
        self.config = {a: CONFIG.copy() for a in "XYZ"}
        self.enterContext(patch.object(motion, "read_configuration",
                                       side_effect=lambda *_: self.config.copy()))
        self.dll.CC_GetStageAxisMinPos.return_value = motion.UNSET_STAGE_LIMITS[0]
        self.dll.CC_GetStageAxisMaxPos.return_value = motion.UNSET_STAGE_LIMITS[1]
        for s in self.bits:
            self.bits[s] = 0x90300504
            self.counts[s] = 0
        self.stage = self.enterContext(motion.Kinesis("mock", cancel=self.event))

    def test_home_with_a_real_switch_indication_remains_blocked(self):
        for flag in (1, 2, 3):
            self.bits[X] = 0x90300504 | flag
            rows = self.stage.status()
            self.assertEqual(motion.active_limits(rows), ["X"])
            self.assertEqual(motion.software_limits(rows), [])
            self.assertIn("hardware limit", " ".join(rows["X"]["issues"]))
            self.assertIn("Ignore mode", " ".join(rows["Y"]["warnings"]))
            with self.assertRaisesRegex(ValueError, "hardware limit"):
                manual.prepare("Z", "+", rows, step=".01", low="0", high="1")
            with self.assertRaisesRegex(motion.MotionError, "hardware limit"):
                self.stage.home("X")
            with self.assertRaisesRegex(motion.MotionError, "hardware limit"):
                self.stage.manual_move("Z", .01, (0, 1), 0)
        self.dll.CC_Home.assert_not_called()
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_unverified_and_stop_modes_still_block(self):
        row = self.stage.status()["Z"]
        for change in [dict(soft_mode=n) for n in (0, 2, 3, 0x81, 0x82, 0x83)] + [
                dict(error="read failed"), dict(cw_hardware=1), dict(ccw_hardware=0),
                dict(home_velocity=0), dict(home_direction=0), dict(home_switch=9),
                dict(cw_position=34555), dict(ccw_position=0xFFFFFFFF),
                dict(soft_mode=True), dict(cw_position=None)]:
            with self.subTest(change=change):
                self.assertTrue(motion.software_limit_blocks(
                    dict(row, controller_configuration=dict(CONFIG, **change))))
        for change in (dict(status_bits=0x9030050C), dict(model="unknown"),
                       dict(travel_mode=2), dict(serial="other"), dict(controller_configuration={})):
            self.assertTrue(motion.software_limit_blocks(dict(row, **change)))
        self.config["Z"]["soft_mode"] = 2
        with self.assertRaisesRegex(ValueError, "limit"):
            manual.prepare("Z", "+", self.stage.status(), step=".01", low="0", high="1")
        with self.assertRaisesRegex(motion.MotionError, "limit"):
            self.stage.manual_move("Z", .01, (0, 1), 0)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_preview_and_worker_use_same_limits_and_absolute_command(self):
        rows = self.stage.status()
        with self.assertRaisesRegex(motion.MotionError, "Read-only"):
            self.stage.move("Z", .01)
        with self.assertRaisesRegex(motion.MotionError, "safe travel"):
            self.stage.manual_move("Z", .02, (0, .01), 0)
        self.dll.CC_MoveToPosition.assert_not_called()
        cmd = manual.prepare("Z", "+", rows, step=".01", low="0", high="1")
        self.stage.manual_move(cmd.axis, cmd.target_mm, cmd.limits, cmd.expected_counts)
        self.dll.CC_MoveToPosition.assert_called_once_with(Z, 346)
        self.dll.CC_GetNextMessage.assert_called_once()
        self.dll.CC_Home.assert_not_called()
        self.dll.CC_SetLimitSwitchParams.assert_not_called()
        self.dll.CC_SetBacklash.assert_not_called()

    def test_one_home_then_qt_settle_delay(self):
        self.bits[Z] = 0x90300104
        self.message = (2, 0)
        self.dll.CC_CanHome.return_value = True
        def home(serial):
            self.bits[serial] = 0x90300504
            return 0
        self.dll.CC_Home.side_effect = home
        self.event.wait.reset_mock()
        self.assertTrue(self.stage.home("Z")["Z"]["homed"])
        self.event.wait.assert_any_call(.5)
        self.dll.CC_Home.assert_called_once_with(Z)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_switch_after_start_causes_immediate_stop(self):
        def contact(serial, target):
            self.bits[X] |= 1
            return 0
        self.dll.CC_MoveToPosition.side_effect = contact
        with self.assertRaisesRegex(motion.MotionError, "hardware limit"):
            self.stage.manual_move("Z", .01, (0, 1), 0)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)

    def test_search_driver_locks_xy_and_monitors_drift(self):
        self.stage.close()
        with motion.Kinesis("mock", {"Z": (0., 1.)}, self.event, locked_xy={"X":0,"Y":0}) as stage:
            for a in "XY":
                with self.assertRaisesRegex(motion.MotionError,"locked"):
                    stage.move(a,.01)
            with self.assertRaisesRegex(motion.MotionError,"scan session"):
                stage.home("Z")
            self.dll.CC_GetBacklash.return_value = 1
            with self.assertRaisesRegex(motion.MotionError,"backlash"):
                stage.move("Z",.01)
            self.dll.CC_GetBacklash.return_value = 0
            with self.assertRaisesRegex(motion.MotionError,"safe travel"):
                stage.move("Z",1.01)
            self.dll.CC_MoveToPosition.assert_not_called()
            def drift(serial,target):
                self.counts[serial] = target
                self.counts[Y] += 6
                return 0
            self.dll.CC_MoveToPosition.side_effect = drift
            with self.assertRaisesRegex(motion.MotionError,"Locked Y"):
                stage.move("Z",.01)
            self.dll.CC_StopImmediate.assert_called_once_with(Z)
            self.dll.CC_MoveToPosition.assert_called_once_with(Z,346)
            self.dll.CC_Home.assert_not_called()

    def test_silicon_focus_through_mock_kinesis_and_synthetic_detector(self):
        self.stage.close()
        plan = replace(workflow.DEMO, nx=1, ny=1, focus_mode="silicon")
        for axis in "XYZ":
            serial = motion.SERIALS[axis].encode()
            self.counts[serial] = round(plan.origin[axis] * motion.COUNTS_PER_MM)
            self.bits[serial] = 0x90300508
        cancel = FastCancel()
        stage = motion.Kinesis("mock", plan.limits, cancel)
        sensor = workflow.SiliconDemoSensor(workflow.DemoStage(plan))
        sensor.info.update(model=workflow.ID[0], serial=workflow.ID[1],
                           laser_enabled=False, adc_bits=16, pixels=2048)
        synthetic = sensor.capture
        def capture(*, dark):
            sensor.stage.pos = stage.positions()
            return synthetic(dark=dark)
        sensor.capture = capture
        frames = []
        def report(**event):
            if "frame" in event:
                frames.append(event["frame"])
        with tempfile.TemporaryDirectory() as tmp, patch.object(workflow, "Spectrometer", side_effect=AssertionError):
            workflow.acquire(Path(tmp)/"mock", plan, False, cancel, report, hardware=(stage, sensor))
        self.assertEqual([f["phase"] for f in frames], ["coarse"]*5 + ["fine"]*5 + ["point"])
        self.assertTrue(frames[-1]["silicon"]["detected"])
        self.assertAlmostEqual(frames[-1]["position_mm"]["Z"], 4.02, delta=.001)
        self.assertEqual(self.counts[Z], round(plan.clearance * motion.COUNTS_PER_MM))
        self.assertTrue(self.dll.CC_MoveToPosition.called)
        self.assertTrue(all(c.args[0] == Z for c in self.dll.CC_MoveToPosition.call_args_list))
        self.dll.CC_Home.assert_not_called()
