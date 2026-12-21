"""Unit tests with a simulated C API. No DLL or hardware access."""

import unittest
from unittest.mock import Mock, patch

from raman import motion

TEST_SERIALS = {"X": "27000001", "Y": "27000002", "Z": "27000003"}


class MotionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(motion.SERIALS, TEST_SERIALS))
        self.dll = api = Mock()
        self.counts = {s.encode(): 34555 for s in motion.SERIALS.values()}
        self.detected = b",".join(self.counts) + b","
        self.age = 20
        self.bits = {s: 0x80000400 for s in self.counts}
        self.event = Mock()
        self.event.wait.return_value = False
        self.clock = 0
        self.message = (2, 1)
        self.error_counts = 0
        # Synthetic SDK parameters giving exactly 34,554.96 encoder counts/mm.
        self.motor_params = 512, 67.49015625, 1

        def listing(buf, size, kind):
            self.assertEqual(kind, 27)
            buf.value = self.detected
            return 0

        def info(serial, model, *args):
            model.value = b"KDC101"
            return 0

        def fresh(serial, pointer):
            pointer._obj.value = self.age
            return True

        def params(serial, *args):
            for ptr, value in zip(args, self.motor_params):
                ptr._obj.value = value
            return 0

        def move(serial, target):
            self.counts[serial] = target + self.error_counts
            return 0

        def message(serial, mt, mi, data):
            mt._obj.value, mi._obj.value = self.message
            return True

        api.TLI_BuildDeviceList.return_value = 0
        api.TLI_GetDeviceListByTypeExt.side_effect = listing
        api.CC_Open.return_value = 0
        api.CC_StartPolling.return_value = True
        api.CC_RequestSettings.return_value = 0
        api.CC_GetHardwareInfo.side_effect = info
        api.CC_TimeSinceLastMsgReceived.side_effect = fresh
        api.CC_GetStatusBits.side_effect = self.bits.__getitem__
        api.CC_GetPosition.side_effect = self.counts.__getitem__
        api.CC_GetStageAxisMinPos.return_value = 0
        api.CC_GetStageAxisMaxPos.return_value = 863874  # 25 mm
        api.CC_GetMotorTravelMode.return_value = 1
        api.CC_GetMotorParamsExt.side_effect = params
        api.CC_GetBacklash.return_value = 0
        api.CC_MoveToPosition.side_effect = move
        api.CC_MessageQueueSize.return_value = 1
        api.CC_GetNextMessage.side_effect = message
        api.CC_StopImmediate.return_value = 0
        fake_time = Mock()
        fake_time.monotonic.side_effect = lambda: self.clock
        for p in (patch.object(motion, "_load", return_value=api),
                  patch.object(motion, "time", fake_time)):
            p.start()
            self.addCleanup(p.stop)
        self.limits = {a: [0.5, 2.0] for a in "XYZ"}
        self.m = motion.Kinesis("unused", self.limits, self.event)
        self.addCleanup(self.m.close)

    def test_enumeration_no_open(self):
        self.assertEqual(self.m.enumerate(), ["27000001", "27000002", "27000003"])
        self.dll.CC_Open.assert_not_called()
        self.detected = b"27000001,27000003,27111111,"
        with self.assertRaisesRegex(motion.MotionError, "27000002"):
            self.m.connect()
        self.dll.CC_Open.assert_not_called()

    def test_connection_read_only(self):
        with motion.Kinesis("unused", cancel=self.event) as m:
            self.assertTrue(m.status()["Y"]["homed"])
            self.assertEqual(m.positions(), {a: 34555 / 34554.96 for a in "XYZ"})
            with self.assertRaisesRegex(motion.MotionError, "Read-only mode"):
                m.move("Z", 1.05)
        self.assertEqual(self.dll.CC_StopPolling.call_count, 3)
        self.assertEqual(self.dll.CC_Close.call_count, 3)
        for name in ("CC_Home", "CC_EnableChannel", "CC_MoveToPosition",
                     "CC_StopImmediate", "CC_LoadSettings", "CC_SetBacklash"):
            getattr(self.dll, name).assert_not_called()

    def test_observed_ignore_mode_does_not_hide_x_contact(self):
        config = {a:dict(soft_mode=1,home_offset=10366) for a in motion.SERIALS}
        with patch.object(motion,"read_configuration",return_value=config):
            self.m.connect()
        for axis,s in motion.SERIALS.items():
            self.bits[s.encode()] = 0x90300505 if axis=="X" else 0x90300504
        rows = self.m.status()
        self.assertEqual(motion.active_limits(rows),["X"])
        self.assertEqual(motion.software_limits(rows),list("XYZ"))
        for row in rows.values():
            self.assertIn("mode Ignore"," ".join(row["issues"]))
            self.assertNotIn("software limit active"," ".join(row["issues"]))
        with self.assertRaisesRegex(motion.MotionError,"hardware limit"):
            self.m.move("Z",1.05)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_old_stationary_feedback_stops_scan(self):
        self.m.connect()
        self.age = motion.POLL_MS*2
        with self.assertRaisesRegex(motion.MotionError,"stale"):
            self.m.move("Z",1.05)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_partial_open_failure_closes_all_open_handles(self):
        self.dll.CC_StartPolling.side_effect = [True, False]
        with self.assertRaises(motion.MotionError):
            self.m.connect()
        self.dll.CC_StopPolling.assert_called_once_with(b"27000001")
        self.assertEqual(self.dll.CC_Close.call_count, 2)

    def test_interlock_checks_all_axes(self):
        self.m.connect()
        for bits in (0x80000000, 0x400, 0x80000420, 0x80000401, 0x80000404, 0x80000408, 0x80000600,
                     0x80004400, 0xC0000400):
            self.bits[b"27000002"] = bits
            with self.assertRaises(motion.MotionError):
                self.m.move("Z", 1.05)
        self.bits[b"27000002"] = 0x80000400
        self.age = 900
        with self.assertRaisesRegex(motion.MotionError, "USB"):
            self.m.move("Z", 1.05)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_limits_reject_without_clamping(self):
        self.m.connect()
        for mm in (float("nan"), float("inf"), True, -1, 0.49, 2.01):
            with self.assertRaises(motion.MotionError):
                self.m.move("X", mm)
        self.dll.CC_GetBacklash.return_value = 346
        with self.assertRaisesRegex(motion.MotionError, "backlash"):
            self.m.move("Y", 1.999)
        self.dll.CC_GetStageAxisMaxPos.return_value = 0
        with self.assertRaises(motion.MotionError):
            self.m.move("Y", 1.23)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_unset_limits_observed_on_kdc101(self):
        self.dll.CC_GetStageAxisMinPos.return_value = -2147483648
        self.dll.CC_GetStageAxisMaxPos.return_value = 2147483647
        for s in self.counts:
            self.counts[s] = 0
            self.bits[s] = 2419065092
        self.motor_params = 1, 1, 1
        with motion.Kinesis("unused", cancel=self.event) as m:
            row = m.status()["X"]
            self.assertFalse(row["homed"])
            self.assertFalse(row["ready"])
            self.assertFalse(row["controller_limits_set"])
            self.assertIsNone(row["min_mm"])
            self.assertIsNone(row["max_mm"])
            self.assertIsNone(row["sdk_motor_params"]["counts_per_unit"])
            self.assertIn("Controller travel limits are unset", " ".join(row["warnings"]))
            for s in self.counts:
                self.bits[s] |= 0x400
                self.counts[s] = 34555
            self.assertFalse(m.status()["X"]["ready"])
            with self.assertRaisesRegex(motion.MotionError, "Read-only mode"):
                m.move("Z", 1.02)
        self.m.connect()
        with self.assertRaisesRegex(motion.MotionError, "software limit"):
            self.m.check_ready()
        self.dll.CC_MoveToPosition.assert_not_called()
        # Only a new controller readback with the software limit cleared can pass.
        for s in self.counts:
            self.bits[s] &= ~0xC
        self.assertTrue(self.m.check_ready()["Z"]["ready"])
        self.m.move("Z", 1.02)
        with self.assertRaisesRegex(motion.MotionError, "safe travel limits"):
            self.m.move("Z", 2.1)
        self.dll.CC_MoveToPosition.assert_called_once_with(b"27000003", 35246)
        self.dll.CC_GetMotorParamsExt.assert_not_called()

    def test_no_sdk_lookup_or_stale_params_without_profile(self):
        self.m.connect()
        self.assertEqual(self.m.status()["Z"]["sdk_motor_params"]["counts_per_unit"], 34554.96)
        self.dll.CC_GetMotorParamsExt.reset_mock()
        self.dll.CC_GetStageAxisMinPos.return_value = -2147483648
        self.dll.CC_GetStageAxisMaxPos.return_value = 2147483647
        self.assertIsNone(self.m.status()["Z"]["sdk_motor_params"]["counts_per_unit"])
        self.dll.CC_GetMotorParamsExt.assert_not_called()
        self.dll.CC_GetStageAxisMinPos.return_value = 0
        self.dll.CC_GetStageAxisMaxPos.return_value = 863874
        self.motor_params = 512, 67, 1
        with self.assertRaisesRegex(motion.MotionError, "calibration"):
            self.m.check_ready()

    def test_garbage_doubles_not_used_or_exposed_even_with_stage_limits(self):
        for values in ((0.00046141357891195693, 2.3127085096212408e35, 9.958334378896745e-43),
                       (1.1125776728032123e-307, 1.4240988774391137e-306, 1.1126170561773288e-306),
                       (float("nan"), 1, 1), (512, float("inf"), 1),
                       (1, 1, 1), (1e7, 1e4, 1e-4), (0, 1, 0)):
            self.motor_params = values
            with self.subTest(values=values), self.m:
                row = self.m.status()["Y"]
                self.assertIsNone(row["sdk_motor_params"]["counts_per_unit"])
                self.assertNotIn("steps_per_rev", row["sdk_motor_params"])
                self.assertIn("34554.96", " ".join(row["warnings"]).replace(",", ""))
                self.assertEqual(row["counts_per_mm"], 34554.96)

    def test_unilateral_sentinel_and_excessive_limits_rejected(self):
        self.dll.CC_GetStageAxisMaxPos.return_value = 2147483647
        self.m.connect()
        with self.assertRaisesRegex(motion.MotionError, "Invalid controller travel limits"):
            self.m.move("Z", 1.1)
        self.dll.CC_GetMotorParamsExt.assert_not_called()
        for axis, maximum in {"X": 24, "Y": 24, "Z": 20}.items():
            with self.assertRaisesRegex(motion.MotionError, "legacy range"):
                motion.Kinesis("unused", {**self.limits, axis: [0, maximum + 0.01]})
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_scale_mismatch_blocks_motion(self):
        self.motor_params = 512, 67, 1
        self.m.connect()
        self.assertEqual(self.m.status()["X"]["sdk_motor_params"]["counts_per_unit"], 34304)
        with self.assertRaisesRegex(motion.MotionError, "calibration"):
            self.m.move("X", 1.1)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_absolute_move_and_readback(self):
        self.m.connect()
        self.m.move("X", 1.0)
        self.dll.CC_MoveToPosition.assert_not_called()
        self.error_counts = 1
        self.assertAlmostEqual(self.m.move("Z", 1.1), 38011 / 34554.96)
        self.dll.CC_MoveToPosition.assert_called_once_with(b"27000003", 38010)
        self.dll.CC_StopImmediate.assert_not_called()

    def test_z825b_uses_fractional_scale_before_rounding_the_target(self):
        self.assertEqual(motion.COUNTS_PER_MM, 34554.96)
        # 16 mm distinguishes the nominal factor from 34,555 rounded counts/mm.
        with motion.Kinesis("unused", {a: (0, 18) for a in "XYZ"}, self.event) as stage:
            self.assertAlmostEqual(stage.move("Z", 16), 552879 / 34554.96)
        self.dll.CC_MoveToPosition.assert_called_once_with(b"27000003", 552879)

    def test_legacy_qt_scale_is_rejected(self):
        self.motor_params = 512, 67.7734375, 1
        self.m.connect()
        self.assertEqual(self.m.status()["Z"]["sdk_motor_params"]["counts_per_unit"], 34700)
        with self.assertRaisesRegex(motion.MotionError, "calibration"):
            self.m.move("Z", 1.1)
        self.dll.CC_MoveToPosition.assert_not_called()

    def test_mismatch_stops_and_blocks_further_moves(self):
        self.m.connect()
        self.error_counts = 200
        with self.assertRaisesRegex(motion.MotionError, "Could not confirm the X position"):
            self.m.move("X", 1.1)
        self.dll.CC_StopImmediate.assert_called_once_with(b"27000001")
        with self.assertRaisesRegex(motion.MotionError, "previous move"):
            self.m.move("Y", 1.1)
        self.assertEqual(self.dll.CC_MoveToPosition.call_count, 1)

    def test_timeout_stops(self):
        self.m.connect()

        def no_messages(serial):
            self.clock += 31
            return 0

        self.dll.CC_MessageQueueSize.side_effect = no_messages
        with self.assertRaisesRegex(motion.MotionError, "timed out"):
            self.m.move("Y", 1.05)
        self.dll.CC_StopImmediate.assert_called_once_with(b"27000002")

    def test_stop_failure_is_reported(self):
        self.m.connect()
        self.message = (2, 2)
        self.dll.CC_StopImmediate.return_value = 4
        with self.assertRaisesRegex(motion.MotionError, "Could not confirm the Y axis stopped"):
            self.m.move("Y", 1.05)

    def test_cancel_before_and_during_move(self):
        self.m.connect()
        self.event.wait.return_value = True
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.m.move("X", 1.05)
        self.dll.CC_MoveToPosition.assert_not_called()
        self.event.wait.side_effect = lambda delay: self.dll.CC_MoveToPosition.called
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.m.move("X", 1.05)
        self.dll.CC_StopImmediate.assert_called_once_with(b"27000001")


if __name__ == "__main__":
    unittest.main()
