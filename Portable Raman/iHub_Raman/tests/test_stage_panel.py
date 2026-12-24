"""Run Tk with no device connection. All commands go to a mock."""
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from station import Station
from raman.controller import Controller
from raman.motion import COUNTS_PER_MM, UNSET_STAGE_LIMITS
from tests.test_kdc_qt_compat import CONFIG
from tests.test_manual_controller import feedback


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.addClassCleanup(cls.root.destroy)
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.ctl = Controller(folder / "sessions")
        queue = cls.enterClassContext(patch.object(cls.ctl, "_queue", side_effect=AssertionError(
            "Offline panel tests cannot start a device worker")))
        cls.addClassCleanup(queue.assert_not_called)
        cls.enterClassContext(patch.object(cls.root, "after"))
        cls.app = Station(cls.root, cls.ctl)
        cls.panel = cls.app.stages

    def setUp(self):
        self.submit = self.enterContext(patch.object(self.ctl, "manual"))
        self.popup = self.enterContext(patch("station.messagebox.askokcancel", return_value=True))
        self.error = self.enterContext(patch("station.messagebox.showwarning"))
        self.rows = feedback()
        for row in self.rows.values():
            row.update(age_ms=10, status_bits=0x90300100, travel_mode=1, issues=[],
                       controller_configuration=CONFIG.copy(), controller_limits_set=False,
                       stage_min_counts=UNSET_STAGE_LIMITS[0], stage_max_counts=UNSET_STAGE_LIMITS[1])
        self.ctl.usb = dict(usb_ok=True, axes=self.rows)
        self.ctl.last_probe = time.monotonic()
        self.panel.refresh(self.rows, True, False, "IDLE", None)

    def test_home_shortcuts_are_first_and_manual_inputs_start_hidden(self):
        self.assertEqual(self.panel.winfo_manager(), "")
        bar = self.app.bar
        self.assertFalse(hasattr(self.panel, "summary"))
        self.assertIs(self.app.monitor_btn.master, bar.groups[-1])
        self.assertIs(self.app.single_btn.master, bar.groups[-1])
        self.assertTrue(all(self.panel.positions[a][0]["text"] == "Not homed" for a in "XYZ"))
        for axis in "XYZ":
            self.assertIs(self.panel.buttons[axis, "home"].master, bar.groups[0])
        self.assertIs(self.panel.all_home.master, bar.groups[0])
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

    def test_manual_panel_tracks_axis_and_expired_readbacks(self):
        rows = {a: dict(row, homed=a!="Z") for a,row in self.rows.items()}
        self.panel.refresh(rows, True, False, "IDLE", None)
        self.assertEqual(self.panel.positions["Z"][0]["text"], "Not homed")
        self.panel.refresh(rows, False, True, "HOMING", "Z")
        self.assertEqual(self.panel.positions["Z"][0]["text"], "Homing")
        rows = dict(rows, Z=dict(rows["Z"], homed=True))
        self.panel.refresh(rows, True, False, "IDLE", None)
        self.assertTrue(all(self.panel.positions[a][0]["text"] == "Homed" for a in "XYZ"))
        self.panel.refresh(rows, False, False, "IDLE", None)
        self.assertEqual(self.panel.positions["Z"][0]["text"], "Check USB")

    def test_homed_at_switch_blocks_motion_and_light(self):
        app = self.app
        for bit in (1, 2):
            rows = {a: dict(row, homed=True, status_bits=0x90300504 | (bit if a=="X" else 0))
                    for a, row in self.rows.items()}
            with patch.object(self.ctl, "usb", dict(usb_ok=True, axes=rows)) as usb, \
                    patch.object(app, "last_usb", usb), patch.object(app.root, "after"):
                app.tick()
                self.assertEqual(self.panel.positions["X"][0]["text"], "Limit active")
                self.assertTrue(all(b.instate(["disabled"]) for b in self.panel.buttons.values()))
                for button in (app.scan_btn, app.line_btn, app.ld_btn, app.monitor_btn,
                               self.panel.all_home):
                    self.assertTrue(button.instate(["disabled"]))
                self.assertFalse(app.stop_btn.instate(["disabled"]))
                self.panel.refresh(rows, False, False, "LIMIT_ACTIVE", None)
                self.assertIn("Hardware limit", self.panel.hint["text"])
                usb["axes"] = self.rows
                app.tick()
                self.assertFalse(app.ld_btn.instate(["disabled"]))
        self.submit.assert_not_called()

    def test_scan_lockout_on_controller_software_limit_or_stale_feedback(self):
        app = self.app
        rows = {a: dict(row, homed=True, status_bits=0x90300504,
                        controller_configuration=dict(CONFIG, soft_mode=2)) for a,row in self.rows.items()}
        with patch.object(self.ctl, "usb", dict(usb_ok=True, axes=rows)) as usb, \
                patch.object(app, "last_usb", usb), patch.object(app.root, "after"):
            app.tick()
            self.assertTrue(all(self.panel.positions[a][0]["text"] == "Check limits" for a in "XYZ"))
            for button in (app.scan_btn, app.line_btn, app.ld_btn, app.monitor_btn,
                           self.panel.all_home, self.panel.buttons["Z","move"]):
                self.assertTrue(button.instate(["disabled"]))
            usb["axes"] = self.rows
            with patch.object(self.ctl, "last_probe", 0):
                app.tick()
                for button in (app.scan_btn, app.line_btn, app.ld_btn, app.monitor_btn,
                               self.panel.all_home):
                    self.assertTrue(button.instate(["disabled"]))
            app.tick()
            self.assertFalse(app.scan_btn.instate(["disabled"]))

    def test_only_advisory_flags_do_not_hide_a_real_hardware_stop(self):
        rows = {a: dict(row, homed=True, status_bits=0x90300504) for a, row in self.rows.items()}
        self.panel.refresh(rows, True, False, "IDLE", None)
        self.assertTrue(all(self.panel.positions[a][0]["text"] == "Homed" for a in "XYZ"))
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.panel.buttons.values()))
        self.assertTrue(self.panel.all_home.instate(["!disabled"]))
        rows = dict(rows, X=dict(rows["X"], status_bits=0x90300505))
        self.panel.refresh(rows, True, False, "LIMIT_ACTIVE", None)
        self.assertEqual(self.panel.positions["X"][0]["text"], "Limit active")
        self.assertEqual(self.panel.positions["Y"][0]["text"], "Homed")
        self.assertTrue(all(b.instate(["disabled"]) for b in self.panel.buttons.values()))
        self.assertTrue(self.panel.all_home.instate(["disabled"]))
        self.submit.assert_not_called()

    def test_home_xyz_needs_one_confirmation_and_only_submits_the_group(self):
        self.popup.return_value = False
        self.panel.all_home.invoke()
        self.assertEqual(self.popup.call_args.kwargs["default"], "cancel")
        self.assertIn("X → Y → Z", self.popup.call_args.args[1])
        self.submit.assert_not_called()
        self.popup.return_value = True
        self.panel.all_home.invoke()
        self.assertEqual(self.popup.call_count, 2)
        self.submit.assert_called_once()
        command = self.submit.call_args.args[0]
        self.assertEqual((command.axis, command.action), ("XYZ", "home"))
        command.validate(self.rows)
        self.error.assert_not_called()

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

    def test_zero_search_review_and_cancel_never_start_a_run(self):
        from tkinter import ttk
        def children(w):
            for child in w.winfo_children():
                yield child
                yield from children(child)
        for row in self.rows.values():
            row.update(homed=True, status_bits=0x90300504)
        manual = self.app.power.get(), self.app.integration.get()
        with patch.object(self.app,"show") as show, patch.object(self.ctl,"approve") as approve, \
             patch.object(self.app,"footer_action") as footer:
            self.app.zero_dialog()
            win=show.call_args.args[0]
            self.addCleanup(win.destroy)
            self.assertEqual(self.app.zero_btn["text"],"Auto Focus")
            self.assertEqual(win.title(),"Auto Focus")
            fields=[c for c in children(win) if type(c) is ttk.Entry]
            power, = [c for c in children(win) if isinstance(c,ttk.Combobox)]
            ms, = [c for c in children(win) if isinstance(c,ttk.Spinbox)]
            self.assertEqual(tuple(power["values"]),("Low","Medium","High"))
            self.assertEqual((power.get(),ms.get()),("Low","100"))
            buttons={c["text"]:c for c in children(win) if isinstance(c,ttk.Button)}
            self.assertEqual([w.get() for w in fields],["0.1","","0.04"])
            live=buttons["Review live search..."]
            self.assertTrue(live.instate(["disabled"]))
            fields[1].insert(0,"10")
            self.assertTrue(live.instate(["!disabled"]))
            ms.set("99")
            self.assertTrue(live.instate(["disabled"]))
            ms.set("300")
            power.current(2)
            self.assertEqual((self.app.power.get(),self.app.integration.get()), manual)
            self.rows["X"]["status_bits"]|=1
            live.invoke()
            self.error.assert_not_called()
            self.assertTrue(any("limit" in str(c["text"]).lower() for c in children(win)
                                if isinstance(c,ttk.Label)))
            footer.assert_not_called()
            self.rows["X"]["status_bits"]&=~1
            power.current(1)
            live.invoke()
            caption, detail, _ = footer.call_args.args
            self.assertIn("Medium",caption)
            self.assertIn("300 ms",caption)
            self.assertIn("0.1–10 mm",detail)
            self.assertIn("261 frames",detail)
            approve.assert_not_called()

    def test_step_and_absolute_use_shared_scan_settings(self):
        start = 34555 / COUNTS_PER_MM
        for axis in "XYZ":
            self.rows[axis] = dict(self.rows[axis], homed=True, counts=34555, mm=start)
        self.panel.refresh(dict(self.rows), True, False, "IDLE", None)
        for a in "XYZ":
            self.panel.fields[a, "lo"][0].set("0.5")
            self.assertEqual(self.app.values[a+"lo"], "0.5")
            self.app.values[a+"hi"] = "2"
            self.panel.sync_limits()
            self.panel.fields[a, "target"][0].set("1.25")
            for key, target in (("-", start - .01), ("+", start + .01), ("move", 1.25)):
                self.panel.buttons[a, key].invoke()
                cmd = self.submit.call_args.args[0]
                self.assertEqual((cmd.axis, cmd.target_mm, cmd.limits), (a, target, (.5, 2)))
                self.assertEqual(cmd.expected_counts, 34555)
        self.assertEqual(self.submit.call_count, 9)
        self.error.assert_not_called()

    def test_stale_readings_and_busy_lock_out_buttons(self):
        for fresh, busy, state, axis in [(False, False, "IDLE", None), (True, True, "ARMED", None),
                                         (False, True, "HOMING", "Z"), (True, True, "SCANNING", None)]:
            self.panel.refresh(self.rows, fresh, busy, state, axis)
            self.assertTrue(all(b.instate(["disabled"]) for b in self.panel.buttons.values()))
            self.assertTrue(self.panel.all_home.instate(["disabled"]))
            self.assertFalse(self.app.stop_btn.instate(["disabled"]))
        self.submit.assert_not_called()

    def test_chart_labels_existing_and_exported_simulation(self):
        plot = self.app.plot
        self.enterContext(patch.object(plot, "winfo_width", return_value=820))
        self.enterContext(patch.object(plot, "winfo_height", return_value=340))
        for kind, simulated in (("Simulation", False), ("Saved frame", True), ("Acquisition", False)):
            plot.update_frame(dict(phase="point", counts=[3800]*2048, simulated=simulated), kind, [])
            texts = [plot.itemcget(i, "text") for i in plot.find_all() if plot.type(i) == "text"]
            self.assertEqual(any("No sample measured" in s for s in texts), kind != "Acquisition")
