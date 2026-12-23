"""Stationary preflight requirements shared by manual control and recovery."""
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk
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

    def test_unhomed_manual_review_keeps_laser_off(self):
        app = Mock(ctl=self.ctl)
        with patch("station.messagebox.showinfo") as notice:
            Station.review_laser_on(app, Power.MIDDLE, 321, start_monitor=True)
        notice.assert_not_called()
        self.assertIn("Not homed", app.laser.append.call_args.args[0])
        app.dialog.assert_not_called()
        app.start_manual.assert_not_called()
        app.power.set.assert_called_once_with(Power.LOW.label)

    def test_cancel_is_default(self):
        for row in self.axes.values():
            row.update(homed=True, mm=row["counts"] / motion.COUNTS_PER_MM,
                       status_bits=0x90300500, controller_limits_set=False)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        app = Mock(ctl=self.ctl, root=root, main=ttk.Frame(root), manual_review=None)
        app.main.pack()
        app.clear_review.side_effect = lambda: Station.clear_review(app)
        app.power.get.return_value = Power.MIDDLE.label
        with patch.object(ttk.Button, "focus_set", autospec=True) as focus:
            Station.review_laser_on(app, Power.MIDDLE, 321, start_monitor=False)
        app.show.assert_not_called()
        win = app.review_panel
        self.assertIs(win.master, root)
        focus.assert_called_once()
        cancel = focus.call_args.args[0]
        self.assertEqual(cancel["text"], "Cancel")
        self.assertTrue(any(Power.MIDDLE.label in child["text"] and "321 ms" in child["text"]
                            for child in win.winfo_children()[0].winfo_children()
                            if isinstance(child, ttk.Label)))
        cancel.invoke()
        self.assertFalse(win.winfo_exists())
        app.start_manual.assert_not_called()
        app.power.set.assert_called_once_with(Power.LOW.label)
