"""Run Tk with no device connection. All commands go to a mock."""
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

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
        self.popup = self.enterContext(patch("station.messagebox.askokcancel", return_value=False))
        self.error = self.enterContext(patch("station.messagebox.showwarning"))
        self.addCleanup(self.popup.assert_not_called)
        self.addCleanup(self.app.clear_review)
        self.enterContext(patch.object(self.root, "state", return_value="normal"))
        self.enterContext(patch.object(self.root, "focus_displayof", return_value=self.root))
        self.enterContext(patch.object(self.ctl, "thread", None, create=True))
        self.ctl.report(state="IDLE")
        self.rows = feedback()
        for row in self.rows.values():
            row.update(age_ms=10, status_bits=0x90300100, travel_mode=1, issues=[],
                       controller_configuration=CONFIG.copy(), controller_limits_set=False,
                       stage_min_counts=UNSET_STAGE_LIMITS[0], stage_max_counts=UNSET_STAGE_LIMITS[1])
        self.ctl.usb = dict(usb_ok=True, axes=self.rows)
        self.ctl.last_probe = time.monotonic()
        self.panel.refresh(self.rows, True, False, "IDLE", None)

    def preflight(self, button, *, rows=None, laser_enabled=False, usb_ok=True):
        """Poll one offline USB check. Only the real check callback gets to run."""
        count = self.submit.call_count
        self.assertIsNone(self.app.review_panel)
        self.root.after.reset_mock()
        worker = self.ctl.thread = Mock()
        worker.is_alive.return_value = True
        info = dict(axes=self.rows if rows is None else rows, usb_ok=usb_ok, errors=[],
                    sensor=dict(laser_enabled=laser_enabled))
        with patch.object(self.ctl, "check", wraps=self.ctl.check) as check, \
                patch.object(self.ctl, "_queue") as queue:
            button.invoke()
            check.assert_called_once_with(automatic=True)
            queue.assert_called_once()
            state, _, inspect_usb = queue.call_args.args
            self.assertEqual(state, "CHECKING")
        self.assertIs(self.app.pending_review, worker)
        delay, poll = self.root.after.call_args.args
        self.assertEqual(delay, 100)
        poll()
        self.assertIsNone(self.app.review_panel)
        self.assertEqual(self.submit.call_count, count)
        with patch("raman.controller.inspect", return_value=info) as inspect:
            inspect_usb()
            inspect.assert_called_once_with()
        worker.is_alive.return_value = False
        self.root.after.call_args.args[1]()
        self.assertIsNone(self.app.pending_review)
        self.assertEqual(self.submit.call_count, count)

    def review(self, button):
        with patch.object(ttk.Button, "focus_set", autospec=True) as focus:
            self.preflight(button)
        panel = self.app.review_panel
        self.assertIsNotNone(panel)
        cancel, = [w for w in panel.winfo_children() if w["text"] == "Cancel"]
        confirm, = [w for w in panel.winfo_children() if isinstance(w, ttk.Button) and w != cancel]
        focus.assert_called_once_with(cancel)
        return confirm, cancel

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
        self.assertEqual(self.panel.positions["Z"][0]["text"], "Awaiting check")
        self.assertEqual(self.panel.positions["Z"][2]["text"], "—")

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
                for button in (app.scan_btn, app.line_btn, app.arm_laser_btn, app.ld_btn, app.monitor_btn,
                               self.panel.all_home):
                    self.assertTrue(button.instate(["disabled"]))
                self.assertFalse(app.stop_btn.instate(["disabled"]))
                self.panel.refresh(rows, False, False, "LIMIT_ACTIVE", None)
                self.assertIn("Hardware limit", self.panel.hint["text"])
                usb["axes"] = self.rows
                app.tick()
                self.assertFalse(app.arm_laser_btn.instate(["disabled"]))
                self.assertTrue(app.ld_btn.instate(["disabled"]))
        self.submit.assert_not_called()

    def test_scan_lockout_on_controller_software_limit(self):
        app = self.app
        rows = {a: dict(row, homed=True, status_bits=0x90300504,
                        controller_configuration=dict(CONFIG, soft_mode=2)) for a,row in self.rows.items()}
        with patch.object(self.ctl, "usb", dict(usb_ok=True, axes=rows)) as usb, \
                patch.object(app, "last_usb", usb), patch.object(app.root, "after"):
            app.tick()
            self.assertTrue(all(self.panel.positions[a][0]["text"] == "Check limits" for a in "XYZ"))
            for button in (app.scan_btn, app.line_btn, app.arm_laser_btn, app.ld_btn, app.monitor_btn,
                           self.panel.all_home, self.panel.buttons["Z","move"]):
                self.assertTrue(button.instate(["disabled"]))
            usb["axes"] = self.rows
            app.tick()
            self.assertFalse(app.scan_btn.instate(["disabled"]))

    def test_stale_feedback_can_request_a_check_but_cannot_start_a_scan_or_home(self):
        self.ctl.last_probe = 0
        self.app.tick()
        for button in (self.app.arm_laser_btn, self.app.ld_btn, self.app.monitor_btn):
            self.assertTrue(button.instate(["disabled"]))
        with patch("station.linked_dialog") as dialog, patch.object(self.ctl, "approve") as approve:
            for button in (self.app.scan_btn, self.app.line_btn, self.panel.all_home):
                with self.subTest(action=button["text"]):
                    self.ctl.last_probe = 0
                    self.assertFalse(button.instate(["disabled"]))
                    self.preflight(button, usb_ok=False)
                    self.assertEqual(self.ctl.snapshot()["state"], "USB_ERROR")
                    self.assertIsNone(self.app.review_panel)
                    dialog.assert_not_called()
                    approve.assert_not_called()
        self.submit.assert_not_called()

    def test_unsafe_fresh_check_blocks_review_even_after_good_cached_readings(self):
        for reason, changes in (("switch", dict(status_bits=0x90300505)),
                                ("software", dict(status_bits=0x90300504,
                                                  controller_configuration=dict(CONFIG, soft_mode=2))),
                                ("moving", dict(moving=True)), ("laser", {})):
            with self.subTest(reason=reason):
                self.ctl.usb = dict(usb_ok=True, axes=self.rows)
                rows = dict(self.rows, X=dict(self.rows["X"], **changes))
                self.preflight(self.panel.all_home, rows=rows, laser_enabled=reason == "laser")
                if reason in ("switch", "software"):
                    self.assertEqual(self.ctl.snapshot()["state"], "LIMIT_ACTIVE")
                self.assertIsNone(self.app.review_panel)
        self.submit.assert_not_called()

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
        confirm, cancel = self.review(self.panel.all_home)
        self.assertIn("Home XYZ", confirm["text"])
        detail, = [w["text"] for w in self.app.review_panel.winfo_children()
                   if isinstance(w, ttk.Label)]
        self.assertIn("X → Y → Z", detail)
        cancel.invoke()
        self.assertIsNone(self.app.review_panel)
        self.submit.assert_not_called()
        confirm, _ = self.review(self.panel.all_home)
        confirm.invoke()
        self.assertIsNone(self.app.review_panel)
        self.submit.assert_called_once()
        command = self.submit.call_args.args[0]
        self.assertEqual((command.axis, command.action), ("XYZ", "home"))
        command.validate(self.rows)
        self.error.assert_not_called()

    def test_expired_or_changed_review_never_moves(self):
        self.review(self.panel.all_home)
        delay, expire = self.root.after.call_args.args
        self.assertEqual(delay, 60000)
        expire()
        self.assertIsNone(self.app.review_panel)
        confirm, _ = self.review(self.panel.all_home)
        self.ctl.usb = self.ctl.usb.copy()
        confirm.invoke()
        self.assertIsNone(self.app.review_panel)
        self.submit.assert_not_called()

    def test_separate_home_actions_and_default_cancel(self):
        for count, axis in enumerate("XYZ", 1):
            b = self.panel.buttons[axis, "home"]
            self.assertEqual(b["text"], "Home " + axis)
            confirm, _ = self.review(b)
            self.assertIn("Home " + axis, confirm["text"])
            confirm.invoke()
            self.assertEqual(self.submit.call_count, count)
            self.assertEqual(self.submit.call_args.args[0].axis, axis)
            self.assertEqual(self.submit.call_args.args[0].action, "home")
            for action in ("+", "-", "move"):
                self.assertTrue(self.panel.buttons[axis, action].instate(["disabled"]))
        _, cancel = self.review(self.panel.buttons["Z", "home"])
        cancel.invoke()
        self.assertEqual(self.submit.call_count, 3)
        self.error.assert_not_called()

    def test_zero_search_review_and_cancel_never_start_a_run(self):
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
                confirm, _ = self.review(self.panel.buttons[a, key])
                self.assertIn(f"Move {a} to {target:.5f} mm", confirm["text"])
                confirm.invoke()
                cmd = self.submit.call_args.args[0]
                self.assertEqual((cmd.axis, cmd.target_mm, cmd.limits), (a, target, (.5, 2)))
                self.assertEqual(cmd.expected_counts, 34555)
        self.assertEqual(self.submit.call_count, 9)
        self.error.assert_not_called()

    def test_busy_locks_out_commands_even_when_feedback_is_stale(self):
        for fresh, state, axis in [(True, "ARMED", None), (False, "HOMING", "Z"),
                                   (True, "SCANNING", None)]:
            with self.subTest(state=state):
                self.panel.refresh(self.rows, fresh, True, state, axis)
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
