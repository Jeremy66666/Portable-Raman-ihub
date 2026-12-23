"""Synthetic controllers and a withdrawn Tk window. No USB, emission or motion."""
import json
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

from raman import motion, reference
from raman.controller import Controller
from raman.live import LiveFrames
from raman.spectrometer import Power
from raman.wheel import WheelReview, monitor_bounds
from raman.workflow import ID
from station import Station


def feedback():
    cfg = dict(motion.Z_HOME_PROFILE, soft_mode=1, cw_position=863874, ccw_position=0)
    lo, hi = motion.UNSET_STAGE_LIMITS
    return {a: dict(serial=motion.SERIALS[a], model="KDC101", enabled=True, homed=True,
                    moving=False, faults=[], counts=count, mm=count/motion.COUNTS_PER_MM,
                    age_ms=10, travel_mode=1, status_bits=0x80000400, issues=[motion.READ_ONLY],
                    controller_configuration=cfg.copy(), controller_limits_set=False,
                    min_mm=None, max_mm=None, stage_min_counts=lo, stage_max_counts=hi)
            for a, count in zip("XYZ", (67800, 862900, 784321))}


def info():
    return dict(model=ID[0], serial=ID[1], firmware="mock", laser_enabled=False,
                pixels=2048, adc_bits=16, saturation=65535)


def prepare(ctl):
    ctl.usb = dict(usb_ok=True, axes=feedback(), sensor=info())
    ctl.last_probe = time.monotonic()
    return ctl.usb["axes"]


def elements(parent, cls):
    for element in parent.winfo_children():
        if isinstance(element, cls):
            yield element
        yield from elements(element, cls)


class WheelTests(unittest.TestCase):
    def test_full_travel_only_for_supervision(self):
        rows = feedback()
        self.assertEqual(monitor_bounds(rows), dict.fromkeys("XYZ", (0, 25)))
        for count in (0, 370611, 863873, 863874):
            for row in rows.values():
                row.update(counts=count, mm=count/motion.COUNTS_PER_MM)
            WheelReview.review(rows, monitor_bounds(rows))
        for count in (-1, 863875):
            rows["Y"].update(counts=count, mm=count/motion.COUNTS_PER_MM)
            with self.assertRaises(RuntimeError):
                WheelReview.review(rows, monitor_bounds(rows))
        self.assertEqual(motion.LEGACY_MAX_MM, dict(X=24, Y=24, Z=20))

    def test_controller_limits_win(self):
        rows = feedback()
        rows["X"].update(controller_limits_set=True, min_mm=1, max_mm=7,
                         stage_min_counts=34555, stage_max_counts=241885)
        limits = monitor_bounds(rows)
        self.assertEqual(limits["X"], (1, 7))
        plan = WheelReview.review(rows, limits)
        for pair in ((0, 25), (1, 8), (1, float("nan")), (1, float("inf"))):
            with self.assertRaises(ValueError):
                WheelReview.review(rows, dict(limits, X=pair))
        rows["X"]["counts"] = 300000
        with self.assertRaises(RuntimeError):
            plan.check(rows)

    def test_stale_moving_unhomed_or_limit(self):
        for update in (dict(homed=False), dict(moving=True), dict(enabled=False),
                       dict(status_bits=1), dict(status_bits=2), dict(status_bits=0x200),
                       dict(status_bits=12), dict(age_ms=2*motion.POLL_MS),
                       dict(controller_configuration={}), dict(faults=["error"])):
            rows = feedback()
            rows["Y"].update(update)
            with self.subTest(update=update), self.assertRaises(RuntimeError):
                WheelReview.review(rows, monitor_bounds(rows))

    def test_single_saves_only_when_still_and_records_actual_xyz(self):
        rows = feedback()
        wheel = WheelReview.review(rows, monitor_bounds(rows))
        notify = Mock()
        with tempfile.TemporaryDirectory() as temp, patch("raman.wheel.time.monotonic") as clock:
            folder = Path(temp)
            frames = LiveFrames(folder, Power.MIDDLE, None, dict.fromkeys("XYZ", 0), Mock(), notify,
                                wheel=wheel, integration_ms=350, start_monitor=True)
            try:
                clock.return_value = 1.
                frames.observe(rows, fixed=True)
                self.assertFalse(frames.single())
                self.assertEqual(frames.request(), "monitor")
                frames.receive("monitor", [1]*2048, info())
                rows["X"].update(counts=44000, moving=True)
                frames.observe(rows)
                self.assertFalse(frames.single())
                rows["X"]["moving"] = False
                frames.observe(rows)
                clock.return_value = 2.
                frames.observe(rows)
                self.assertTrue(frames.single())
                self.assertEqual(frames.request(), "single")
                rows["X"]["counts"] += 20
                frames.observe(rows)
                frames.receive("single", [2]*2048, info())
                self.assertIn("discarded", notify.call_args.args[0])
                self.assertFalse(list(folder.glob("single*")))
                clock.return_value = 3.
                frames.observe(rows)
                self.assertTrue(frames.single())
                self.assertEqual(frames.request(), "single")
                frames.receive("single", [3]*2048, info())
                self.assertEqual(frames.request(), "monitor")
            finally:
                frames.close()
            saved, = folder.glob("single*.json")
            record = json.loads(saved.read_text())
            self.assertEqual(record["measured_counts"], dict(X=44020, Y=862900, Z=784321))
            self.assertEqual(record["integration_ms"], 350)
            self.assertEqual(record["power_code"], 2)
            self.assertEqual(record["counts"], [3]*2048)


class ControlTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.ctl = Controller(Path(temp)/"sessions")
        self.rows = prepare(self.ctl)
        self.stage = self.enterContext(patch.object(reference, "Kinesis")).return_value.__enter__.return_value
        self.stage.status.return_value = self.rows
        self.sensor = self.enterContext(patch.object(reference, "Spectrometer")).return_value
        self.sensor.__enter__.return_value = self.sensor
        self.sensor.info, self.sensor.last_steps = info(), []
        self.sensor.configure_integration.side_effect = lambda ms: self.sensor.info.update(
            exposure_us=ms*1000, cycle_us=(ms+100)*1000)

    def start(self, direct=True):
        ctl = self.ctl
        wheel = WheelReview.review(self.rows, monitor_bounds(self.rows))
        review = ctl.reference_ready(Power.LOW)
        ctl.last_ui_tick = time.monotonic()
        ctl.laser_on(review, wheel=wheel, integration_ms=470, start_monitor=direct)
        ctl.thread.join(3)
        self.assertFalse(ctl.thread.is_alive())
        self.assertTrue(all(c[0]=="status" for c in self.stage.method_calls))

    def test_direct_monitor_at_current_xyz_and_end_off(self):
        ctl = self.ctl
        def run(power, guard, enabled, frames):
            guard()
            enabled()
            guard()
            self.assertEqual(frames.request(), "monitor")
            frames.receive("monitor", [4]*2048, self.sensor.info)
            ctl.detector_request(single=False)
            self.assertTrue(ctl.cancel.is_set())
        self.sensor.manual_laser.side_effect = run
        self.start()
        self.sensor.configure_integration.assert_called_once_with(470)
        self.assertEqual(ctl.state["state"], "LASER_DISABLED", ctl.state["message"])
        self.assertFalse(ctl.manual_marker.exists())
        self.assertEqual(ctl.frame["measured_counts"]["Z"], 784321)
        self.assertEqual(ctl.frame["instrument_at_open"]["exposure_us"], 470000)
        result, = ctl.manual_marker.parent.glob("*/readback.json")
        record = json.loads(result.read_text())
        self.assertTrue(record["monitor_session"])
        self.assertEqual(record["stop_trigger"]["detail"], "End Monitor")
        self.assertFalse(record["motor_commands"])

    def test_existing_laser_on_preview_remains_a_toggle(self):
        ctl = self.ctl
        def run(power, guard, enabled, frames):
            guard()
            enabled()
            self.assertIsNone(frames.request())
            ctl.detector_request(single=False)
            self.assertEqual(frames.request(), "monitor")
            ctl.detector_request(single=False)
            self.assertFalse(ctl.cancel.is_set())
            ctl.laser_off()
            self.assertTrue(ctl.cancel.is_set())
        self.sensor.manual_laser.side_effect = run
        self.start(False)
        self.assertEqual(ctl.state["state"], "LASER_DISABLED", ctl.state["message"])

    def test_limit_on_fresh_recheck_blocks_enable(self):
        self.stage.status.return_value = dict(self.rows, Y=dict(self.rows["Y"], status_bits=1))
        self.start()
        self.sensor.manual_laser.assert_not_called()
        self.assertEqual(self.ctl.state["state"], "ERROR")
        self.assertIn("limit", self.ctl.state["message"])

    def test_timing_failure_no_emission(self):
        self.sensor.configure_integration.side_effect = RuntimeError("timing failed")
        self.start()
        self.sensor.manual_laser.assert_not_called()
        self.assertFalse(self.ctl.manual_marker.exists())
        self.assertIn("timing failed", self.ctl.state["message"])

    def test_limit_during_manual_retains_fault_until_review(self):
        def run(power, guard, enabled, frames):
            guard()
            enabled()
            self.rows["Y"]["status_bits"] |= 1
            guard()
        self.sensor.manual_laser.side_effect = run
        self.start()
        self.assertTrue(self.ctl.manual_marker.exists())
        self.assertTrue(self.ctl.laser_fault)
        self.assertEqual(self.ctl.state["state"], "LASER_FAULT")


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.addClassCleanup(cls.root.destroy)

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.ctl = Controller(Path(temp)/"sessions")
        self.rows = prepare(self.ctl)
        self.preflight = self.enterContext(patch.object(self.ctl, "check_manual_position"))
        self.preflight.return_value.is_alive.return_value = False
        self.ctl.thread = self.preflight.return_value
        self.start = self.enterContext(patch.object(self.ctl, "laser_on"))
        self.enterContext(patch.object(self.root, "after"))
        self.enterContext(patch.object(self.root, "state", return_value="normal"))
        self.enterContext(patch.object(self.root, "grab_current", return_value=None))
        self.warning = self.enterContext(patch("station.messagebox.showwarning"))
        self.app = Station(self.root, self.ctl)
        self.show = self.enterContext(patch.object(self.app, "show"))
        self.addCleanup(self.clear)

    def clear(self):
        for w in self.root.winfo_children():
            w.destroy()

    def review(self):
        app = self.app
        app.integration.set("0350")
        app.power.set("Medium")
        app.monitor_btn.invoke()
        self.preflight.assert_called_once()
        app.finish_manual_check()
        self.warning.assert_not_called()
        self.start.assert_not_called()
        self.show.assert_not_called()
        win = app.review_panel
        self.assertIsNotNone(win)
        self.assertIs(win.master, app.main.master)
        choices = list(elements(win, ttk.Entry))
        self.assertEqual([e.get() for e in choices], ["0", "25"]*3)
        approved, = elements(win, ttk.Checkbutton)
        confirm, = [b for b in elements(win, ttk.Button) if b.cget("text").startswith("Laser ON + Monitor")]
        return approved, confirm, choices

    def test_monitor_uses_current_position_power_timing_and_review(self):
        self.assertEqual(self.app.integration.get(), "100")
        self.assertEqual(tuple(self.app.power["values"]), ("Low", "Medium", "High"))
        approved, confirm, choices = self.review()
        confirm.invoke()
        self.start.assert_not_called()
        approved.invoke()
        choices[0].insert("end", ".1")
        confirm.invoke()
        self.start.assert_not_called()
        approved.invoke()
        confirm.invoke()
        self.start.assert_called_once()
        args, kwargs = self.start.call_args
        self.assertEqual(args[0][2], Power.MIDDLE)
        self.assertEqual(kwargs["wheel"].bounds()["X"], (.1, 25))
        self.assertEqual(kwargs["integration_ms"], 350)
        self.assertTrue(kwargs["start_monitor"])

    def test_invalid_timing_never_probes(self):
        self.app.integration.set("10001")
        self.app.monitor_btn.invoke()
        self.warning.assert_not_called()
        self.assertIn("[ERROR]", self.app.raman.box.get("1.0", "end"))
        self.preflight.assert_not_called()
        self.start.assert_not_called()

    def test_stop_dismisses_inline_review_without_enabling(self):
        approved, confirm, choices = self.review()
        self.assertTrue(confirm.instate(["disabled"]))
        self.assertFalse(choices[0].master.winfo_manager())
        approved.invoke()
        self.app.stop_btn.invoke()
        self.assertIsNone(self.app.review_panel)
        self.assertEqual(self.app.power.get(), "Low")
        self.start.assert_not_called()

    def test_changed_timing_cancels_review(self):
        approved, confirm, _ = self.review()
        approved.invoke()
        self.app.integration.set("490")
        confirm.invoke()
        self.start.assert_not_called()
        self.assertEqual(self.app.power.get(), "Low")

    def test_review_timeout_never_enables(self):
        approved, confirm, _ = self.review()
        approved.invoke()
        with patch("station.time.monotonic", return_value=time.monotonic()+65):
            confirm.invoke()
        self.start.assert_not_called()

    def test_hardware_limit_disables_monitor_and_laser_on(self):
        self.rows["Y"]["status_bits"] |= 1
        self.app.tick()
        for btn in (self.app.monitor_btn, self.app.ld_btn):
            self.assertTrue(btn.instate(["disabled"]))
        self.preflight.assert_not_called()
        self.start.assert_not_called()
