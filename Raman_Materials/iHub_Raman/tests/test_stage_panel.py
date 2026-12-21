"""Run Tk with no device connection. All commands go to a mock."""
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from station import Station
from raman.controller import Controller
from raman.motion import COUNTS_PER_MM
from tests.test_manual_controller import feedback


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.addClassCleanup(cls.root.destroy)
        cls.ctl = Controller()
        cls.app = Station(cls.root, cls.ctl)
        cls.panel = cls.app.stages

    def setUp(self):
        self.submit = self.enterContext(patch.object(self.ctl, "manual"))
        self.popup = self.enterContext(patch("station.messagebox.askokcancel", return_value=True))
        self.error = self.enterContext(patch("station.messagebox.showwarning"))
        self.rows = feedback()
        self.ctl.usb = dict(usb_ok=True, axes=self.rows)
        self.ctl.last_probe = time.monotonic()
        self.panel.refresh(self.rows, True, False, "IDLE", None)

    def test_home_shortcuts_are_first_and_manual_inputs_start_hidden(self):
        self.assertEqual(self.panel.winfo_manager(), "")
        bar = self.app.bar
        self.assertEqual(self.panel.summary["text"], "Not homed: X Y Z")
        for axis in "XYZ":
            self.assertIs(self.panel.buttons[axis, "home"].master, bar.groups[0])
        self.assertIs(self.panel.toggle_btn.master, bar.groups[0])
        self.assertIs(self.app.stop_btn.master, bar.groups[1])
        self.panel.toggle_btn.invoke()
        try:
            sequence = self.panel.master.pack_slaves()
            self.assertIs(sequence[sequence.index(self.app.tools)+1], self.panel)
            self.panel.fields["Y", "target"][0].set("1.23")
            self.assertFalse(self.app.stop_btn.instate(["disabled"]))
        finally:
            self.panel.toggle_btn.invoke()
        self.assertEqual(self.panel.winfo_manager(), "")
        self.assertEqual(self.panel.fields["Y", "target"][0].get(), "1.23")
        self.submit.assert_not_called()
        self.popup.assert_not_called()
        self.error.assert_not_called()

    def test_compact_status_tracks_axis_and_expired_readbacks(self):
        rows = {a: dict(row, homed=a!="Z") for a,row in self.rows.items()}
        self.panel.refresh(rows, True, False, "IDLE", None)
        self.assertEqual(self.panel.summary["text"], "Not homed: Z")
        self.panel.refresh(rows, False, True, "HOMING", "Z")
        self.assertEqual(self.panel.summary["text"], "Homing Z")
        rows = dict(rows, Z=dict(rows["Z"], homed=True))
        self.panel.refresh(rows, True, False, "IDLE", None)
        self.assertEqual(self.panel.summary["text"], "All axes homed")
        self.panel.refresh(rows, False, False, "IDLE", None)
        self.assertEqual(self.panel.summary["text"], "Refresh USB")

    def test_separate_home_actions_and_default_cancel(self):
        for axis in "XYZ":
            b = self.panel.buttons[axis, "home"]
            self.assertEqual(b["text"], "Home " + axis)
            b.invoke()
            self.assertEqual(self.submit.call_args.args[0].axis, axis)
            self.assertEqual(self.submit.call_args.args[0].action, "home")
            self.assertEqual(self.popup.call_args.kwargs["default"], "cancel")
            for action in ("+", "-", "move"):
                self.assertTrue(self.panel.buttons[axis, action].instate(["disabled"]))
        self.popup.return_value = False
        self.panel.buttons["Z", "home"].invoke()
        self.assertEqual(self.submit.call_count, 3)
        self.error.assert_not_called()

    def test_step_and_absolute_use_shared_scan_settings(self):
        for axis in "XYZ":
            self.rows[axis] = dict(self.rows[axis], homed=True, counts=COUNTS_PER_MM, mm=1)
        self.panel.refresh(dict(self.rows), True, False, "IDLE", None)
        for a in "XYZ":
            self.panel.fields[a, "lo"][0].set("0.5")
            self.assertEqual(self.app.values[a+"lo"], "0.5")
            self.app.values[a+"hi"] = "2"
            self.panel.sync_limits()
            self.panel.fields[a, "target"][0].set("1.25")
            for key, target in (("-", .99), ("+", 1.01), ("move", 1.25)):
                self.panel.buttons[a, key].invoke()
                cmd = self.submit.call_args.args[0]
                self.assertEqual((cmd.axis, cmd.target_mm, cmd.limits), (a, target, (.5, 2)))
        self.assertEqual(self.submit.call_count, 9)
        self.error.assert_not_called()

    def test_stale_readings_and_busy_lock_out_buttons(self):
        for fresh, busy, state, axis in [(False, False, "IDLE", None), (True, True, "ARMED", None),
                                         (False, True, "HOMING", "Z"), (True, True, "SIMULATING", None)]:
            self.panel.refresh(self.rows, fresh, busy, state, axis)
            self.assertTrue(all(b.instate(["disabled"]) for b in self.panel.buttons.values()))
            self.assertFalse(self.app.stop_btn.instate(["disabled"]))
        self.submit.assert_not_called()

    def test_chart_labels_existing_and_exported_simulation(self):
        plot = self.app.plot
        self.enterContext(patch.object(plot, "winfo_width", return_value=820))
        self.enterContext(patch.object(plot, "winfo_height", return_value=340))
        for kind, simulated in (("Simulation", False), ("Saved frame", True), ("Acquisition", False)):
            plot.update_frame(dict(phase="point", counts=[3800]*2048, simulated=simulated), kind, [])
            texts = [plot.itemcget(i, "text") for i in plot.find_all() if plot.type(i) == "text"]
            self.assertEqual(any("1002 and 1580" in s for s in texts), kind != "Acquisition")
