"""Offline KDC101 configuration reads from a mock C interface."""
import ctypes as c
import struct
import unittest
from unittest.mock import Mock, call

from raman.kdc_readback import read_configuration


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.opened = dict(X=b"27000001", Y=b"27000002", Z=b"27000003")
        self.dll = Mock(spec_set=["CC_RequestLimitSwitchParams", "CC_RequestHomingParams",
                                  "CC_GetLimitSwitchParams", "CC_GetHomingParamsBlock"])
        self.dll.CC_RequestLimitSwitchParams.return_value = 0
        self.dll.CC_RequestHomingParams.return_value = 0
        self.wait = Mock()
        self.limits = (2, 2, 103665, 34555, 1)
        self.home = (2, 1, 772970, 10366)

        def limits(serial, *outputs):
            self.wait.assert_called_once()
            for pointer, value, kind in zip(outputs, self.limits, "HHIIH", strict=True):
                self.assertEqual(c.sizeof(pointer._obj), struct.calcsize("<" + kind))
                c.memmove(pointer, struct.pack("<" + kind, value), c.sizeof(pointer._obj))
            return 0

        def homing(serial, block):
            self.wait.assert_called_once()
            self.assertEqual(c.sizeof(block._obj), 12)
            c.memmove(block, struct.pack("<hhII", *self.home), 12)
            return 0

        self.dll.CC_GetLimitSwitchParams.side_effect = limits
        self.dll.CC_GetHomingParamsBlock.side_effect = homing

    def read(self):
        return read_configuration(self.dll, self.opened, self.wait)

    def test_raw_configuration_and_one_wait_for_all_axes(self):
        def check_pending(seconds):
            self.assertGreater(seconds, 0)
            for fn in (self.dll.CC_RequestHomingParams, self.dll.CC_RequestLimitSwitchParams):
                self.assertEqual(fn.call_args_list, [call(s) for s in self.opened.values()])

        self.wait.side_effect = check_pending
        rows = self.read()
        self.wait.assert_called_once()
        self.assertEqual(len(self.dll.mock_calls), 12)
        for axis in self.opened:
            self.assertEqual(rows[axis], dict(soft_mode=1, cw_position=103665, ccw_position=34555,
                                             cw_hardware=2, ccw_hardware=2, home_direction=2,
                                             home_switch=1, home_velocity=772970, home_offset=10366))
        self.assertIs(self.dll.CC_GetHomingParamsBlock.restype, c.c_short)
        self.assertEqual(self.dll.CC_GetLimitSwitchParams.argtypes,
                         [c.c_char_p] + [c.POINTER(c.c_uint16)] * 2 +
                         [c.POINTER(c.c_uint32)] * 2 + [c.POINTER(c.c_uint16)])

    def test_raw_unsigned_values_and_enum_bits(self):
        self.limits = (0x82, 0x85, 0xffffffff, 0x80000000, 0x83)
        self.home = (1, 4, 0x80000001, 0)
        self.assertEqual(self.read()["Y"], dict(soft_mode=0x83, cw_position=0xffffffff,
                         ccw_position=0x80000000, cw_hardware=0x82, ccw_hardware=0x85,
                         home_direction=1, home_switch=4, home_velocity=0x80000001, home_offset=0))

    def test_failed_request_skips_cached_data_for_that_axis(self):
        self.dll.CC_RequestHomingParams.side_effect = [0, 42, 0]
        rows = self.read()
        self.assertIn("42", rows["Y"]["error"])
        self.assertEqual(rows["X"]["home_offset"], rows["Z"]["home_offset"])
        for fn in (self.dll.CC_GetHomingParamsBlock, self.dll.CC_GetLimitSwitchParams):
            self.assertEqual([item.args[0] for item in fn.call_args_list],
                             [self.opened["X"], self.opened["Z"]])

    def test_failed_read_does_not_report_partial_configuration(self):
        self.dll.CC_GetHomingParamsBlock.side_effect = OSError("unavailable")
        self.assertEqual(self.read(), {axis: {"error": "unavailable"} for axis in self.opened})

    def test_empty_blocks_and_unknown_enums_are_errors(self):
        for limits, home in [((2, 2, 0, 0, 0), self.home),
                             ((0, 2, 0, 0, 1), self.home),
                             (self.limits, (0, 0, 0, 0))]:
            with self.subTest(limits=limits, home=home):
                self.wait.reset_mock()
                self.limits, self.home = limits, home
                self.assertTrue(all(set(row) == {"error"} for row in self.read().values()))

    def test_missing_api_and_empty_input(self):
        rows = read_configuration(object(), self.opened, self.wait)
        self.assertTrue(all("error" in rows[a] for a in self.opened))
        self.assertEqual(read_configuration(self.dll, {}, self.wait), {})
        self.wait.assert_not_called()

    def test_wait_cancellation_propagates(self):
        self.wait.side_effect = InterruptedError("cancelled")
        with self.assertRaises(InterruptedError):
            self.read()
        self.dll.CC_GetLimitSwitchParams.assert_not_called()
        self.dll.CC_GetHomingParamsBlock.assert_not_called()
