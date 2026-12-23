"""Offline timing tests. The compiled bridge uses an in-memory SDK stub only."""
import json
import os
from queue import Empty
import time
import unittest
from unittest.mock import Mock, patch

from raman import spectrometer as spec
from tests.test_spectrometer import _FAKE_HOST, _FAKE_SDK


class IntegrationTests(unittest.TestCase):
    def test_movement_while_waiting_for_or_receiving_first_ack_shuts_down(self):
        for change_at in ("waiting", "ack"):
            with self.subTest(change_at=change_at):
                bridge = spec._Bridge.__new__(spec._Bridge)
                bridge._proc = Mock()
                pipe = bridge._proc.stdin
                pipe.closed = False
                pipe.close.side_effect = lambda: setattr(pipe, "closed", True)
                frames, enabled = Mock(wheel=object()), Mock()
                bridge._messages = Mock()
                state = {"y": 0}

                def guard():
                    if abs(state["y"]) > 5:
                        raise RuntimeError("Y moved during startup")

                def delayed_ack(timeout):
                    call = bridge._messages.get.call_count
                    if call == 1:
                        if change_at == "waiting":
                            state["y"] = 6
                        raise Empty
                    if call == 2:
                        # A switch already in flight can still acknowledge ON
                        # after the host requested shutdown via a closed pipe.
                        self.assertEqual(pipe.closed, change_at == "waiting")
                        state["y"] = 6
                        return "RAMAN " + json.dumps(dict(manual_on=True, dark_preview=False,
                                                        power_code=1, capturing=False))
                    self.assertTrue(pipe.closed)
                    return "RAMAN " + json.dumps(dict(laser_off=True, steps=[
                        "1 ms OFF command accepted", "2 ms getLDPowerEnable=0",
                        "3 ms getLDPowerEnable=0"]))

                bridge._messages.get.side_effect = delayed_ack
                with self.assertRaisesRegex(spec._StoppedWithLaserOff, "Y moved during startup"):
                    bridge.stream(spec.Power.LOW, lambda: False, guard, enabled, frames, {})
                pipe.write.assert_called_once_with(b"MANUAL_LOW\n")
                enabled.assert_not_called()
                frames.request.assert_not_called()
                frames.receive.assert_not_called()
                frames.note_stop.assert_called_once()

    def test_labels_leave_sdk_codes_and_metadata_intact(self):
        self.assertEqual([p.label for p in spec.Power], ["Low", "Medium", "High"])
        self.assertEqual([p.metadata["power_code"] for p in spec.Power], [1, 2, 3])
        self.assertEqual([p.metadata["nominal_mw"] for p in spec.Power], [5, 25, 50])

    def test_ms_input(self):
        for value in (100, 101, 10000):
            self.assertEqual(spec.validate_integration(value), value)
            self.assertEqual(spec.validate_integration(f" {value} "), value)
        for invalid in (None, "", True, 99, 10001, 100.0, "1e3", "100.0", "+100",
                        "100\nMANUAL_LOW", "9" * 5000):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                spec.Spectrometer("unused").configure_integration(invalid)

    def test_protocol_mismatch_retires_driver(self):
        sdk = spec.Spectrometer("unused")
        sdk._bridge = bridge = Mock(steps=[])
        bridge.request.return_value = dict(laser_off=True, exposure_us=321000, cycle_us=420000)
        with self.assertRaisesRegex(RuntimeError, "not verified"):
            sdk.configure_integration(321)
        bridge.request.assert_called_once_with(b"INTEGRATION_MS 321\n", sdk.cancel)
        bridge.close.assert_called_once_with(failed=True)
        self.assertIsNone(sdk._bridge)
        self.assertEqual(sdk.info, {})


# The shared fake host already isolates the mutex from the instrument.
_TIMED_HOST = _FAKE_HOST

# Check actual timing and power at capture and verify the order on shutdown.
_TIMED_SDK = (_FAKE_SDK
    .replace("long enabled, power", """
        long want = Int64.Parse(Environment.GetEnvironmentVariable("TEST_US"));
        long preset = Int64.Parse(Environment.GetEnvironmentVariable("TEST_POWER"));
        bool wasEnabled;
        bool canSetTime { get { return !allocated && enabled == 0 && (!wasEnabled || power == 1); } }
        long enabled, power""")
    .replace("exposure != 100000 || cycle != 200000", "exposure != want || cycle != want + 100000")
    .replace("if (running || allocated || enabled != 0)",
             "if (running || !canSetTime || exposure != 100000 || cycle != 200000)")
    .replace("if (power != 1)", """
            if (x == 1) wasEnabled = true;
            if (x == 1 && (power != preset || exposure != want || cycle != want + 100000))""")
    .replace("power = x; return", "if (enabled != 0 && power != x) return 3; power = x; return")
    .replace("exposure = x; return", "if (!canSetTime) return 3; exposure = x; return")
    .replace("cycle = x; return", "if (!canSetTime) return 3; cycle = x; return")
    .replace("x = cycle; return", 'x = (test == "mismatch" && cycle != 200000) ? cycle+1 : cycle; return'))


@unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
class MockIntegrationTests(unittest.TestCase):
    def connect(self, ms, case="dark", cancel=lambda: False, power=spec.Power.LOW):
        self.enterContext(patch.object(spec, "_HOST", _TIMED_HOST))
        self.enterContext(patch.dict(os.environ, TEST_SDK=_TIMED_SDK, TEST_CASE=case,
                                     TEST_US=str(ms * 1000), TEST_POWER=str(power.value[0])))
        return spec.Spectrometer(__file__, cancel)

    def test_dark_and_reset_in_both_directions(self):
        with self.connect(321) as sdk:
            for ms in [10000, 100, 101, 321]:
                sdk.configure_integration(ms)
                self.assertEqual(sdk.info["exposure_us"], ms * 1000)
                self.assertEqual(sdk.info["cycle_us"], (ms + 100) * 1000)
            self.assertEqual(sdk.capture(dark=True)[0], 100)

    def test_sdk_readback_mismatch_blocks_capture(self):
        with self.connect(250, "mismatch") as sdk:
            with self.assertRaisesRegex(RuntimeError, "readback mismatch"):
                sdk.configure_integration(250)
            self.assertIsNone(sdk._bridge)

    def test_custom_timing_cannot_leak_into_automated_shot(self):
        with self.connect(250) as sdk:
            sdk.configure_integration(250)
            with self.assertRaisesRegex(RuntimeError, "manual and dark"):
                sdk.capture(dark=False)

    def assert_manual_frame(self, ms, power):
        frames = Mock(wheel=object())
        frames.request.return_value = "monitor"
        guard = Mock()
        with self.connect(ms, "live", lambda: frames.receive.called, power) as sdk:
            sdk.configure_integration(ms)
            ready = Mock()
            sdk.manual_laser(power, guard, ready, frames)
            ready.assert_called_once()
            frames.receive.assert_called_once()
            kind, pixels, info = frames.receive.call_args.args
            self.assertEqual((kind, pixels[0], info["exposure_us"]), ("monitor", 777, ms * 1000))
            self.assertTrue(spec.clean_manual_off(sdk.last_steps, power))
            self.assertGreater(guard.call_count, ms // 500)

    def test_live_frame_metadata(self):
        self.assert_manual_frame(345, spec.Power.LOW)

    def test_medium_presets_restore_before_timing(self):
        self.assert_manual_frame(101, spec.Power.MIDDLE)

    def test_high_max_integration_still_supervises_and_restores(self):
        self.assert_manual_frame(10000, spec.Power.HIGH)

    def test_long_exposure_does_not_delay_stop_or_supervision(self):
        frames = Mock(wheel=object())
        frames.request.return_value = "monitor"
        in_flight = Mock()
        def guard():
            if frames.request.called:
                in_flight()
        with self.connect(10000, "live", lambda: in_flight.call_count >= 3) as sdk:
            sdk.configure_integration(10000)
            before = time.monotonic()
            sdk.manual_laser(spec.Power.LOW, guard, Mock(), frames)
            self.assertLess(time.monotonic() - before, 3)
            self.assertGreaterEqual(in_flight.call_count, 3)
            frames.receive.assert_not_called()
            self.assertTrue(spec.clean_manual_off(sdk.last_steps, spec.Power.LOW))
            self.assertTrue(any("Pending detector read stopped" in s for s in sdk.last_steps))
