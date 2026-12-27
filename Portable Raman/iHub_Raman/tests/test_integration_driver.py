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
    def test_scan_requires_planned_off_pair_timed_query_and_four_readbacks(self):
        steps = ["117 ms ON command accepted", "945 ms Scan captureStop succeeded",
                 "969 ms OFF command accepted", "988 ms OFF command accepted",
                 "1049 ms Scan first OFF query", "1066 ms getLDPowerEnable=0",
                 "1086 ms getLDPowerEnable=0", "1087 ms Scan buffer released",
                 "1106 ms getLDPowerEnable=0", "1107 ms Scan OFF recheck", "1126 ms getLDPowerEnable=0"]
        self.assertTrue(spec.clean_scan_off(steps, spec.Power.LOW))
        self.assertFalse(spec.clean_manual_off(steps, spec.Power.LOW))
        self.assertFalse(spec.clean_scan_off(steps, spec.Power.HIGH))
        for i in range(len(steps)):
            with self.subTest(missing=steps[i]):
                self.assertFalse(spec.clean_scan_off(steps[:i]+steps[i+1:], spec.Power.LOW))
        for i, bad in ((4, "1048 ms Scan first OFF query"), (4, "1049 ms Scan OFF wait interrupted"),
                       (5, "1066 ms getLDPowerEnable=1"), (8, "1060 ms getLDPowerEnable=0")):
            self.assertFalse(spec.clean_scan_off(steps[:i]+[bad]+steps[i+1:], spec.Power.LOW))

    def test_no_reply_does_not_report_success_from_previous_request(self):
        bridge = spec._Bridge.__new__(spec._Bridge)
        bridge.last_stage = "SDK response received"
        bridge._proc = Mock(pid=32372)
        bridge._proc.stdin.closed = False
        with self.assertRaisesRegex(TimeoutError, "VERIFY_OFF awaiting SDK response"):
            bridge.request(b"VERIFY_OFF\n", lambda: False, timeout=0)

    def test_movement_while_waiting_for_or_receiving_first_ack_shuts_down(self):
        for change_at in ("waiting", "ack"):
            with self.subTest(change_at=change_at):
                bridge = spec._Bridge.__new__(spec._Bridge)
                bridge._proc = Mock()
                pipe = bridge._proc.stdin
                pipe.closed = False
                pipe.close.side_effect = lambda: setattr(pipe, "closed", True)
                frames, enabled = Mock(wheel=object(), focus_final_index=None), Mock()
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

# The stub rejects a second enable within a continuous run, a missed preset
# check, an unconsumed capture, a stale ring slot or OFF while capturing.
_TIMED_SDK = (_FAKE_SDK
    .replace("long enabled, power", """
        long want = Int64.Parse(Environment.GetEnvironmentVariable("TEST_US"));
        long preset = Int64.Parse(Environment.GetEnvironmentVariable("TEST_POWER"));
        bool wasEnabled, reapplied;
        int offWrites;
        System.Diagnostics.Stopwatch fromOff;
        long configuredCount, shot, reads;
        bool canSetTime { get { return !allocated && enabled == 0 && (!wasEnabled || power == 1); } }
        long enabled, power""")
    .replace("exposure != 100000 || cycle != 200000", "exposure != want || cycle != want + 100000")
    .replace("USB2_setDataCount(long id, long x) { return 0;",
             "USB2_setDataCount(long id, long x) { configuredCount = x; return 0;")
    .replace("running = true;", """
            if (enabled == 1) {
                if (!reapplied || n != 1 || configuredCount != 1 || reads != shot || power != preset) return 3;
                ++shot;
            }
            running = true;""")
    .replace("count = 2; index = 0;", """
            if (enabled == 1) {
                count = (shot == 2 && test == "extra") ? 2 : 1;
                index = (shot + 3) % 5;
                return 0;
            }
            count = 2; index = 0;""")
    .replace("if (index != 4 || n != 1 || !running)",
             "if (index != (enabled == 1 ? (shot + 3) % 5 : 4) || n != 1 || !running)")
    .replace("p[0] = (ushort)(enabled == 1 ? 777 : 100);", """
            if (enabled == 1 && ++reads != shot) return 3;
            p[0] = (ushort)(enabled == 0 ? 100 : test == "live" ? 777 : 1000 + shot);""")
    .replace("running = false; return 0;", """
            running = false;
            if (test == "stop_fail" && shot == 1) return 3;
            return 0;""")
    .replace("if (running || allocated || enabled != 0)",
             "if (running || !canSetTime || exposure != 100000 || cycle != 200000)")
    .replace('x = test == "already_on" ? 1 : enabled;', """
            x = enabled;
            if (fromOff != null && test == "delayed" && fromOff.ElapsedMilliseconds < 80) x = 1;
            if (test == "on_after_pair" && offWrites == 2) x = 1;""")
    .replace("if (power != 1)", """
            if (x == 1) {
                if (wasEnabled) return 3;
                wasEnabled = true;
                reapplied = false;
            }
            if (x == 0 && running) return 3;
            if (x == 0 && ++offWrites == 1) fromOff = System.Diagnostics.Stopwatch.StartNew();
            if (x == 1 && (power != preset || exposure != want || cycle != want + 100000))""")
    .replace("power = x; return", """
            if (enabled != 0) {
                if (power != x || reapplied || test == "reapply_fail") return 3;
                reapplied = true;
            }
            power = x; return""")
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
            with self.assertRaisesRegex(RuntimeError, "Unexpected custom integration"):
                sdk.capture(dark=False)

    @staticmethod
    def xy_frames(count=10, ms=100, power=spec.Power.LOW):
        frames = Mock(focus_final_index=count, wheel=None)
        frames.plan.validate.return_value = Mock(operation="line_scan" if count < 100 else "grid_scan",
                                                 exposure_count=count, preset=power, integration_ms=ms)
        frames.request.side_effect = range(1, count + 1)
        return frames

    def check_xy_run(self, count, ms, power, *, linked):
        from raman.focus_light import verified_interval

        frames, enabled, guard = self.xy_frames(count, ms, power), Mock(), Mock()
        with self.connect(ms, "delayed", power=power) as sdk:
            if ms != 100:
                sdk.configure_integration(ms)
            if linked:
                sdk.link_dark(ms)
            else:
                self.assertEqual(sdk.capture(dark=True)[0], 100)
            sdk.manual_laser(power, guard, enabled, frames)
            enabled.assert_called_once()
            self.assertGreater(guard.call_count, count)
            self.assertEqual(frames.request.call_count, count)
            self.assertEqual([(c.args[0], c.args[1][0], c.args[2]["exposure_us"])
                              for c in frames.receive.call_args_list],
                             [(i, 1000+i, ms*1000) for i in range(1, count+1)])
            self.assertTrue(verified_interval(sdk.last_steps, power, count, live=True), sdk.last_steps)
            timing = spec.first_query_timing(spec.off_history(sdk.last_steps))
            self.assertGreaterEqual(timing["first_off_query_ms"], 80)

    def test_xy_grid_100_linked_dark_one_interval_across_ring_wraps(self):
        self.check_xy_run(100, 100, spec.Power.HIGH, linked=True)

    def test_xy_custom_frame_limits(self):
        self.check_xy_run(1, 100, spec.Power.LOW, linked=False)
        self.check_xy_run(30, 100, spec.Power.LOW, linked=False)
        self.check_xy_run(250, 100, spec.Power.LOW, linked=True)

    def test_xy_line_10_fresh_dark_at_low_and_custom_medium_timing(self):
        self.check_xy_run(10, 100, spec.Power.LOW, linked=False)
        self.check_xy_run(10, 215, spec.Power.MIDDLE, linked=False)

    def test_focus_stream_still_returns_last_frame_and_verifies_shutdown(self):
        from raman.focus_light import verified_interval

        power = spec.Power.HIGH
        frames = Mock(focus_final_index=17, wheel=None)
        frames.plan.validate.return_value = Mock(exposure_count=17, integration_ms=100, preset=power)
        frames.request.side_effect = range(1, 18)
        with self.connect(100, "live", power=power) as sdk:
            sdk.capture(dark=True)
            sdk.manual_laser(power, Mock(), Mock(), frames)
            self.assertEqual([c.args[0] for c in frames.receive.call_args_list], list(range(1, 18)))
            self.assertTrue(verified_interval(sdk.last_steps, power, 17, live=True), sdk.last_steps)

    def test_xy_reapply_failure_shuts_down_before_first_request(self):
        frames = self.xy_frames()
        with self.connect(100, "reapply_fail") as sdk:
            sdk.capture(dark=True)
            with self.assertRaisesRegex(RuntimeError, "setLDPower.*after ON"):
                sdk.manual_laser(spec.Power.LOW, Mock(), Mock(), frames)
            self.assertIsNone(sdk._bridge)
            self.assertEqual(sum("ON command accepted" in s for s in sdk.last_steps), 1)
            self.assertTrue(any("OFF command accepted" in s for s in sdk.last_steps))
            frames.request.assert_not_called()
            frames.receive.assert_not_called()

    def test_xy_no_matching_dark_or_wrong_budget_refuses_enable(self):
        for state in ("absent", "changed", "budget", "linked_focus"):
            with self.subTest(state=state), self.connect(100, "scan") as sdk:
                if state == "changed":
                    sdk.capture(dark=True)
                    sdk.configure_integration(215)
                if state in ("budget", "linked_focus"):
                    sdk.link_dark(100)
                frames = self.xy_frames({"budget": 401, "linked_focus": 17}.get(state, 10),
                                        215 if state == "changed" else 100)
                if state == "linked_focus":
                    frames.plan.validate.return_value.operation = None
                with self.assertRaisesRegex(RuntimeError, "dark reference or frame budget"):
                    sdk.manual_laser(spec.Power.LOW, Mock(), Mock(), frames)
                frames.request.assert_not_called()
                self.assertFalse(any("ON command" in step for step in sdk.last_steps))
                self.assertIsNone(sdk._bridge)

    def test_xy_rejects_reviewed_timing_change_before_writing_to_pipe(self):
        bridge = spec._Bridge.__new__(spec._Bridge)
        bridge._proc = Mock()
        info = dict(exposure_us=100000, cycle_us=200000)
        with self.assertRaisesRegex(RuntimeError, "timing or frame budget"):
            bridge.stream(spec.Power.LOW, lambda: False, Mock(), Mock(), self.xy_frames(ms=300), info)
        bridge._proc.stdin.write.assert_not_called()

    def test_xy_frame_or_stop_error_never_reuses_a_point(self):
        for case, error, completed in (("extra", "Unexpected scan frame count", 1),
                                       ("stop_fail", "captureStop", 0)):
            with self.subTest(case=case), self.connect(100, case) as sdk:
                sdk.link_dark(100)
                frames = self.xy_frames()
                with self.assertRaisesRegex(RuntimeError, error):
                    sdk.manual_laser(spec.Power.LOW, Mock(), Mock(), frames)
                self.assertEqual(frames.receive.call_count, completed)
                self.assertEqual(sum("ON command accepted" in s for s in sdk.last_steps), 1)
                self.assertTrue(any("OFF command accepted" in s for s in sdk.last_steps))
                self.assertIsNone(sdk._bridge)

    def test_xy_end_fault_never_passes_even_if_emergency_off_succeeds(self):
        from raman.focus_light import verified_interval

        for case, error in (("on_after_pair", "enable=1"), ("off_fail", "setLDPowerEnable")):
            with self.subTest(case=case), self.connect(100, case) as sdk:
                sdk.link_dark(100)
                frames = self.xy_frames()
                with self.assertRaisesRegex(RuntimeError, error):
                    sdk.manual_laser(spec.Power.LOW, Mock(), Mock(), frames)
                self.assertIsNone(sdk._bridge)
                self.assertEqual(frames.request.call_count, 10)
                self.assertEqual(sum("ON command accepted" in s for s in sdk.last_steps), 1)
                self.assertFalse(verified_interval(sdk.last_steps, spec.Power.LOW, 10, live=True))
                if case == "on_after_pair":
                    self.assertEqual(sum("OFF command accepted" in s for s in sdk.last_steps), 3)
                    self.assertTrue(sdk.last_steps[-1].endswith("getLDPowerEnable=0"))

    def test_stop_interrupts_xy_integration_and_restores_low(self):
        power = spec.Power.HIGH
        frames = self.xy_frames(ms=10000, power=power)
        in_flight = Mock()

        def guard():
            if frames.request.called:
                in_flight()

        with self.connect(10000, "scan", lambda: in_flight.call_count >= 3, power) as sdk:
            sdk.configure_integration(10000)
            sdk.link_dark(10000)
            before = time.monotonic()
            sdk.manual_laser(power, guard, Mock(), frames)
            self.assertLess(time.monotonic() - before, 3)
            frames.request.assert_called_once()
            frames.receive.assert_not_called()
            self.assertTrue(spec.clean_manual_off(sdk.last_steps, power))
            self.assertTrue(any("Detector frames completed 0" in s for s in sdk.last_steps))
            self.assertTrue(sdk.last_steps[-1].endswith("LOW restored while disabled"))

    def assert_manual_frame(self, ms, power):
        frames = Mock(wheel=object(), focus_final_index=None)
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
        frames = Mock(wheel=object(), focus_final_index=None)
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
            self.assertTrue(any("Detector frames completed 0" in s for s in sdk.last_steps))
