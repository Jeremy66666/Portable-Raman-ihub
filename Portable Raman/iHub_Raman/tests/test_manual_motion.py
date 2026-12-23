"""Single-axis controls exercised exclusively against the simulated Kinesis API."""

import unittest
from unittest.mock import call

from raman import motion
from tests import test_motion


X, Y, Z = (test_motion.TEST_SERIALS[a].encode() for a in "XYZ")


class ManualMotionTests(unittest.TestCase):
    def setUp(self):
        # Reuse the scanner tests' simulated DLL, cancellation event and clock.
        test_motion.MotionTests.setUp(self)
        self.m = motion.Kinesis("unused", cancel=self.event, timeout=90)
        self.addCleanup(self.m.close)
        self.dll.CC_CanHome.return_value = True
        self.dll.CC_Home.side_effect = self._home
        self.dll.CC_GetStageAxisMinPos.return_value = motion.UNSET_STAGE_LIMITS[0]
        self.dll.CC_GetStageAxisMaxPos.return_value = motion.UNSET_STAGE_LIMITS[1]
        for s in self.bits:
            self.bits[s] = 0x90300104  # initial unreferenced status on this rig
            self.counts[s] = 0
        self.message = (2, 0)
        self.m.connect()

    def _home(self, serial):
        self.bits[serial] = 0x90300500
        self.counts[serial] = 0
        return 0

    def _reference_z(self):
        self._home(Z)
        self.message = (2, 1)

    def _queue_home_after_seek(self):
        # The worker polls events before reading the in-flight status. Leave
        # one poll for the simulated seek, then deliver exactly one Homed event.
        self.dll.CC_MessageQueueSize.side_effect = [0, 1, 0, 0]

    def test_home_only_selected_axis_and_report_all(self):
        updates = []
        rows = self.m.home("Y", progress=updates.append)
        self.assertEqual(list(rows), ["X", "Y", "Z"])
        self.assertEqual([row["homed"] for row in rows.values()], [False, True, False])
        self.assertEqual(updates[-1], rows)
        self.dll.CC_CanHome.assert_called_once_with(Y)
        self.dll.CC_ClearMessageQueue.assert_called_once_with(Y)
        self.dll.CC_Home.assert_called_once_with(Y)
        self.dll.CC_StopImmediate.assert_not_called()
        self.dll.CC_MoveToPosition.assert_not_called()
        self.dll.CC_GetMotorParamsExt.assert_not_called()
        self.dll.CC_LoadSettings.assert_not_called()
        self.dll.CC_EnableChannel.assert_not_called()
        self.dll.CC_SetBacklash.assert_not_called()
        with self.assertRaisesRegex(motion.MotionError, "Read-only"):
            self.m.move("Y", 1)

    def test_transient_switch_during_home(self):
        self._queue_home_after_seek()

        def seek(serial):
            self.bits[serial] |= 0x200 | motion.HOME_CONTACT
            return 0

        def arrived(rows):
            if rows["X"]["moving"]:
                self._home(X)
                self.counts[X] = 2

        self.dll.CC_Home.side_effect = seek
        self.assertEqual(self.m.home("X", progress=arrived)["X"]["counts"], 2)
        self.dll.CC_StopImmediate.assert_not_called()

    def test_home_refused_before_issue(self):
        for bits in (0x90300105, 0x90300304, 0x90304104, 0xD0300104, 0x10300104):
            self.bits[Y] = bits
            with self.subTest(bits=bits), self.assertRaises(motion.MotionError):
                self.m.home("X")
        self.bits[Y] = 0x90300104
        self.dll.CC_CanHome.return_value = False
        with self.assertRaisesRegex(motion.MotionError, "does not support"):
            self.m.home("X")
        self.dll.CC_Home.assert_not_called()
        self.dll.CC_StopImmediate.assert_not_called()

    def test_move_completion_does_not_confirm_home(self):
        self.message = (2, 1)
        with self.assertRaisesRegex(motion.MotionError, "Unexpected motor message"):
            self.m.home("Z")
        self.dll.CC_Home.assert_called_once_with(Z)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)
        with self.assertRaisesRegex(motion.MotionError, "previous move"):
            self.m.home("X")

    def test_home_rejects_configured_range_excluding_zero(self):
        self.dll.CC_GetStageAxisMinPos.return_value = 346
        self.dll.CC_GetStageAxisMaxPos.return_value = 69110
        with self.assertRaisesRegex(motion.MotionError, "exclude zero"):
            self.m.home("Z")
        self.dll.CC_Home.assert_not_called()

    def test_failed_home_command_stops_without_retry(self):
        self.dll.CC_Home.side_effect = lambda serial: 4
        with self.assertRaisesRegex(motion.MotionError, "CC_Home failed"):
            self.m.home("Z")
        self.dll.CC_Home.assert_called_once_with(Z)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)

    def test_home_event_without_homed_bit(self):
        self.dll.CC_Home.side_effect = lambda serial: 0
        with self.assertRaisesRegex(motion.MotionError, "home reference"):
            self.m.home("X")
        self.dll.CC_StopImmediate.assert_called_once_with(X)
        self.dll.CC_Home.assert_called_once_with(X)

    def test_home_event_with_unstable_position(self):
        self._queue_home_after_seek()
        reads = iter([0, 0, 1, 12, 12])
        self.dll.CC_GetPosition.side_effect = lambda s: next(reads) if s == X else 0
        with self.assertRaisesRegex(motion.MotionError, "unstable"):
            self.m.home("X")
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_home_event_far_from_zero(self):
        self._queue_home_after_seek()

        def misaligned(rows):
            self.counts[Y] = 200

        with self.assertRaisesRegex(motion.MotionError, "confirm the Y position"):
            self.m.home("Y", progress=misaligned)
        self.dll.CC_StopImmediate.assert_called_once_with(Y)

    def test_home_stale_feedback_rejects_completion(self):
        self._queue_home_after_seek()

        def stale(rows):
            self.age = 240

        with self.assertRaisesRegex(motion.MotionError, "stale.*Y stop not confirmed"):
            self.m.home("Y", progress=stale)
        self.dll.CC_StopImmediate.assert_called_once_with(Y)

    def test_home_timeout_requires_event(self):
        def no_event(serial):
            self.clock += 91
            return 0

        self.dll.CC_MessageQueueSize.side_effect = no_event
        with self.assertRaisesRegex(motion.MotionError, "timed out"):
            self.m.home("Z")
        self.dll.CC_Home.assert_called_once_with(Z)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)

    def test_cancel_before_and_during_home(self):
        self.event.wait.return_value = True
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.m.home("Y")
        self.dll.CC_Home.assert_not_called()
        self.event.wait.side_effect = lambda delay: self.dll.CC_Home.called
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.m.home("Y")
        self.dll.CC_Home.assert_called_once_with(Y)
        self.dll.CC_StopImmediate.assert_called_once_with(Y)

    def test_manual_jog_both_directions_while_peers_unhomed(self):
        self._reference_z()
        updates = []
        rows = self.m.manual_move("Z", 0.02, (0, 1), 0, progress=updates.append)
        self.assertEqual(updates[-1], rows)
        self.assertFalse(rows["Y"]["homed"])
        self.assertEqual(rows["Z"]["counts"], 691)
        self.m.manual_move("Z", 0.01, (0, 1), 691)
        self.assertEqual(self.dll.CC_MoveToPosition.call_args_list, [call(Z, 691), call(Z, 346)])
        self.dll.CC_Home.assert_not_called()
        self.dll.CC_StopImmediate.assert_not_called()

    def test_no_implicit_home_or_out_of_range_motion(self):
        with self.assertRaisesRegex(motion.MotionError, "Home Z"):
            self.m.manual_move("Z", 0.02, (0, 1), 0)
        self._reference_z()
        for pair in (None, (0, 21), (0.1, 1), (0, 0.01), (0, float("nan")), (0, True)):
            with self.subTest(limits=pair), self.assertRaises(motion.MotionError):
                self.m.manual_move("Z", 0.02, pair, 0)
        for expected in (None, False, 0.0, 100):
            with self.subTest(expected=expected), self.assertRaises(motion.MotionError):
                self.m.manual_move("Z", 0.02, (0, 1), expected)
        for mm in (0, 1e-6, float("inf"), False, -0.1):
            with self.subTest(mm=mm), self.assertRaises(motion.MotionError):
                self.m.manual_move("Z", mm, (0, 1), 0)
        self.dll.CC_GetBacklash.return_value = 346
        with self.assertRaisesRegex(motion.MotionError, "backlash"):
            self.m.manual_move("Z", 0.999, (0, 1), 0)
        self.dll.CC_MoveToPosition.assert_not_called()
        self.dll.CC_Home.assert_not_called()

    def test_controller_limits_scale_and_switches(self):
        self._reference_z()
        for flag in (1, 2, 4, 8):
            self.bits[Z] = 0x90300500 | flag
            with self.subTest(flag=flag), self.assertRaisesRegex(motion.MotionError, "limit"):
                self.m.manual_move("Z", 0.01, (0, 1), 0)
        self._reference_z()
        self.dll.CC_GetStageAxisMinPos.return_value = 0
        with self.assertRaisesRegex(motion.MotionError, "Invalid controller"):
            self.m.manual_move("Z", 0.01, (0, 1), 0)
        self.dll.CC_GetStageAxisMaxPos.return_value = 34555
        with self.assertRaisesRegex(motion.MotionError, "exceed"):
            self.m.manual_move("Z", 0.01, (0, 2), 0)
        self.dll.CC_GetStageAxisMaxPos.return_value = 69110
        self.motor_params = 512, 67, 1
        with self.assertRaisesRegex(motion.MotionError, "calibration"):
            self.m.manual_move("Z", 0.01, (0, 1), 0)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_manual_stops_only_selected_axis_on_peer_movement(self):
        self._reference_z()

        def drift(rows):
            self.counts[X] += 10

        with self.assertRaisesRegex(motion.MotionError, "Unexpected movement"):
            self.m.manual_move("Z", 0.01, (0, 1), 0, progress=drift)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)

    def test_small_move_cannot_report_success_without_motion(self):
        self._reference_z()
        self.error_counts = -35
        with self.assertRaisesRegex(motion.MotionError, "confirm the Z position"):
            self.m.manual_move("Z", 0.001, (0, 1), 0)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)

    def test_manual_position_must_remain_in_limits(self):
        self._reference_z()
        self.error_counts = 1
        with self.assertRaisesRegex(motion.MotionError, "safe travel"):
            self.m.manual_move("Z", 34554 / 34554.96, (0, 1), 0)
        self.dll.CC_MoveToPosition.assert_called_once_with(Z, 34554)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)

    def test_manual_rounding_cannot_cross_upper_limit(self):
        self._reference_z()
        # The nearest integer target for 1 mm lies just beyond a 1 mm limit.
        with self.assertRaisesRegex(motion.MotionError, "safe travel"):
            self.m.manual_move("Z", 1, (0, 1), 0)
        self.dll.CC_MoveToPosition.assert_not_called()
        self.dll.CC_StopImmediate.assert_not_called()

    def test_manual_rejects_home_completion(self):
        self._reference_z()
        self.message = (2, 0)
        with self.assertRaisesRegex(motion.MotionError, "Unexpected motor message"):
            self.m.manual_move("Z", 0.01, (0, 1), 0)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)

    def test_manual_cancellation_between_preflight_and_command(self):
        self._reference_z()
        self.event.wait.side_effect = lambda delay: self.dll.CC_ClearMessageQueue.called
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.m.manual_move("Z", 0.01, (0, 1), 0)
        self.dll.CC_MoveToPosition.assert_not_called()
        self.dll.CC_StopImmediate.assert_not_called()

    def test_manual_cancellation_while_moving(self):
        self._reference_z()
        self.event.wait.side_effect = lambda delay: self.dll.CC_MoveToPosition.called
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.m.manual_move("Z", 0.01, (0, 1), 0)
        self.dll.CC_MoveToPosition.assert_called_once_with(Z, 346)
        self.dll.CC_StopImmediate.assert_called_once_with(Z)


if __name__ == "__main__":
    unittest.main()
