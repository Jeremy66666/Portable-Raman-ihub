"""Offline station tests. Events control the worker at a known exposure."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from raman import controller, transfer, workflow


class StationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.station = controller.Controller(self.root)
        self.exposing = threading.Event()
        self.release = threading.Event()
        self.paused = threading.Event()

        def replace(module, name, **kwargs):
            p = patch.object(module, name, **kwargs)
            mock = p.start()
            self.addCleanup(p.stop)
            return mock

        self.stage = workflow.DemoStage(workflow.DEMO)
        self.stage.move = Mock(wraps=self.stage.move)
        self.sensor = workflow.DemoSensor(self.stage)
        self.sensor.info.update(model=workflow.ID[0], serial=workflow.ID[1],
                                pixels=2048, adc_bits=16, laser_enabled=False)
        self.motor = replace(workflow, "Kinesis", return_value=self.stage)
        self.scan_sensor = replace(workflow, "Spectrometer", return_value=self.sensor)
        self.dark_sensor = replace(controller, "Spectrometer")
        self.dark_device = self.dark_sensor.return_value.__enter__.return_value
        self.dark_device.info = self.sensor.info.copy()
        self.dark_device.capture.return_value = [3750] * 2048
        self.inspect = replace(controller, "inspect", side_effect=AssertionError("USB access"))
        self.upload = replace(transfer, "upload", side_effect=AssertionError("Unexpected upload"))
        self.addCleanup(self._finish)

    def _finish(self):
        if self.station.active:
            self.station.stop()
        self.release.set()
        if hasattr(self.station, "thread"):
            self.station.thread.join(10)
            self.assertFalse(self.station.thread.is_alive())
        self.upload.assert_not_called()
        self.inspect.assert_not_called()

    def _join(self, expected):
        self.station.thread.join(10)
        self.assertFalse(self.station.thread.is_alive())
        self.assertFalse(self.station.active)
        state = self.station.snapshot()
        self.assertEqual(state["state"], expected, state["message"])
        return state

    def _block_exposure(self):
        self.exposing.set()
        if not self.release.wait(10):
            raise RuntimeError("Test did not release the exposure.")

    def _start_scan(self, simulated):
        capture = self.sensor.capture
        report = self.station.report

        def gated_capture(*, dark):
            if not dark and not self.exposing.is_set():
                self._block_exposure()
            return capture(dark=dark)

        def notify(**change):
            report(**change)
            if change.get("state") == "PAUSED":
                self.paused.set()

        self.sensor.capture = Mock(side_effect=gated_capture)
        self.station.report = notify
        if simulated:
            with patch.object(workflow, "DemoStage", return_value=self.stage), \
                 patch.object(workflow, "DemoSensor", return_value=self.sensor):
                state = self.station.simulate()
                self.assertTrue(self.exposing.wait(5))
            self.session = self.root / "simulation" / state["session_id"]
        else:
            rows = self.stage.check_ready()
            self.station.usb = dict(usb_ok=True, axes={
                axis: dict(row, homed=True, moving=False) for axis, row in rows.items()
            })
            self.station.last_probe = time.monotonic()
            state = self.station.start(self.station.approve(workflow.DEMO))
            self.assertTrue(self.exposing.wait(5))
            self.session = self.root / state["session_id"]
        self.station.pause()
        self.assertEqual(self.station.snapshot()["state"], "PAUSING")
        self.assertTrue(self.station.hold.is_set())
        self.assertFalse(self.paused.is_set())

    def _wait_for_pause(self):
        self.release.set()
        self.assertTrue(self.paused.wait(5))
        self.assertEqual(self.station.snapshot()["state"], "PAUSED")
        self.assertTrue(self.station.active)
        self.assertTrue((self.session / "focus_0001.json").is_file())
        self.assertEqual(self.sensor.capture.call_args_list, [call(dark=True), call(dark=False)])
        self.assertEqual(self.stage.move.call_count, 1)
        self.assertFalse((self.session / "completion.json").exists())

    def test_resume_continues_the_same_simulation(self):
        self._start_scan(simulated=True)
        self._wait_for_pause()
        self.station.resume()
        self.assertFalse(self.station.hold.is_set())
        state = self._join("SIMULATED")
        self.assertEqual(state["session_id"], self.session.name)
        self.assertEqual(state["point"], 4)
        self.assertEqual(self.sensor.capture.call_count, 45)
        self.assertEqual(len(list(self.session.glob("focus_*.json"))), 40)
        self.assertEqual(len(list(self.session.glob("point_*.json"))), 4)
        self.assertTrue((self.session / "completion.json").is_file())
        self.motor.assert_not_called()
        self.scan_sensor.assert_not_called()

    def test_stop_while_paused_does_not_move_or_expose_again(self):
        self._start_scan(simulated=False)
        self._wait_for_pause()
        with self.assertRaises(RuntimeError):
            self.station.dark()
        self.dark_sensor.assert_not_called()
        self.assertEqual(self.station.stop()["state"], "STOPPING")
        self.station.resume()
        self._join("STOPPED")
        self.assertFalse(self.station.hold.is_set())
        self.assertEqual(self.stage.move.call_count, 1)
        self.assertEqual(self.sensor.capture.call_count, 2)
        self.assertFalse((self.session / "completion.json").exists())
        saved = json.loads((self.session / "incomplete.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "STOPPED")

    def test_resume_rechecks_position_before_another_move(self):
        self._start_scan(simulated=False)
        self._wait_for_pause()
        self.stage.pos["Z"] += .01
        self.station.resume()
        self.assertIn("outside tolerance", self._join("ERROR")["message"])
        self.assertEqual(self.stage.move.call_count, 1)
        self.assertEqual(self.sensor.capture.call_count, 2)
        self.assertFalse((self.session / "completion.json").exists())

    def test_resume_can_withdraw_a_pending_pause(self):
        self._start_scan(simulated=False)
        self.station.resume()
        self.assertEqual(self.station.snapshot()["state"], "SCANNING")
        self.assertFalse(self.station.hold.is_set())
        self.station.stop()
        self.release.set()
        self._join("STOPPED")
        self.assertFalse(self.paused.is_set())

    def _check_dark_only(self):
        self.motor.assert_not_called()
        self.stage.move.assert_not_called()
        self.scan_sensor.assert_not_called()
        self.dark_sensor.return_value.__exit__.assert_called_once()
        self.assertEqual(self.dark_device.method_calls, [call.capture(dark=True)])

    def test_standalone_dark_saves_one_local_frame(self):
        self.station.dark()
        state = self._join("DARK_SAVED")
        self._check_dark_only()
        self.assertEqual(state["task_id"], "")
        self.assertEqual(state["destination"], "")
        self.assertEqual(self.station.display_kind, "Dark reference")
        files = [p for p in self.root.rglob("*") if p.is_file()]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].parent, self.root / "dark_frames")
        self.assertEqual(files[0].suffix, ".json")
        frame = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(frame["phase"], "dark")
        self.assertEqual(frame["counts"], [3750] * 2048)
        self.assertEqual(frame["shift_cm_1"], workflow.AXIS)
        self.assertIs(frame["instrument"]["laser_enabled"], False)

    def test_dark_requires_laser_off_readback_before_capture(self):
        self.dark_device.info["laser_enabled"] = True
        self.station.dark()
        self.assertIn("laser OFF", self._join("ERROR")["message"])
        self.dark_device.capture.assert_not_called()
        self.motor.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_saturated_dark_is_not_saved(self):
        self.dark_device.capture.return_value[100] = 65535
        self.station.dark()
        self.assertIn("saturated", self._join("ERROR")["message"])
        self._check_dark_only()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_stop_discards_an_in_flight_dark_exposure(self):
        def capture(*, dark):
            self._block_exposure()
            return [3750] * 2048

        self.dark_device.capture.side_effect = capture
        self.station.dark()
        self.assertTrue(self.exposing.wait(5))
        self.station.pause()
        self.assertEqual(self.station.snapshot()["state"], "DARK")
        self.assertFalse(self.station.hold.is_set())
        self.station.stop()
        self.release.set()
        self._join("STOPPED")
        self._check_dark_only()
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
