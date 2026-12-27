"""Exercise the campaign scan path with offline device fixtures and temporary files."""
import csv
import hashlib
import json
import os
import time
import unittest
from concurrent.futures import Future
from contextlib import ExitStack
from dataclasses import replace
from unittest.mock import Mock, call, patch

from raman import calibration, transfer, workflow as w
from raman.focus_light import FocusLight, verified_interval
from raman.linked_scan import FocusPlane, build_scan, build_manual_scan
from raman.spectrometer import Power
from raman.zero_focus import ZeroPlan
from tests.test_workflow import WorkflowFixture


class LinkedScanTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        self.focus = ZeroPlan(dict(X=6., Y=8., Z=0.), maximum=5.)
        self.result = dict(illumination=dict(session_id=w.session_id(), off_verified=True),
                           confirmed_z_mm=4.02, final_z_mm=4.02)
        self.ref = FocusPlane.completed(self.result["illumination"]["session_id"], self.focus, self.result)
        self.stage.pos["Z"] = self.ref.confirmed_z_mm
        self.ctl.usb["axes"] = self.stage.check_ready()
        self.ctl.focus_plane = self.ref
        self.ctl.last_ui_tick = time.monotonic()
        self.sensor.info.update(cycle_us=200000)
        self.sensor.configure_integration = Mock(side_effect=lambda ms: self.sensor.info.update(
            exposure_us=ms*1000, cycle_us=(ms+100)*1000))
        self.sensor.manual_laser = Mock(side_effect=self.stream)
        self.on_frame = Mock()
        self.on_move = Mock()
        self.on_shutdown = Mock()
        self.illuminated = False
        self.events = []
        self.stage.move = self.move
        self.values = dict(Xlo="0", Xhi="12", Ylo="0", Yhi="12", start_x="", start_y="",
                           dx="0.01", dy="-0.02")
        self.plan = self.build()

    def run_mock(self, *, profile=None):
        light = FocusLight(self.folder, self.plan, self.cancel, lambda: True, self.ctl.report)
        with patch("raman.workflow.Kinesis", return_value=self.stage), \
                patch("raman.workflow.Spectrometer", return_value=self.sensor):
            return w.acquire(self.folder, self.plan, False, self.cancel, self.ctl.report,
                             reviewed_home=self.plan.review(self.stage.check_ready()),
                             light=light, profile=profile)

    def move(self, axis, target, *, progress=None, abort=None):
        self.events.append(("move", axis, target, self.illuminated))
        self.assertEqual(self.stage.pos["Z"], self.plan.sample_z)
        self.assertIn(axis, "XY")
        if self.illuminated:
            self.assertIsNotNone(progress)
            self.assertFalse(abort.is_set())
            rows = self.stage.check_ready()
            rows[axis]["moving"] = True
            self.on_move(rows)
            try:
                progress(rows)
            except BaseException:
                abort.set()
                raise
        self.stage.pos[axis] = target
        return target

    def stream(self, power, guard, enabled, frames):
        """Offline SDK worker. Deliver only frames the motion worker has requested."""
        code = power.value[0]
        self.sensor.last_steps = [
            f"0 ms Manual laser {code}", "10 ms getLDPowerEnable=0", f"20 ms Preset accepted {code}",
            f"30 ms getLDPower={code}", "40 ms ON command accepted", f"50 ms Preset reapplied after ON {code}",
            f"60 ms getLDPower={code}", "70 ms getLDPowerEnable=1", "80 ms Manual control active"]
        self.assertTrue(frames.marker.is_file())
        self.events.append(("on", power))
        self.illuminated = True
        enabled()
        while not frames.stopping():
            guard()
            index = frames.request()
            if index is None:
                frames.end.wait(.001)
                continue
            self.on_frame(index)
            if frames.stopping():
                break
            self.events.append(("frame", index, self.stage.pos.copy()))
            frames.receive(index, self.sensor.capture(dark=False), self.sensor.info)
            if index == frames.focus_final_index:
                break
        self.illuminated = False
        self.events.append(("off", frames.count))
        final = frames.count == frames.focus_final_index
        steps = self.sensor.last_steps
        if final:
            steps.extend(["980 ms Auto Focus final frame acquired", "1000 ms OFF command accepted",
                          "1019 ms OFF command accepted", "1085 ms Auto Focus first OFF query"])
        else:
            steps.extend(["980 ms Local control ended", "1000 ms OFF command accepted"])
        steps.extend(["1102 ms getLDPowerEnable=0", "1122 ms getLDPowerEnable=0",
                      f"1123 ms Detector frames completed {frames.count}", "1142 ms getLDPowerEnable=0"])
        if final:
            steps.extend(["1143 ms Auto Focus OFF recheck", "1162 ms getLDPowerEnable=0"])
        if power is not Power.LOW:
            steps.extend(["1182 ms getLDPowerEnable=0", "1222 ms getLDPower=1",
                          "1242 ms getLDPowerEnable=0", "1243 ms LOW restored while disabled"])
        self.on_shutdown(steps)

    def build(self, operation="line_scan", **values):
        return build_scan(operation, self.ref, self.stage.check_ready(), self.values | values)

    def approve(self):
        return self.ctl.approve(self.plan, self.ctl.review_home(self.plan),
                                focus_settings=self.plan.continuous_settings)

    def run_with_responsive_ui(self, done):
        # These fixtures have no Tk event loop. Model its ticks while the
        # worker writes spectra, even on slow disks. Keep the real watchdog.
        self.ctl.last_ui_tick = time.monotonic()
        self.ctl.start(self.approve(), completion=done)
        deadline = time.monotonic() + 10
        while self.ctl.thread.is_alive() and time.monotonic() < deadline:
            self.ctl.last_ui_tick = time.monotonic()
            self.ctl.thread.join(.05)
        self.assertFalse(self.ctl.thread.is_alive())

    def test_first_frame_wait_once_per_sdk_on_for_focus_line_and_grid(self):
        for plan in (self.focus, self.plan, self.build("grid_scan")):
            with self.subTest(mode=plan.illumination_mode), ExitStack() as device:
                folder = self.base / w.session_id()
                folder.mkdir()
                light = FocusLight(folder, plan, self.cancel, lambda: True, self.ctl.report)
                self.sensor.configure_integration(plan.integration_ms)
                self.events.clear()
                timestamps = []
                self.on_frame.side_effect = lambda index: timestamps.append(time.monotonic())

                def poll():
                    light.observe(self.stage.check_ready())

                try:
                    with patch.object(light, "_wait_before_first_frame", wraps=light._wait_before_first_frame) as wait:
                        light.capture(self.sensor, device, poll)
                        light.capture(self.sensor, device, poll)
                        wait.assert_called_once()
                finally:
                    light.shutdown(self.sensor)
                self.assertEqual([e[0] for e in self.events], ["on", "frame", "frame", "off"])
                self.assertGreaterEqual(timestamps[0] - light._on_at, .5)
                record = json.loads((folder / "illumination.json").read_bytes())
                self.assertEqual(record["first_frame_wait_ms"], 500)
                self.assertGreaterEqual(record["first_frame_request_after_on_ms"], 500)
                self.assertTrue(record["off_verified"])

    def test_stop_during_first_frame_wait_closes_stream_without_capture(self):
        self.folder.mkdir()
        light = FocusLight(self.folder, self.plan, self.cancel, lambda: True, self.ctl.report)
        self.sensor.configure_integration(self.plan.integration_ms)

        def poll():
            light.observe(self.stage.check_ready())
            if light.enabled.is_set() and time.monotonic() - light._on_at >= .04:
                self.assertFalse(light.acquiring)
                self.cancel.set()

        with ExitStack() as device:
            try:
                with self.assertRaises(InterruptedError):
                    light.capture(self.sensor, device, poll)
            finally:
                light.shutdown(self.sensor)
        self.assertEqual(self.events, [("on", self.plan.preset), ("off", 0)])
        self.assertNotIn("first_frame_request_after_on_ms", light.record)
        self.assertTrue(light.record["off_verified"])
        self.on_frame.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
    def test_y_line_workflow_through_compiled_bridge_without_usb(self):
        self.run_y_line_bridge(clipped=False)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
    def test_clipping_through_compiled_bridge_including_terminal_frame(self):
        self.run_y_line_bridge(clipped=True)

    def run_y_line_bridge(self, *, clipped):
        from raman import spectrometer as spec
        from tests.test_integration_driver import _TIMED_HOST, _TIMED_SDK

        # Use the actual pipe, SDK worker and frame handshake. No instrument DLL.
        self.plan = build_manual_scan("line_scan", self.stage.check_ready(),
                                      dict(axis="Y", dy=".05", power="LOW", integration_ms="100"))
        light = FocusLight(self.folder, self.plan, self.cancel, lambda: True, self.ctl.report)
        sdk = _TIMED_SDK.replace("resolution = 14", "resolution = 16")
        if clipped:
            sdk = sdk.replace("1000 + shot);", "1000 + shot); if (enabled == 1 && (shot == 3 || shot == 10)) p[500] = 65535;")
        with patch.object(spec, "_HOST", _TIMED_HOST), patch.object(w, "DLL", __file__), \
                patch.dict(os.environ, TEST_SDK=sdk,
                           TEST_CASE="delayed", TEST_US="100000", TEST_POWER="1"), \
                patch.object(w, "ID", ("TEST", "0123")), patch.object(w, "Kinesis", return_value=self.stage):
            w.acquire(self.folder, self.plan, False, self.cancel, self.ctl.report, light=light,
                      reviewed_home=self.plan.review(self.stage.check_ready()))
        self.assertTrue(verified_interval(light.record["laser_steps"], Power.LOW, 10, live=True))
        self.assertGreaterEqual(light.record["first_frame_request_after_on_ms"], 500)
        self.assertGreaterEqual(light.record["first_off_query_ms"], 80)
        self.assertEqual(len(self.events), 9)
        self.assertEqual([json.loads((self.folder/f"point_{i:04d}.json").read_bytes())["counts"][0]
                          for i in range(1, 11)], list(range(1001, 1011)))
        record = json.loads((self.folder/"completion.json").read_bytes())
        self.assertEqual(record["saturated_points"], [3, 10] if clipped else [])
        self.assertEqual(record["saturation_warning_points"], [])
        self.assertTrue(record["illumination"]["off_verified"])
        self.assertFalse(self.ctl.manual_marker.exists())
        self.assertEqual(len(transfer._files(self.folder)), 14)

    def test_stale_ui_blocks_scan_before_opening_devices(self):
        code = self.approve()
        self.ctl.last_ui_tick = time.monotonic() - 2
        with patch("raman.controller.acquire") as acquire:
            with self.assertRaisesRegex(RuntimeError, "keep the scan window visible"):
                self.ctl.start(code)
            acquire.assert_not_called()

    def test_review_cannot_substitute_preset_or_time(self):
        reviewed = self.ctl.review_home(self.plan)
        for settings in (None, (Power.LOW, 250), (Power.HIGH, 100), (self.plan.preset, self.plan.integration_ms),
                         (*self.plan.continuous_settings[:-1], self.plan.light_timeout_s + 1)):
            with self.assertRaisesRegex(RuntimeError, "Review scan power"):
                self.ctl.approve(self.plan, reviewed, focus_settings=settings)

    def bind_focus_dark(self):
        path = self.base/self.ref.session_id/"dark.json"
        path.parent.mkdir()
        w.save(path, dict(utc="2026-12-24T15:00:00Z", session_id=self.ref.session_id,
                          counts=[3800]*2048, instrument=self.sensor.info, laser="OFF",
                          integration_ms=100, simulated=False))
        self.result["dark_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.ref = FocusPlane.completed(self.ref.session_id, self.focus, self.result)
        self.ctl.focus_plane = self.ref
        self.plan = self.build()
        self.sensor.link_dark = Mock()
        return path

    def test_line_reuses_original_dark_and_stores_one_frame_per_point_at_focus(self):
        original = self.bind_focus_dark()
        with patch.object(self.sensor, "capture", wraps=self.sensor.capture) as capture:
            self.run_mock()
        self.assertEqual(capture.call_args_list, [call(dark=False)]*10)
        self.sensor.link_dark.assert_called_once_with(100)
        copied = json.loads((self.folder/"dark.json").read_bytes())
        self.assertEqual(copied["source_session_id"], self.ref.session_id)
        self.assertEqual(copied["utc"], json.loads(original.read_bytes())["utc"])
        self.assertEqual(copied["counts"], [3800]*2048)
        for i in range(1, 11):
            point = json.loads((self.folder/f"point_{i:04d}.json").read_bytes())
            self.assertEqual((point["acquired_frames"], point["saved_frame"], point["stream_frame"]), (1, 1, i))
            self.assertEqual(point["position_mm"]["Z"], self.ref.confirmed_z_mm)
        self.check_manifest(self.folder, "Line Scan", 10)

    def test_calibration_relabels_pixels_without_changing_focus_dark(self):
        source = self.bind_focus_dark()
        original = source.read_bytes()
        profile = dict(serial=w.ID[1], method="Maximum", reference_cm_1=520.6,
                       peak_cm_1=518.6, previous_offset_cm_1=0., offset_cm_1=2.,
                       excitation_nm=calibration._excitation(2.), snr=30., fwhm_cm_1=9.)
        self.run_mock(profile=profile)
        dark = json.loads((self.folder/"dark.json").read_bytes())
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(dark["counts"], json.loads(original)["counts"])
        self.assertEqual(dark["shift_cm_1"], [x + 2. for x in w.AXIS])
        self.sensor.link_dark.assert_called_once_with(100)

    def test_only_integration_changes_requires_one_new_dark(self):
        self.bind_focus_dark()
        self.plan = self.build(integration_ms="101")
        with patch.object(self.sensor, "capture", wraps=self.sensor.capture) as capture:
            self.run_mock()
        self.assertEqual(capture.call_args_list, [call(dark=True)]+[call(dark=False)]*10)
        self.sensor.link_dark.assert_not_called()

    def test_changed_dark_is_not_silently_replaced(self):
        self.bind_focus_dark().write_bytes(b"{}")
        with patch.object(self.sensor, "capture") as capture, patch.object(self.stage, "move") as move:
            with self.assertRaisesRegex(RuntimeError, "dark has changed"):
                self.run_mock()
        capture.assert_not_called()
        move.assert_not_called()
        self.sensor.link_dark.assert_not_called()

    def test_changed_power_captures_one_dark_before_line(self):
        self.bind_focus_dark()
        self.plan = self.build(power="HIGH")
        with patch.object(self.sensor, "capture", wraps=self.sensor.capture) as capture:
            self.run_mock()
        self.assertEqual(capture.call_args_list, [call(dark=True)]+[call(dark=False)]*10)
        self.sensor.link_dark.assert_not_called()

    def test_x_scan_sets_medium_once_and_records_timing_on_all_frames(self):
        self.bind_focus_dark()
        self.plan = self.build(axis="X", power="MIDDLE", integration_ms="567", dx="-.04")
        self.run_mock()
        self.sensor.configure_integration.assert_called_once_with(567)
        self.sensor.manual_laser.assert_called_once()
        self.assertIs(self.sensor.manual_laser.call_args.args[0], Power.MIDDLE)
        dark = json.loads((self.folder/"dark.json").read_bytes())
        self.assertEqual((dark["integration_ms"], dark["laser"]), (567,"OFF"))
        self.assertEqual(dark["instrument"]["exposure_us"], 567000)
        record = json.loads((self.folder/"completion.json").read_bytes())
        self.assertEqual((record["laser"], record["plan"]["axis"]), ("MIDDLE", "X"))
        for i in range(10):
            point = json.loads((self.folder/f"point_{i+1:04d}.json").read_bytes())
            self.assertEqual(point["position_mm"], dict(X=6.-i*.04, Y=8., Z=4.02))
            self.assertEqual((point["power"],point["power_code"],point["integration_ms"],
                              point["scan_axis"]), ("MIDDLE",2,567,"X"))
        self.check_manifest(self.folder,"Line Scan",10)

    def run_controller(self):
        done = Future()
        with patch("raman.workflow.Kinesis", return_value=self.stage), \
                patch("raman.workflow.Spectrometer", return_value=self.sensor), \
                patch("raman.transfer.upload") as upload:
            self.run_with_responsive_ui(done)
            upload.assert_not_called()
        return done.result(1)

    def assert_stopped_during_first_frame(self):
        result = self.run_controller()
        self.assertEqual(result["state"], "STOPPED", result["message"])
        self.assertTrue(self.ctl.cancel.is_set())
        self.assertFalse(self.ctl.hold.is_set())
        self.assertEqual(self.events, [("on", Power.LOW), ("off", 0)])
        self.assertIsNone(self.ctl.focus_light)
        self.assertIsNone(self.ctl.linked_scan)
        self.assertFalse(self.ctl.manual_marker.exists())
        self.assertFalse((self.base/result["session_id"]/"completion.json").exists())

    def test_pause_stops_instead_of_holding_the_stream_open(self):
        self.on_frame.side_effect = lambda index: self.ctl.pause()
        self.assert_stopped_during_first_frame()

    def test_esc_or_laser_off_stops_stream_without_moving_to_next_point(self):
        self.on_frame.side_effect = lambda index: self.ctl.laser_off("Escape key")
        self.assert_stopped_during_first_frame()

    def test_window_timeout_and_first_off_on_are_separate_failures(self):
        self.plan = self.build("grid_scan", nx="20", ny="20")
        def gap(rows):
            self.ctl.ui_phase = "drawing the spectrum"
            # Make only the scan watchdog see a gap, independently of the mock UI clock.
            with patch.object(self.ctl, "last_ui_tick", time.monotonic() - 1.1):
                self.assertFalse(self.ctl.focus_light.ui_alive())

        def interrupted(steps):
            reason = "Laser OFF not confirmed after enable check (enable=1)"
            steps[steps.index("1000 ms OFF command accepted")+1:] = [
                "1017 ms getLDPowerEnable=1", "1018 ms ERROR " + reason, "1039 ms OFF command accepted",
                "1056 ms getLDPowerEnable=0", "1076 ms getLDPowerEnable=0", "1096 ms getLDPowerEnable=0"]
            raise RuntimeError(reason)

        self.on_move.side_effect = gap
        self.on_shutdown.side_effect = interrupted
        result = self.run_controller()
        self.assertEqual(result["state"], "LASER_FAULT", result["message"])
        self.assertTrue(self.ctl.manual_marker.exists())
        self.assertIn("Interrupted scan. Immediate OFF check.", result["message"])
        self.assertIn("SDK read ON at +17 ms", result["message"])
        self.on_frame.assert_called_once_with(1)
        folder = self.base / result["session_id"]
        record = json.loads((folder/"incomplete.json").read_bytes())
        self.assertIn("drawing the spectrum", record["illumination"]["stop_trigger"])
        self.assertIn("enable=1", record["shutdown_error"])
        self.assertFalse((folder/"completion.json").exists())
        with self.assertRaises(transfer.TransferError):
            transfer._files(folder)

    def test_guard_stops_on_changed_position_during_detector_wait(self):
        self.on_frame.side_effect = lambda index: self.stage.pos.update(X=6.0004)
        result = self.run_controller()
        self.assertIn("Position changed during capture", result["message"])
        self.assertEqual(self.events[-1], ("off", 1))
        self.on_move.assert_not_called()
        self.assertFalse((self.base/result["session_id"]/"point_0001.json").exists())

    def test_z_drift_during_y_motion_stops_before_second_request(self):
        self.on_move.side_effect = lambda rows: rows["Z"].update(mm=4.021, counts=round(4.021*w.COUNTS_PER_MM))
        result = self.run_controller()
        self.assertIn(result["state"], ("STOPPED", "ERROR"), result["message"])
        self.assertEqual(self.events[-1], ("off", 1))
        self.on_frame.assert_called_once_with(1)
        self.assertFalse((self.base/result["session_id"]/"completion.json").exists())

    def test_uncommanded_x_motion_during_y_motion_stops_stream(self):
        self.on_move.side_effect = lambda rows: rows["X"].update(moving=True)
        result = self.run_controller()
        self.assertIn(result["state"], ("STOPPED", "ERROR"), result["message"])
        self.assertEqual(self.events[-1], ("off", 1))
        self.on_frame.assert_called_once_with(1)

    def test_slow_x_drift_cannot_reset_its_reference_on_each_y_step(self):
        def drift(rows):
            self.stage.pos["X"] += 3 / w.COUNTS_PER_MM
            rows["X"]["counts"] += 3
        self.on_move.side_effect = drift
        result = self.run_controller()
        self.assertIn("Unexpected X movement", result["message"])
        self.assertEqual(self.events[-1], ("off", 2))

    def test_stale_position_during_y_motion_stops_before_second_request(self):
        self.on_move.side_effect = lambda rows: rows["Y"].update(age_ms=1000)
        result = self.run_controller()
        self.assertIn(result["state"], ("STOPPED", "ERROR"), result["message"])
        self.assertEqual(self.events[-1], ("off", 1))
        self.on_frame.assert_called_once_with(1)

    def test_x_line_steps_only_x_with_signed_pitch_and_fixed_y(self):
        values = dict(self.values, axis="X", start_x="7", dx="-0.03")
        del values["start_y"], values["dy"]
        line = build_scan("line_scan", self.ref, self.stage.check_ready(), values)
        self.assertEqual((line.nx, line.ny, line.dy), (10, 1, 0.))
        self.assertEqual(list(line.grid()), [(7. - i*.03, 8.) for i in range(10)])
        with self.assertRaisesRegex(ValueError, "holds Y"):
            replace(line, dy=.01).validate()
        with self.assertRaisesRegex(ValueError, "margin"):
            self.build(axis="X", dx=".01", Xhi="6.09")
        with self.assertRaisesRegex(ValueError, "0.003"):
            self.build(axis="X", dx="0.002")

    def test_scan_defaults_and_explicit_presets(self):
        self.assertEqual((self.plan.axis, self.plan.power, self.plan.integration_ms), ("Y", "LOW", 100))
        grid = self.build("grid_scan", power="MIDDLE", integration_ms="350")
        self.assertEqual((grid.axis, grid.nx, grid.ny), ("XY", 10, 10))
        self.assertEqual(grid.preset.label, "Medium")
        self.assertEqual(grid.integration_ms, 350)
        self.assertEqual(grid.settings_label, replace(self.focus, power="MIDDLE", integration_ms=350).settings_label)
        line = self.build(axis="Y", power="HIGH", integration_ms="10000")
        self.assertEqual((line.preset.name, line.integration_ms, line.nx, line.ny), ("HIGH", 10000, 1, 10))
        old_grid = type(grid)("grid_scan", self.ref, grid.origin, grid.limits, 6., 8., .01, -.02)
        self.assertEqual(list(old_grid.validate().grid()), list(grid.grid()))

    def test_invalid_scan_parameters_are_rejected(self):
        for values in (dict(axis="Z"), dict(axis="XY"), dict(axis=""), dict(power="Medium"),
                       dict(power=""), dict(power=1), dict(integration_ms="99"),
                       dict(integration_ms="10001"), dict(integration_ms="100.5"), dict(integration_ms="")):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.build(**values)
        for ms in ("100", 100., True):
            with self.subTest(ms=ms), self.assertRaises(ValueError):
                replace(self.plan, integration_ms=ms).validate()

    def test_geometry_and_user_spacing(self):
        self.assertEqual(list(self.plan.grid()), [(6., 8. - j*.02) for j in range(10)])
        grid = self.build("grid_scan", start_x="7", start_y="6", dx="-0.05", dy="0.12")
        positions = list(grid.grid())
        self.assertEqual(len(set(positions)), 100)
        self.assertEqual(positions[:10], [(7. - i*.05, 6.) for i in range(10)])
        self.assertEqual(positions[10:20], [(7. - i*.05, 6.12) for i in reversed(range(10))])
        self.assertEqual(positions[-1], (7., 6. + 9*.12))

    def test_home_is_allowed_for_fixed_x_but_not_as_a_return_target(self):
        self.ref = replace(self.ref, x=0., y=0.)
        self.stage.pos.update(X=0., Y=0.)
        plan = self.build(dy="0.1")
        self.assertEqual(list(plan.grid())[0], (0., 0.))
        with self.assertRaisesRegex(ValueError, "margin"):
            self.build("grid_scan", dy="0.1")
        self.build("grid_scan", start_x="0.1", dy="0.1").review(self.stage.check_ready())

    def test_both_start_positions_are_absolute_and_independent_of_the_parked_stage(self):
        self.ref = replace(self.ref, x=0., y=0.)
        self.stage.pos.update(X=0., Y=0.)
        for op, axis, count, last in (("line_scan", "Y", 10, (1., 2.45)),
                                      ("line_scan", "X", 10, (1.45, 2.)),
                                      ("grid_scan", "XY", 100, (1., 2.45))):
            with self.subTest(op=op, axis=axis):
                plan = self.build(op, axis=axis, start_x="1", start_y="2", dx=".05", dy=".05")
                plan.review(self.stage.check_ready())
                points = list(plan.grid())
                self.assertEqual((len(points), points[0], points[-1]), (count, (1., 2.), last))
                self.assertEqual(plan.origin, self.stage.pos)
        for params, reason in ((dict(Xlo=".5"), "Current X"),
                               (dict(Ylo=".5"), "Current Y"),
                               (dict(Xhi="1"), "margin"),
                               (dict(start_x="nan"), "finite"),
                               (dict(start_x="13"), "outside"),
                               (dict(Yhi="2.23"), "outside")):
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, reason):
                self.build(**(dict(start_x="1", start_y="2", dy=".05") | params))

    def test_y_line_approaches_both_coordinates_at_focus_then_holds_x(self):
        self.ref = replace(self.ref, x=0., y=0.)
        self.stage.pos.update(X=0., Y=0.)
        self.plan = self.build(start_x="1", start_y="2", dy=".05")
        self.run_mock()
        self.assertEqual(self.events[:3], [("move", "X", 1., False), ("move", "Y", 2., False),
                                           ("on", Power.LOW)])
        self.assertEqual(self.events[4:-1:2], [("move", "Y", 2. + i*.05, True) for i in range(1, 10)])
        self.assertEqual(self.events[-1], ("off", 10))
        for i in range(10):
            point = json.loads((self.folder/f"point_{i+1:04d}.json").read_bytes())
            self.assertEqual(point["position_mm"], dict(X=1., Y=2. + i*.05, Z=self.ref.confirmed_z_mm))

    def test_review_rejects_bad_spacing_bounds_backlash_and_changed_position(self):
        for values in (dict(dx="0"), dict(dy="0.0029"), dict(dx="nan"), dict(dy=""),
                       dict(start_x="0"), dict(start_y=".1"), dict(Xhi="6.09")):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.build("grid_scan", **values)
        with self.assertRaisesRegex(ValueError, "holds X"):
            replace(self.plan, dx=.01).validate()
        rows = self.stage.check_ready()
        rows["Y"]["backlash_counts"] = 500
        with self.assertRaises(ValueError):
            self.build(Ylo="7.81").review(rows)
        for axis in "XYZ":
            with self.subTest(axis=axis), patch.dict(self.stage.pos, {axis: self.stage.pos[axis] + .0002}):
                with self.assertRaisesRegex(ValueError, "changed since Auto Focus"):
                    self.build()
                with self.assertRaisesRegex(ValueError, "moved after review"):
                    self.plan.review(self.stage.check_ready())

    def test_requires_fresh_verified_focus(self):
        with self.assertRaises(RuntimeError):
            FocusPlane.completed(self.ref.session_id, self.focus, dict(self.result, final_z_mm=0.001))
        with self.assertRaises(RuntimeError):
            FocusPlane.completed(w.session_id(), self.focus, self.result)
        self.result["illumination"]["off_verified"] = False
        with self.assertRaises(RuntimeError):
            FocusPlane.completed(self.ref.session_id, self.focus, self.result)
        for ref in (None, replace(self.ref, session_id=w.session_id())):
            self.ctl.focus_plane = ref
            with self.assertRaisesRegex(RuntimeError, "no longer current"):
                self.approve()

    def test_focus_hand_off_survives_automatic_usb_check_and_expires_on_recalibration(self):
        self.ctl.focus_plane = None
        self.stage.pos["Z"] = 0.
        self.ctl.usb["axes"] = self.stage.check_ready()
        self.ctl.last_ui_tick = time.monotonic()
        code = self.ctl.approve(self.focus, self.ctl.review_home(self.focus),
                                focus_settings=(self.focus.preset, self.focus.integration_ms))
        done = Future()
        with patch("raman.controller.acquire", return_value=self.result), \
                patch("raman.controller.session_id", return_value=self.ref.session_id):
            self.ctl.start(code, completion=done)
            self.ctl.thread.join(5)
        self.assertEqual(done.result(1)["state"], "SAVED_LOCAL")
        self.assertEqual(self.ctl.focus_plane, self.ref)
        self.stage.pos["Z"] = self.ref.confirmed_z_mm
        self.ctl.usb["axes"] = self.stage.check_ready()
        with patch("raman.controller.inspect", return_value=dict(self.ctl.usb, errors=[])):
            self.ctl.check(automatic=True)
            self.ctl.thread.join(5)
        self.ctl.review_home(self.plan)
        with patch("raman.controller.calibration.reset_profile"):
            self.ctl.set_calibration()
        self.assertIsNone(self.ctl.focus_plane)

    def test_line_uses_one_dark_one_low_stream_and_same_corrected_axis(self):
        shots = []
        capture = self.sensor.capture

        def record_shot(*, dark):
            shots.append((dark, self.stage.pos.copy()))
            self.assertEqual(self.illuminated, not dark)
            return capture(dark=dark)

        self.sensor.capture = record_shot
        self.ctl.profile = dict(serial=w.ID[1], method="Maximum", reference_cm_1=520.6,
                                peak_cm_1=518.6, previous_offset_cm_1=0., offset_cm_1=2.,
                                excitation_nm=calibration._excitation(2.), snr=30., fwhm_cm_1=9.)
        result = self.run_controller()
        self.assertEqual(result["state"], "SAVED_LOCAL", result["message"])
        self.assertEqual((result["point"], result["total"], result["confirmed_z_mm"]), (10, 10, 4.02))
        self.assertIsNone(self.ctl.focus_plane)
        self.stage.home_for_focus.assert_not_called()
        self.assertEqual(shots[0], (True, self.plan.origin))
        self.assertEqual(shots[1:], [(False, dict(X=x, Y=y, Z=4.02)) for x, y in self.plan.grid()])
        self.assertEqual(self.events[2:-1:2], [("move", "Y", 8.-i*.02, True) for i in range(1, 10)])
        self.assertEqual(self.stage.pos["Z"], 4.02)
        folder = self.base / result["session_id"]
        dark = json.loads((folder / "dark.json").read_bytes())
        self.assertEqual(dark["shift_cm_1"], [v+2. for v in w.AXIS])
        point = json.loads((folder / "point_0001.json").read_bytes())
        self.assertTrue(point["sdk_enabled_during_capture"])
        self.assertIs(point["optical_output_verified"], False)
        self.assertEqual((point["power"], point["integration_ms"]), ("LOW", 100))
        self.assertEqual(point["focus_session_id"], self.ref.session_id)
        self.assertEqual(point["shift_offset_cm_1"], 2.)
        self.check_manifest(folder, "Line Scan", 10)

    def check_manifest(self, folder, kind, count):
        summary, = transfer.results(self.base, folder.name)
        self.assertEqual(summary["kind"], kind)
        names = {"completion.json", "dark.json", "spectra.csv", "illumination.json"}
        names.update(f"point_{i:04d}.json" for i in range(1, count + 1))
        self.assertEqual({f.name for f in transfer._files(folder)}, names)
        self.assertEqual({f.name for f in folder.iterdir()}, names)
        self.sensor.manual_laser.assert_called_once()
        self.assertEqual(self.events[0], ("on", self.plan.preset))
        self.assertEqual(self.events[-1], ("off", count))
        self.assertTrue(all(event[-1] for event in self.events if event[0] == "move"))
        self.assertEqual([event for event in self.events if event[0] == "frame"],
                         [("frame", i, dict(X=x, Y=y, Z=self.plan.sample_z))
                          for i, (x, y) in enumerate(self.plan.grid(), 1)])
        light = json.loads((folder/"illumination.json").read_bytes())
        self.assertEqual(json.loads((folder/"completion.json").read_bytes())["illumination"], light)
        self.assertEqual((light["frames"], light["frame_limit"]), (count, count))
        self.assertIs(light["off_verified"], True)
        self.assertIs(light["stop_at_final_frame"], True)
        self.assertTrue(verified_interval(light["laser_steps"], self.plan.preset, count, live=True))
        self.assertFalse(self.ctl.manual_marker.exists())

    def test_manual_line_no_af_no_upload_and_local_data_has_manual_provenance(self):
        self.ctl.focus_plane = None
        self.stage.pos.update(X=0., Y=2., Z=2.00003)
        self.ctl.usb["axes"] = self.stage.check_ready()
        self.plan = build_manual_scan("line_scan", self.ctl.usb["axes"], dict(axis="Y", dy=".05"))
        with patch.object(self.sensor, "capture", wraps=self.sensor.capture) as capture:
            result = self.run_controller()
        self.assertEqual(result["state"], "SAVED_LOCAL", result["message"])
        self.assertIsNone(result["confirmed_z_mm"])
        self.assertIsNone(self.ctl.focus_plane)
        self.stage.home_for_focus.assert_not_called()
        self.assertEqual({event[1] for event in self.events if event[0] == "move"}, {"Y"})
        self.assertEqual(capture.call_args_list, [call(dark=True)] + [call(dark=False)]*10)
        self.assertEqual(self.stage.pos["Z"], 2.00003)
        folder = self.base / result["session_id"]
        self.check_manifest(folder,"Line Scan",10)
        for i in range(10):
            point = json.loads((folder/f"point_{i+1:04d}.json").read_bytes())
            self.assertEqual(point["focus_mode"], "manual_fixed_z")
            self.assertNotIn("focus_session_id",point)
            self.assertEqual(point["position_mm"],dict(X=0., Y=2.+i*.05, Z=2.00003))

    def test_manual_bounds_and_stale_usb(self):
        rows = self.stage.check_ready()
        settings = dict(dy=".05")
        for change in (dict(Zhi="2"), dict(clearance="0"), dict(sample_z="2"), dict(Xhi="25")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_manual_scan("line_scan", rows, settings | change)
        with self.assertRaisesRegex(ValueError,"referenced"):
            build_manual_scan("line_scan", rows | {"Z":dict(rows["Z"],homed=False)},settings)
        plan = build_manual_scan("line_scan", rows, settings)
        self.assertEqual(plan.limits["X"], (0., 24.))
        self.assertEqual(plan.limits["Y"], (0., 24.))
        with self.assertRaisesRegex(ValueError, "Z moved"):
            plan.review(rows | {"Z":dict(rows["Z"],mm=4.021)})
        self.ctl.last_probe = 0
        with self.assertRaisesRegex(RuntimeError, "Check USB"):
            self.ctl.review_home(plan)

    def test_variable_points_bounds_and_time_budget(self):
        for invalid in ("", "1.5", "-1", "0", 101, True, 2.0):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.build(points=invalid)
        for nx, ny in ((1, 30), (10, 41), (2, 101), ("3.0", 10)):
            with self.subTest(nx=nx, ny=ny), self.assertRaises(ValueError):
                self.build("grid_scan", nx=nx, ny=ny)
        self.assertEqual(list(self.build(points="1").grid()), [(6., 8.)])
        self.assertEqual(self.build("grid_scan", nx=20, ny=20).exposure_count, 400)
        with self.assertRaisesRegex(ValueError, "session limit"):
            self.build("grid_scan", nx=10, ny=25, integration_ms=10000)
        with self.assertRaises(ValueError):
            self.build(axis="Y", points="30", dy=".2")
        with self.assertRaises(ValueError):
            replace(self.plan, nx=3).validate()

    def test_manual_line_30_reports_actual_count(self):
        self.ctl.focus_plane = None
        self.plan = build_manual_scan("line_scan", self.stage.check_ready(),
                                      self.values | dict(axis="Y", points="30"))
        result = self.run_controller()
        self.assertEqual(result["state"], "SAVED_LOCAL", result["message"])
        self.assertEqual((result["scan_type"], result["point"], result["total"]), ("line_scan", 30, 30))
        self.check_manifest(self.base / result["session_id"], "Line Scan", 30)
        self.assertAlmostEqual(self.stage.pos["Y"], 8 - 29 * .02)

    def test_named_manual_line(self):
        from raman.ihub import MLRequest, TransferRequest
        from raman.machine_learning import read_frames
        from raman.session_names import latest_session

        self.plan = build_manual_scan("line_scan", self.stage.check_ready(),
                                      self.values | dict(axis="Y", points="2", scan_name="纯水 01"))
        self.ctl.focus_plane = None
        row = self.run_controller()
        self.assertEqual(row["state"], "SAVED_LOCAL", row["message"])
        self.assertEqual(row["session_id"], "纯水 01")
        folder = self.base / "纯水 01"
        self.check_manifest(folder, "Line Scan", 2)
        for request in (MLRequest, TransferRequest):
            self.assertEqual(request(session_id=folder.name).session_id, folder.name)
        self.assertEqual(len(read_frames(self.base, folder.name, v2=True)["points"]), 2)
        self.assertEqual(latest_session(self.base), folder.name)
        self.assertEqual(transfer.results(self.base)[0]["folder"], folder)

    def test_named_focus_grid_keeps_reference(self):
        self.plan = self.build("grid_scan", nx="2", ny="2", scan_name="R6G 0.1uM_01")
        row = self.run_controller()
        self.assertEqual(row["state"], "SAVED_LOCAL", row["message"])
        self.assertEqual(row["session_id"], "R6G 0.1uM_01")
        folder = self.base / row["session_id"]
        self.check_manifest(folder, "Grid Scan", 4)
        point = json.loads((folder / "point_0001.json").read_bytes())
        self.assertEqual(point["focus_session_id"], self.ref.session_id)

    def test_bad_scan_name_and_late_collision_do_not_start(self):
        for name in ("../outside", r"C:\tmp", "CON", "aux.csv", "LPT1", "foo.", "a:b",
                     "a/b", "a" * 65, "latest", "Laser_Checks", "calibration", w.session_id()):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.ctl.review_home(self.build(scan_name=name))
        self.plan = self.build(scan_name="DI_water_01")
        reviewed = self.ctl.review_home(self.plan)
        code = self.ctl.approve(self.plan, reviewed, focus_settings=self.plan.continuous_settings)
        folder = self.base / self.plan.scan_name
        folder.mkdir()
        with self.assertRaisesRegex(ValueError, "Already exists"):
            self.ctl.start(code)
        self.assertEqual(self.ctl.snapshot()["state"], "IDLE")
        self.assertEqual(list(folder.iterdir()), [])
        self.sensor.manual_laser.assert_not_called()

    def test_linked_rectangular_grid_and_saved_dimensions(self):
        self.plan = self.build("grid_scan", nx="10", ny="25")
        self.run_mock()
        self.check_manifest(self.folder, "Grid Scan", 250)
        self.assertAlmostEqual(self.stage.pos["X"], 6.09)
        self.assertAlmostEqual(self.stage.pos["Y"], 7.52)
        marker = self.folder / "completion.json"
        data = json.loads(marker.read_bytes())
        self.assertEqual((data["plan"]["nx"], data["plan"]["ny"]), (10, 25))
        for dims in (dict(nx=9), dict(nx=1, ny=250), dict(ny=None)):
            marker.write_text(json.dumps(data | {"plan": data["plan"] | dims}), encoding="utf-8")
            with self.assertRaises(transfer.TransferError):
                transfer._measurement(self.folder)

    def inject_clipped_samples(self, points=(), *, counts=None):
        original = self.sensor.capture
        saved = []

        def capture(*, dark):
            raw = original(dark=dark)
            if not dark:
                if counts is not None:
                    for index in range(counts[len(saved)]):
                        raw[index * 101] = 65535
                elif len(saved) + 1 in points:
                    raw[0] = raw[600] = raw[2047] = 65535
                else:
                    raw[0] = 65534
                saved.append(list(raw))
            return raw

        self.sensor.capture = capture
        return saved

    def test_clipping_manual_grid_keeps_first_middle_and_last_without_retry(self):
        self.plan = build_manual_scan("grid_scan", self.stage.check_ready(),
                                      dict(nx=3, ny=2, dx=".02", dy=".03", power="HIGH", integration_ms="300"))
        clips = [1, 3, 6]
        saved = self.inject_clipped_samples(clips)
        with patch.object(w.focus, "measure", wraps=w.focus.measure) as measure:
            result = self.run_controller()
        self.assertEqual(result["state"], "SAVED_LOCAL", result["message"])
        self.assertEqual(measure.call_count, 3)
        self.assertEqual(len(saved), 6)
        folder = self.base / result["session_id"]
        self.check_manifest(folder, "Grid Scan", 6)
        record = json.loads((folder/"completion.json").read_bytes())
        self.assertEqual(record["saturated_points"], clips)
        self.assertEqual(record["point_count"], 6)
        for i, original in enumerate(saved, 1):
            frame = json.loads((folder/f"point_{i:04d}.json").read_bytes())
            self.assertEqual(frame["counts"], original)
            self.assertEqual(frame["saturated"], i in clips)
            self.assertEqual(frame["raw_max"], max(original))
            self.assertEqual(frame["adc_limit"], 65535)
            if i in clips:
                self.assertEqual(frame["saturated_pixels"], [0, 600, 2047])
                self.assertIsNone(frame["score"])
                self.assertIsNone(frame["focus_metrics"]["snr"])
                self.assertEqual(frame["peaks"], [])
            else:
                self.assertEqual(frame["saturated_pixels"], [])
                self.assertIsNotNone(frame["score"])
        with (folder/"spectra.csv").open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 6*2048)
        self.assertEqual([int(r["point"]) for r in rows if r["counts"] == "65535"],
                         [n for n in clips for _ in range(3)])
        self.assertEqual(record["saturation_warning_points"], [])
        self.assertFalse(any("saturat" in event[-1].lower() for event in self.ctl.events))

    def test_clipping_warning_only_above_ten_per_frame(self):
        counts = [0, 1, 9, 10, 10, 11, 0, 12, 10]
        self.plan = self.build(axis="Y", points=len(counts))
        saved = self.inject_clipped_samples(counts=counts)
        self.run_mock()
        record = json.loads((self.folder/"completion.json").read_bytes())
        self.assertEqual(record["point_count"], len(counts))
        self.assertEqual(record["saturation_warning_limit"], 10)
        self.assertEqual(record["saturation_warning_points"], [6, 8])
        self.assertEqual(record["saturated_points"], [2, 3, 4, 5, 6, 8, 9])
        for i, n in enumerate(counts, 1):
            point = json.loads((self.folder/f"point_{i:04d}.json").read_bytes())
            self.assertEqual(point["counts"], saved[i-1])
            self.assertEqual(point["saturated_pixel_count"], n)
            self.assertEqual(point["saturation_warning"], n > 10)
        messages = [event[-1] for event in self.ctl.events]
        self.assertEqual([m.split("  ·")[0] for m in messages if "SATURATED" in m], ["XY 6/9", "XY 8/9"])
        self.assertTrue(any("Saturation warnings at 2 of 9 points" in m for m in messages))

    def test_clipping_linked_line_continues_and_preserves_focus_reference(self):
        self.plan = self.build(axis="X", points=4)
        self.inject_clipped_samples([2])
        self.run_mock()
        self.check_manifest(self.folder, "Line Scan", 4)
        frame = json.loads((self.folder/"point_0002.json").read_bytes())
        self.assertEqual(frame["focus_session_id"], self.ref.session_id)
        self.assertEqual(frame["focus_metrics"]["reason"], "ADC saturation")
        self.assertEqual(json.loads((self.folder/"completion.json").read_bytes())["saturated_points"], [2])

    def test_clipping_does_not_override_real_shutdown_failure(self):
        self.inject_clipped_samples([1])
        self.on_shutdown.side_effect = lambda steps: steps.pop()
        result = self.run_controller()
        self.assertEqual(result["state"], "LASER_FAULT")
        self.assertTrue(self.ctl.manual_marker.is_file())
        folder = self.base/result["session_id"]
        self.assertFalse((folder/"completion.json").exists())
        self.assertEqual(json.loads((folder/"incomplete.json").read_bytes())["saturated_points"], [1])
        self.assertEqual(json.loads((folder/"incomplete.json").read_bytes())["saturation_warning_points"], [])
        with self.assertRaises(transfer.TransferError):
            transfer._files(folder)

    def test_clipping_never_accepts_bad_counts_or_autofocus_evidence(self):
        for plan, raw, reason in (
            (self.focus, [65535]*2048, "saturated"),
            (self.plan, [65536]*2048, "Invalid detector"),
            (self.plan, [65535]*2047, "Invalid detector"),
            (self.plan, [65535]*2047+[-1], "Invalid detector"),
        ):
            with self.subTest(reason=reason):
                light = FocusLight(self.folder, plan, self.cancel, lambda: True, self.ctl.report)
                with self.assertRaisesRegex(RuntimeError, reason):
                    light.receive(1, raw, self.sensor.info)
                self.assertEqual(light.count, 0)
                self.assertFalse(light.received.is_set())

    def test_clipping_dark_still_fails_before_any_light_request(self):
        self.sensor.capture = Mock(return_value=[65535]*2048)
        with self.assertRaisesRegex(RuntimeError, "Dark frame saturated"):
            self.run_mock()
        self.sensor.manual_laser.assert_not_called()
        self.assertFalse((self.folder/"point_0001.json").exists())

    def test_manual_grid_uses_only_xy_and_has_no_focus_dependency(self):
        self.ctl.focus_plane = None
        self.plan = build_manual_scan("grid_scan", self.stage.check_ready(), dict(dx=".02",dy=".03"))
        with patch.object(self.stage, "move", wraps=self.stage.move) as move:
            self.run_mock()
        self.assertEqual(len(move.call_args_list), 99)
        self.assertEqual({c.args[0] for c in move.call_args_list}, {"X", "Y"})
        self.stage.home_for_focus.assert_not_called()
        self.assertEqual(self.on_frame.call_count, 100)
        self.assertEqual(self.stage.pos["Z"], 4.02)
        self.check_manifest(self.folder, "Grid Scan", 100)

    def test_grid_saves_100_points_without_a_second_focus(self):
        self.plan = self.build("grid_scan", power="HIGH", integration_ms="300")
        with patch.object(self.stage, "move", wraps=self.stage.move) as move:
            self.run_mock()
        self.assertEqual({c.args[0] for c in move.call_args_list}, {"X", "Y"})
        self.sensor.configure_integration.assert_called_once_with(300)
        self.assertIs(self.sensor.manual_laser.call_args.args[0], Power.HIGH)
        self.assertEqual(self.on_frame.call_count, 100)
        self.stage.home_for_focus.assert_not_called()
        self.check_manifest(self.folder, "Grid Scan", 100)
        for i, (x, y) in enumerate(self.plan.grid(), 1):
            point = json.loads((self.folder / f"point_{i:04d}.json").read_bytes())
            self.assertEqual(point["position_mm"], dict(X=x, Y=y, Z=4.02))

    def test_transfer_refuses_inconsistent_link_or_missing_point(self):
        self.run_mock()
        marker = self.folder / "completion.json"
        record = json.loads(marker.read_bytes())
        for changes in (dict(scan_type="grid_scan"), dict(zero_search={}), dict(point_count=9),
                        dict(focus_count=1), dict(plan=dict(record["plan"],
                            reference=dict(record["plan"]["reference"], session_id=self.folder.name)))):
            with self.subTest(field=next(iter(changes))):
                w.save(marker, record | changes)
                with self.assertRaises(transfer.TransferError):
                    transfer._files(self.folder)
        w.save(marker, record)
        (self.folder / "point_0004.json").rename(self.folder / "missing.json")
        with self.assertRaises(transfer.TransferError):
            transfer._files(self.folder)

    def test_detector_mismatch_fails_before_motion_or_acquisition(self):
        self.sensor.info["exposure_us"] = 500000
        with patch.object(self.sensor, "capture") as capture, patch.object(self.stage, "move") as move:
            with self.assertRaisesRegex(RuntimeError, "100 ms"):
                self.run_mock()
            capture.assert_not_called()
            move.assert_not_called()

    def test_unconfirmed_off_prevents_motion_completion_and_transfer(self):
        self.sensor.verify_off.side_effect = [None, RuntimeError("OFF unconfirmed")]
        with self.assertRaisesRegex(RuntimeError, "OFF unconfirmed"):
            self.run_mock()
        self.sensor.manual_laser.assert_not_called()
        self.assertEqual(self.stage.pos, dict(X=6., Y=8., Z=4.02))
        self.assertFalse((self.folder / "completion.json").exists())
        with self.assertRaisesRegex(transfer.TransferError, "Incomplete"):
            transfer._files(self.folder)

    def test_scan_records_query_and_reply_delays_once_for_the_complete_stream(self):
        with patch.object(self.ctl, "report", wraps=self.ctl.report) as report:
            self.run_mock()
        messages = [c.kwargs.get("message", "") for c in report.call_args_list]
        self.assertEqual(sum("First query +85 ms, OFF reply +102 ms" in msg for msg in messages), 1)
        self.assertFalse(any("frame 2/2" in msg.lower() for msg in messages))
        record = json.loads((self.folder/"illumination.json").read_bytes())
        self.assertEqual(record["second_off_ack_ms"], 19)
        self.assertEqual(record["first_off_query_ms"], 85)
        self.assertEqual(record["first_off_reply_ms"], 102)

    def test_final_shutdown_on_readback_blocks_completion_despite_later_off(self):
        def retry(steps):
            reason = "Laser OFF not confirmed after enable check (enable=1)"
            steps[13:] = ["1102 ms getLDPowerEnable=1", "1103 ms ERROR " + reason,
                          "1122 ms OFF command accepted", "1138 ms getLDPowerEnable=0",
                          "1158 ms getLDPowerEnable=0", "1159 ms Detector frames completed 10",
                          "1179 ms getLDPowerEnable=0"]
            raise RuntimeError(f"Hamamatsu {reason}. Final SDK readback OFF. Verify at the instrument.")
        self.on_shutdown.side_effect = retry
        result = self.run_controller()
        self.assertEqual(result["state"], "LASER_FAULT", result["message"])
        self.assertTrue(self.ctl.manual_marker.is_file())
        self.sensor.manual_laser.assert_called_once()
        self.assertEqual(self.events[-1], ("off", 10))
        folder = self.base/result["session_id"]
        self.assertFalse((folder/"completion.json").exists())
        with self.assertRaises(transfer.TransferError):
            transfer._files(folder)

    def test_missing_final_off_readback_uses_existing_verify_off_lock(self):
        self.on_shutdown.side_effect = lambda steps: steps.pop()
        result = self.run_controller()
        self.assertEqual(result["state"], "LASER_FAULT", result["message"])
        self.assertTrue(self.ctl.laser_fault)
        self.assertTrue(self.ctl.manual_marker.is_file())
        with self.assertRaisesRegex(RuntimeError, "Local fault clearance required"):
            self.ctl.check(automatic=True)

    def test_transfer_rejects_mismatched_stream_record_or_frame_number(self):
        self.run_mock()
        evidence = self.folder/"illumination.json"
        point = self.folder/"point_0004.json"
        for path, change in ((evidence, dict(off_verified=False)), (evidence, dict(frames=9)),
                             (evidence, dict(stop_at_final_frame=False)), (point, dict(stream_frame=3)),
                             (point, dict(acquired_frames=2, saved_frame=2))):
            with self.subTest(change=change):
                original = path.read_bytes()
                w.save(path, json.loads(original) | change)
                with self.assertRaises(transfer.TransferError):
                    transfer._files(self.folder)
                path.write_bytes(original)

    def test_transfer_cannot_treat_scan_with_missing_evidence_as_archived_shots(self):
        self.run_mock()
        (self.folder/"illumination.json").rename(self.folder/"missing.json")
        with self.assertRaises(transfer.TransferError):
            transfer._files(self.folder)
        marker = self.folder/"completion.json"
        record = json.loads(marker.read_bytes())
        del record["illumination"]
        w.save(marker, record)
        with self.assertRaises(transfer.TransferError):
            transfer._files(self.folder)
