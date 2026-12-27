"""Campaign dialogs under withdrawn Tk windows. No driver, broker or transfer."""
from concurrent.futures import Future
import gc
import json
import time
import tkinter as tk
from unittest.mock import Mock, patch

from raman import ihub, spectrum_ui, workflow
from raman.focus_light import FocusLight
from raman.linked_scan import FocusPlane, build_manual_scan, build_scan
from raman.spectrometer import Power
from raman.zero_focus import ZeroPlan
from station import Station
from tests.test_workflow import WorkflowFixture


class DesktopCampaignTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        app = self.app = Station.__new__(Station)
        app.ctl = self.ctl
        app.root = tk.Tk()
        app.root.withdraw()
        self.addCleanup(gc.collect)
        self.addCleanup(app.root.destroy)
        app.require_desktop_idle = Mock()
        app.show = Mock()
        app.raman = Mock()
        app.cal_fit = True
        app.plot = Mock(frame=None)
        app.values = dict(Xlo="0", Xhi="12", Ylo="0", Yhi="12", dx=".12", dy=".07")
        app.pending_review = None
        app.before_operation = Mock(side_effect=lambda ready, owner: ready())
        app.review_plan = Mock()
        app.safe = lambda callback: callback()
        self.id = workflow.session_id()

    def active_window(self):
        # Model the visible window only. No worker or instrument is started.
        app, ctl = self.app, self.ctl
        app.next_refresh = 0.
        app.tick = Mock()
        app.foreground = Mock(return_value=False)
        app.laser_deadline = None
        self.enterContext(patch.object(app.root, "state", return_value="normal"))
        self.enterContext(patch.object(app.root, "after"))
        plan = build_manual_scan("grid_scan", self.stage.check_ready(),
                                 dict(dx=".05", dy=".05", nx=20, ny=20))
        ctl.last_ui_tick = 100.
        ctl.active = True
        ctl.state["state"] = "SCANNING"
        ctl.linked_scan = plan
        ctl.focus_light = FocusLight(self.folder, plan, self.cancel, lambda: True, ctl.report)
        return app, ctl

    def test_visible_scan_keeps_responding_when_other_window_has_focus(self):
        app, ctl = self.active_window()
        with patch("station.time.monotonic", return_value=100.) as clock:
            app.poll_window()
            app.laser_focus_out(None)
            clock.return_value = 100.04
            app.poll_window()
            self.assertEqual(ctl.last_ui_tick, 100.04)
            app.tick.assert_called_once()
            app.root.after.assert_called_with(40, app.poll_window)
            # A 690 ms redraw starting 120 ms after the last redraw would
            # have tripped the former redraw-only 800 ms check.
            clock.return_value = 100.12
            app.tick.side_effect = lambda: setattr(clock, "return_value", 100.81)
            app.poll_window()
            self.assertEqual(ctl.last_ui_tick, 100.81)
            self.assertFalse(ctl.cancel.is_set())

    def test_expired_callback_cannot_renew_scan_or_erase_first_stop(self):
        app, ctl = self.active_window()
        with patch("station.time.monotonic", return_value=100.91):
            app.poll_window()
        self.assertTrue(ctl.cancel.is_set())
        self.assertEqual(ctl.state["state"], "STOPPING")
        trigger = ctl.focus_light.record["stop_trigger"]
        self.assertIn("910 ms", trigger)
        self.assertIn("800 ms", trigger)
        ctl.focus_light.note_stop("supervision", "SDK ended")
        ctl.laser_off("Escape key")
        self.assertEqual(ctl.focus_light.record["stop_trigger"], trigger)
        self.assertEqual(sum(s == "STOPPING" for _, s, _ in ctl.events), 1)

    def test_hidden_window_stops_and_does_not_refresh_heartbeat(self):
        app, ctl = self.active_window()
        app.root.state.return_value = "iconic"
        app.poll_window()
        self.assertTrue(ctl.cancel.is_set())
        self.assertEqual(ctl.last_ui_tick, 0.)
        self.assertIn("hidden", ctl.focus_light.record["stop_trigger"])

    def test_unresponsive_redraw_stops_before_next_refresh(self):
        app, ctl = self.active_window()
        with patch("station.time.monotonic", return_value=100.) as clock:
            app.tick.side_effect = lambda: setattr(clock, "return_value", 100.83)
            app.poll_window()
        self.assertTrue(ctl.cancel.is_set())
        self.assertIn("830 ms while refreshing", ctl.focus_light.record["stop_trigger"])

    def widgets(self, root=None):
        if root is None:
            root = self.app.show.call_args.args[0]
        for child in root.winfo_children():
            yield child
            yield from self.widgets(child)

    def button(self, name):
        return next(w for w in self.widgets() if w.winfo_class()=="TButton" and w["text"]==name)

    def field(self, name):
        return next(w for w in self.widgets() if w.winfo_name()==name)

    def assert_compact_scan(self):
        labels = "\n".join(str(w["text"]) for w in self.widgets()
                           if w.winfo_class() in ("TLabel", "TLabelframe"))
        self.assertIn("Samples (mm)", labels)
        self.assertNotIn("Allowed travel", labels)
        self.assertIn("Continuous during XY moves", labels)
        self.assertIn("points × 1 frame", labels)
        self.assertNotIn("Laser ON while", labels)
        names = {w.winfo_name() for w in self.widgets()}
        self.assertFalse({"xlo", "xhi", "ylo", "yhi", "sample_z", "clearance", "zhi"} & names)
        self.assertTrue({"start_x", "start_y", "dx", "dy"} <= names)

    def test_verify_off_waits_for_sdk_release_and_still_requires_local_clearance(self):
        self.ctl.laser_fault = True
        self.ctl.report(state="LASER_FAULT")
        self.app.reset_power = Mock()
        with patch("station.running", side_effect=[True, False, False]), \
                patch("station.messagebox.askokcancel", side_effect=[False, True]) as confirm, \
                patch.object(self.ctl, "check") as check:
            self.app.check_usb()
            confirm.assert_not_called()
            check.assert_not_called()
            status = self.ctl.snapshot()
            self.assertEqual(status["state"], "LASER_FAULT")
            self.assertIn("No new laser reading", status["message"])
            self.assertTrue(self.ctl.laser_fault)
            self.app.check_usb()
            check.assert_not_called()
            self.app.check_usb()
            check.assert_called_once_with(cleared=True)
            self.assertTrue(self.ctl.laser_fault)

    def test_cancel_calibration_and_stale_profile(self):
        self.assertEqual(ihub.CalibrationRequest.model_validate(None).session_id, "")
        with self.assertRaises(ValueError):
            ihub.CalibrationRequest.model_validate({"session_id":"old"})
        done = self.app.show_acquisition("calibration", "", "", "")
        self.assertFalse(done.done())
        self.assertTrue(self.button("Apply...").instate(["disabled"]))
        self.button("Close").invoke()
        self.assertTrue(done.cancelled())
        with self.assertRaisesRegex(RuntimeError, "no longer active"):
            self.app.show_acquisition("auto_focus", "", "", "c"*32)

    def test_weak_stationary_reference_reports_cause_to_ihub(self):
        self.ctl.frame = self.ctl.reference_frame = self.app.plot.frame = dict(
            session_id=self.id, phase="reference", utc=workflow.timestamp(), reviewed_counts={"Z":0},
            instrument={"serial":workflow.ID[1]}, shift_cm_1=workflow.AXIS, counts=[0]*2048,
            dark_counts=[0]*2048)
        done = Future()
        spectrum_ui.calibration_dialog(self.app, completion=done, reference_id=self.id)
        self.assertTrue(self.button("Apply...").instate(["disabled"]))
        self.button("Close").invoke()
        with self.assertRaisesRegex(ihub.IntersectCapabilityError, "Z 0.00000 mm.*too weak.*SNR.*minimum 12"):
            ihub.Raman(self.ctl, Mock(return_value=done)).calibration(ihub.CalibrationRequest())
        self.assertIsNone(self.ctl.profile)

    def test_focus_repeat_apply_then_y_scan_without_a_second_search(self):
        self.stage.pos["Z"] = 0.
        self.ctl.usb["axes"] = self.stage.check_ready()
        plan = ZeroPlan(dict(X=6., Y=8., Z=0.), maximum=5.)
        self.ctl.last_ui_tick = time.monotonic()
        self.ctl.profile_path = self.base/"test-profile.json"
        self.app.cal_fit = False
        done = Future()
        def completed(folder, plan, simulated, cancel, report, **kwargs):
            raw = [1000 + round(2000/(1+((v-514.4)/5)**2)) for v in workflow.AXIS]
            report(frame=dict(session_id=folder.name, phase="point", position_mm={"Z":2.1},
                              simulated=False, confirmation={"confirmed":True}, utc=workflow.timestamp(),
                              shift_cm_1=workflow.AXIS, counts=raw, dark_counts=[1000]*2048))
            self.stage.pos["Z"] = 2.1
            return dict(illumination=dict(session_id=folder.name,off_verified=True), dark_sha256="e"*64,
                        confirmed_z_mm=2.1,final_z_mm=2.1)
        code=self.ctl.approve(plan,self.ctl.review_home(plan),focus_settings=(plan.preset,plan.integration_ms))
        with patch("raman.controller.acquire", side_effect=completed) as acquire:
            self.ctl.start(code,completion=done)
            self.ctl.thread.join(4)
            row=done.result(1)
            self.assertEqual(row["state"], "SAVED_LOCAL")
            sid=row["session_id"]
            with self.assertRaisesRegex(RuntimeError,"completed Auto Focus"):
                self.app.show_acquisition("calibration",workflow.session_id(),"","")
            previous=self.ctl.frame
            parent=self.app.show_acquisition("calibration",sid,"","")
            self.assertFalse(parent.done())
            self.assertIsNone(self.ctl.focus_plane)
            self.assertIs(self.ctl.reference_frame["counts"],previous["counts"])
            self.assertIs(self.ctl.reference_frame["dark_counts"],previous["dark_counts"])
            self.assertEqual(previous["phase"],"point")
            buttons={w["text"] for w in self.widgets() if w.winfo_class()=="TButton"}
            self.assertEqual(buttons,{"Apply...","Close"})
            self.assertTrue(self.button("Apply...").instate(["!disabled"]))
            with patch.object(spectrum_ui.messagebox, "askokcancel", return_value=True):
                self.button("Apply...").invoke()
            self.assertEqual(self.ctl.profile["source"]["session_id"],sid)
            self.assertEqual(self.ctl.profile["source"]["z_mm"],2.1)
            show=Mock(return_value=parent)
            client=ihub.Raman(self.ctl,show)
            cal=client.calibration(ihub.CalibrationRequest(session_id=sid))
            self.assertEqual(cal.session_id,sid)
            with self.assertRaises(ihub.IntersectCapabilityError):
                client.calibration(ihub.CalibrationRequest(session_id=workflow.session_id()))
            self.assertIsNotNone(self.ctl.focus_plane)
            for bad in ("","f"*32):
                with self.assertRaisesRegex(RuntimeError,"calibration does not match"):
                    self.app.show_acquisition("line_scan",sid,"",bad)
            self.app.before_operation.assert_not_called()
            self.ctl.usb["axes"]=self.stage.check_ready()
            self.ctl.last_probe=time.monotonic()
            scan=self.app.show_acquisition("line_scan",sid,"a"*32,cal.calibration_id)
            def label_has(phrase):
                return any(phrase in w["text"] for w in self.widgets() if w.winfo_class()=="TLabel")
            self.assertTrue(label_has("Reuse Auto Focus dark"))
            self.assertTrue(label_has("10 points × 1 frame"))
            self.field("integration_ms").set("200")
            self.assertTrue(label_has("Capture one new dark"))
            self.field("integration_ms").set("100")
            self.button("Check USB").invoke()
            self.button("Review scan...").invoke()
            scan_plan=self.app.review_plan.call_args.args[0]
            self.assertEqual((scan_plan.axis, scan_plan.ny),("Y",10))
            self.assertEqual(scan_plan.reference.confirmed_z_mm,2.1)
            self.assertEqual(scan_plan.reference.calibration_id,cal.calibration_id)
            self.assertTrue(self.app.review_plan.call_args.kwargs["linked"])
            self.assertFalse(scan.done())
            acquire.assert_called_once()
            self.ctl.calibration_id=""
            with self.assertRaisesRegex(RuntimeError,"calibration is no longer current"):
                self.ctl.review_home(scan_plan)

    def test_cancel_focus_calibration_does_not_publish_scan_plane(self):
        self.prepare_scan()
        self.ctl.state.update(state="SAVED_LOCAL",session_id=self.id)
        self.ctl.frame=dict(session_id=self.id,phase="point",position_mm={"Z":2.1},
                            simulated=False,confirmation={"confirmed":True},utc=workflow.timestamp(),
                            shift_cm_1=workflow.AXIS,counts=[0]*2048,dark_counts=[0]*2048)
        done=self.app.show_acquisition("calibration",self.id,"","")
        self.assertTrue(self.button("Apply...").instate(["disabled"]))
        self.button("Close").invoke()
        with self.assertRaisesRegex(RuntimeError,"too weak.*Scan and upload"):
            done.result(1)
        self.assertIsNone(self.ctl.focus_plane)
        self.assertIsNone(self.ctl.profile)

    def test_no_silicon_reference_on_missing_off_or_stale_point(self):
        plane=FocusPlane(self.id,6,8,2.1,3.)
        self.ctl.frame=dict(session_id=self.id,phase="point",position_mm={"Z":2.1},
                            simulated=False,confirmation={"confirmed":True},utc=workflow.timestamp(),
                            dark_counts=[1000]*2048)
        for changed in (dict(session_id="old"),dict(confirmation={"confirmed":False}),
                        dict(dark_counts=None),dict(utc="2000-12-01"),dict(position_mm={"Z":2.2})):
            with patch.dict(self.ctl.frame, changed), self.assertRaises(RuntimeError):
                self.ctl._save_silicon_repeat(plane)
        self.ctl.laser_fault=True
        with self.assertRaises(RuntimeError):
            self.ctl._save_silicon_repeat(plane)
        self.assertIsNone(self.ctl.reference_frame)

    def test_only_apply_completes_calibration(self):
        frame = self.ctl.frame = self.ctl.reference_frame = self.app.plot.frame = dict(
            session_id=self.id, utc="2026-01-01")
        profile = dict(offset_cm_1=1., excitation_nm=785., peak_cm_1=519.6,
                       method="Maximum", utc=frame["utc"])
        def apply(p, source, selected):
            self.assertIs(selected, frame)
            self.ctl.profile = p
            self.ctl.calibration_id = "d"*32
        done = Future()
        with patch.object(spectrum_ui, "reference_proposal", return_value=profile), \
                patch.object(spectrum_ui, "current_reference", return_value=True), \
                patch.object(self.ctl, "set_calibration", side_effect=apply), \
                patch.object(spectrum_ui.messagebox, "askokcancel", side_effect=[False, True]):
            spectrum_ui.calibration_dialog(self.app, completion=done, reference_id=self.id)
            self.button("Apply...").invoke()
            self.assertFalse(done.done())
            self.button("Apply...").invoke()
        self.assertEqual(done.result(1), dict(state="APPLIED", calibration_id="d"*32, offset_cm_1=1.))

    def prepare_scan(self):
        self.stage.pos["Z"] = 2.1
        self.ctl.usb["axes"] = self.stage.check_ready()
        self.ctl.focus_plane = FocusPlane(self.id, 6, 8, 2.1, 3.)

    def test_scan_needs_matching_session_and_local_review(self):
        self.prepare_scan()
        with self.assertRaisesRegex(RuntimeError, "current successful"):
            self.app.show_acquisition("grid_scan", workflow.session_id(), "", "")
        for op in ("line_scan","grid_scan"):
            done = self.app.show_acquisition(op, self.id, "a"*32, "")
            self.assert_compact_scan()
            self.assertTrue(self.button("Review scan...").instate(["disabled"]))
            self.button("Check USB").invoke()
            self.button("Review scan...").invoke()
            self.assertFalse(done.done())
            args, kwargs = self.app.review_plan.call_args
            self.assertIs(kwargs["completion"], done)
            self.assertTrue(kwargs["linked"])
            self.assertEqual(args[0].operation, op)
            for axis in "XY":
                self.assertEqual(args[0].limits[axis], (0., 12.))
            self.assertEqual(args[0].dy, .07)
            self.assertEqual(args[0].dx, .12 if op=="grid_scan" else 0.)
            self.assertEqual(args[0].axis, "XY" if op=="grid_scan" else "Y")
            self.assertIs(args[0].preset, Power.LOW)
            self.assertEqual(args[0].integration_ms, 100)
            self.assertEqual(args[0].scan_name, "")
            done.cancel()

    def test_named_line_and_grid_reject_duplicate_before_review(self):
        self.prepare_scan()
        (self.base / "DI Water_01").mkdir()
        for op in ("line_scan", "grid_scan"):
            done = self.app.show_acquisition(op, self.id, "a"*32, "")
            field = self.field("scan_name")
            self.assertEqual(field.get(), "")
            field.insert(0, "DI Water_01")
            self.button("Check USB").invoke()
            review = self.button("Review scan...")
            self.assertTrue(review.instate(["disabled"]))
            field.delete(0, "end")
            field.insert(0, "纯水 02")
            self.assertTrue(review.instate(["!disabled"]))
            review.invoke()
            self.assertEqual(self.app.review_plan.call_args.args[0].scan_name, "纯水 02")
            done.cancel()

    def test_desktop_1d_from_restart_uses_manual_line_without_legacy_setup(self):
        self.stage.pos.update(X=0., Y=2., Z=2.00003)
        self.ctl.usb["axes"] = self.stage.check_ready()
        self.ctl.focus_plane = None
        self.app.values = dict(dx=".05", dy=".05", nx="1", ny="1", radius="", clearance="")
        self.app.before_operation = Mock(side_effect=lambda ready: ready())
        self.app.launch("Y")
        self.app.before_operation.assert_called_once()
        self.assertEqual(self.field("axis").get(), "Y")
        review = self.button("Review scan...")
        self.assert_compact_scan()
        self.assertTrue(review.instate(["!disabled"]))
        self.assertEqual(self.field("power").get(), "Low")
        self.assertEqual(self.field("integration_ms").get(), "100")
        review.invoke()
        plan = self.app.review_plan.call_args.args[0]
        self.assertTrue(plan.manual)
        self.assertEqual(plan.sample_z, 2.00003)
        for axis in "XY":
            self.assertEqual(plan.limits[axis], (0., 24.))
        self.assertEqual(list(plan.grid()), [(0., 2.+i*.05) for i in range(10)])
        self.assertFalse(self.app.review_plan.call_args.kwargs["linked"])
        self.app.review_plan.call_args.kwargs["completion"].cancel()

    def xy_review(self, axis, linked=False):
        app = self.app
        app.footer = tk.Frame(app.root)
        app.review_panel = app.laser_deadline = None
        app.ld_btn = Mock()
        self.ctl.thread = None
        self.ctl.report(state="IDLE")
        self.prepare_scan()
        op = "grid_scan" if axis == "XY" else "line_scan"
        values = dict(axis=axis, dx=".05", dy=".05", power="MIDDLE", integration_ms="350")
        rows = self.ctl.usb["axes"]
        plan = (build_scan(op, self.ctl.focus_plane, rows, values) if linked
                else build_manual_scan(op, rows, values))
        reviewed = self.ctl.review_home(plan)
        done = Future()
        Station.review_plan(app, plan, reviewed, linked=linked, completion=done)
        controls = list(self.widgets(app.review_panel))
        self.assertFalse(any(w.winfo_class() == "TCheckbutton" for w in controls))
        buttons = {w["text"]: w for w in controls if w.winfo_class() == "TButton"}
        scan = "Grid Scan" if axis == "XY" else f"{axis} Scan"
        caption = f"Confirm SOP, path & dose · Start {scan} · Medium · 350 ms"
        self.assertEqual(set(buttons), {"Cancel", caption})
        self.assertTrue(buttons[caption].instate(["!disabled"]))
        self.assertFalse(done.done() or done.running())
        return plan, reviewed, done, buttons[caption], buttons["Cancel"]

    def test_continuous_xy_requires_fresh_local_path_and_dose_approval(self):
        with patch.object(self.app.root, "state", return_value="normal"), \
                patch.object(self.app.root, "focus_displayof", return_value=self.app.root), \
                patch.object(self.ctl, "approve", return_value="local") as approve, \
                patch.object(self.ctl, "start") as start:
            for linked in (False, True):
                for axis in ("X", "Y", "XY"):
                    with self.subTest(axis=axis, linked=linked):
                        plan, reviewed, done, button, _ = self.xy_review(axis, linked)
                        approve.assert_not_called()
                        start.assert_not_called()
                        button.invoke()
                        approve.assert_called_once_with(plan, reviewed, focus_settings=plan.continuous_settings)
                        start.assert_called_once_with("local", completion=done)
                        self.assertTrue(done.running())
                        self.assertIsNone(self.app.review_panel)
                        approve.reset_mock()
                        start.reset_mock()

    def test_xy_cancel_expiry_and_changed_usb_cannot_start(self):
        with patch.object(self.app.root, "state", return_value="normal"), \
                patch.object(self.app.root, "focus_displayof", return_value=self.app.root), \
                patch.object(self.ctl, "approve") as approve, patch.object(self.ctl, "start") as start:
            for reason in ("cancel", "expired", "usb_changed", "hidden"):
                with self.subTest(reason=reason):
                    _, _, done, button, cancel = self.xy_review("Y")
                    if reason == "cancel":
                        cancel.invoke()
                    elif reason == "expired":
                        with patch("station.time.monotonic", return_value=time.monotonic()+61):
                            button.invoke()
                    elif reason == "usb_changed":
                        self.ctl.usb = self.ctl.usb.copy()
                        button.invoke()
                    else:
                        with patch.object(self.app.root, "state", return_value="iconic"):
                            button.invoke()
                    self.assertTrue(done.cancelled())
                    self.assertIsNone(self.app.review_panel)
            approve.assert_not_called()
            start.assert_not_called()

    def test_desktop_grid_defaults_and_fixed_current_z(self):
        self.app.before_operation = Mock(side_effect=lambda ready: ready())
        self.app.values = dict(dx=".05", dy=".05", Xlo="", Xhi="", Ylo="", Yhi="")
        self.app.launch(None)
        self.assert_compact_scan()
        self.button("Review scan...").invoke()
        plan = self.app.review_plan.call_args.args[0]
        self.assertTrue(plan.manual)
        self.assertEqual((plan.nx, plan.ny), (10, 10))
        self.assertEqual(plan.sample_z, self.stage.pos["Z"])
        self.assertEqual(plan.limits["X"], (0., 24.))
        self.assertEqual(plan.limits["Y"], (0., 24.))
        self.app.review_plan.call_args.kwargs["completion"].cancel()

    def test_desktop_manual_x_holds_zero_origin_z(self):
        self.stage.pos.update(X=0., Y=0., Z=0.)
        self.ctl.usb["axes"] = self.stage.check_ready()
        self.app.before_operation = Mock(side_effect=lambda ready: ready())
        self.app.launch("X")
        self.assertEqual(self.field("axis").get(), "X")
        self.field("start_x").insert(0, "1")
        self.field("start_y").insert(0, "2")
        self.field("power").set(Power.MIDDLE.label)
        self.field("integration_ms").set("350")
        self.button("Review scan...").invoke()
        plan = self.app.review_plan.call_args.args[0]
        self.assertEqual((plan.sample_z,plan.preset,plan.integration_ms), (0., Power.MIDDLE, 350))
        self.assertEqual(list(plan.grid()), [(1.+i*.12, 2.) for i in range(10)])
        self.app.review_plan.call_args.kwargs["completion"].cancel()

    def test_scan_keeps_narrower_limits_and_rechecks_start_after_usb(self):
        self.prepare_scan()
        self.app.values.update(Xlo="5", Yhi="9")
        done = self.app.show_acquisition("line_scan", self.id, "", "")
        def labels():
            return "\n".join(w["text"] for w in self.widgets() if w.winfo_class()=="TLabel")
        self.assertIn("Focus Z 2.10000 mm", labels())
        self.assertIn("Local only", labels())
        self.button("Check USB").invoke()
        review = self.button("Review scan...")
        for axis, start in (("X", "4"), ("Y", "8.5")):
            entry = self.field("start_" + axis.lower())
            entry.insert(0, start)
            self.assertIn(f"{axis} target", labels())
            self.assertTrue(review.instate(["disabled"]))
            entry.delete(0, tk.END)
        self.assertTrue(review.instate(["!disabled"]))
        self.assertIn("Current → Start → Last sample", labels())
        self.app.before_operation.assert_called_once()
        self.app.review_plan.assert_not_called()
        self.button("Cancel").invoke()
        self.assertTrue(done.cancelled())

    def test_invalid_station_limits_still_block_scan(self):
        self.prepare_scan()
        for axis in "XY":
            with patch.dict(self.app.values, {axis+"hi": "25"}):
                done = self.app.show_acquisition("grid_scan", self.id, "", "")
                self.button("Check USB").invoke()
                self.assertTrue(self.button("Review scan...").instate(["disabled"]))
                self.assertTrue(any(f"Check {axis} travel limits" in w["text"] for w in self.widgets()
                                    if w.winfo_class()=="TLabel"))
                self.button("Cancel").invoke()
                self.assertTrue(done.cancelled())

    def test_line_axis_switch_keeps_both_starts_and_disables_only_the_fixed_step(self):
        self.prepare_scan()
        done = self.app.show_acquisition("line_scan", self.id, "", "")
        self.button("Check USB").invoke()
        axis = self.field("axis")
        self.assertEqual(axis.get(), "Y")
        self.assertTrue(self.field("start_x").instate(["!disabled"]))
        self.assertEqual(self.field("start_x").get(), "")
        self.assertTrue(self.field("dx").instate(["disabled"]))
        self.field("start_y").insert(0, "8.4")
        axis.set("X")
        self.assertTrue(self.field("start_y").instate(["!disabled"]))
        self.assertTrue(self.field("dy").instate(["disabled"]))
        self.assertEqual(self.field("start_y").get(), "8.4")
        self.assertTrue(self.field("start_x").instate(["!disabled"]))
        self.field("start_x").insert(0, "6.3")
        self.field("dx").insert(0, "-")
        axis.set("Y")
        self.assertEqual(self.field("start_y").get(), "8.4")
        axis.set("X")
        self.assertEqual(self.field("dx").get(), "-.12")
        self.assertTrue(any("6.00000 → 6.30000 → 5.22000" in w["text"] and
                            "8.00000 → 8.40000 → 8.40000" in w["text"] for w in self.widgets()
                            if w.winfo_class()=="TLabel"))
        self.field("power").set(Power.MIDDLE.label)
        self.field("integration_ms").set("350")
        self.button("Review scan...").invoke()
        plan = self.app.review_plan.call_args.args[0]
        self.assertEqual((plan.axis, plan.start_x, plan.dx), ("X", 6.3, -.12))
        self.assertEqual((plan.start_y, plan.dy), (8.4, 0.))
        self.assertEqual((plan.preset, plan.integration_ms), (Power.MIDDLE, 350))
        done.cancel()

    def test_grid_exposure_validation_and_fresh_defaults(self):
        self.prepare_scan()
        original = self.app.values.copy()
        done = self.app.show_acquisition("grid_scan", self.id, "", "")
        self.assertFalse(any(w.winfo_name()=="axis" for w in self.widgets()))
        self.button("Check USB").invoke()
        self.field("power").set(Power.HIGH.label)
        review = self.button("Review scan...")
        for invalid in ("99", "10001", "200.5", ""):
            self.field("integration_ms").set(invalid)
            self.assertTrue(review.instate(["disabled"]))
        self.field("integration_ms").set("10000")
        self.assertTrue(review.instate(["!disabled"]))
        review.invoke()
        plan = self.app.review_plan.call_args.args[0]
        self.assertEqual((plan.preset, plan.integration_ms), (Power.HIGH, 10000))
        self.assertEqual(self.app.values, original)
        done.cancel()
        fresh = self.app.show_acquisition("line_scan", self.id, "", "")
        self.assertEqual(self.field("power").get(), Power.LOW.label)
        self.assertEqual(self.field("integration_ms").get(), "100")
        self.button("Cancel").invoke()
        self.assertTrue(fresh.cancelled())

    def test_standalone_ihub_scan_needs_local_review_and_reports_manual_height(self):
        self.ctl.focus_plane = None
        for operation in ("line_scan","grid_scan"):
            done = self.app.show_acquisition(operation, "", "a"*32, "")
            self.assertTrue(self.button("Review scan...").instate(["disabled"]))
            self.button("Check USB").invoke()
            self.button("Review scan...").invoke()
            self.assertTrue(self.app.review_plan.call_args.args[0].manual)
            self.assertTrue(self.app.review_plan.call_args.kwargs["linked"])
            done.cancel()
        sid = workflow.session_id()
        show = Mock(return_value=dict(state="SAVED_LOCAL", session_id=sid, point=10, total=10, scan_type="line_scan",
                                      manual_z_mm=2., confirmed_z_mm=None))
        client = ihub.Raman(self.ctl, show)
        result = client.line_scan(ihub.ScanRequest.model_validate(None))
        self.assertEqual(result.manual_z_mm, 2.)
        self.assertIsNone(result.confirmed_z_mm)
        self.assertEqual(result.focus_session_id, "")
        with self.assertRaises(ihub.IntersectCapabilityError):
            client.line_scan(ihub.ScanRequest(session_id=self.id))

    def test_completed_scan_only_and_text(self):
        request = ihub.ScanRequest(session_id=self.id, focus_id="a"*32)
        show = Mock(return_value=dict(state="SAVED_LOCAL", session_id=self.id, point=10, total=10, scan_type="line_scan",
                                      confirmed_z_mm=2.1))
        client = ihub.Raman(self.ctl, show)
        with self.assertRaises(ihub.IntersectCapabilityError):
            client.line_scan(request)
        sid = workflow.session_id()
        show.return_value.update(session_id=sid)
        with self.assertRaises(ihub.IntersectCapabilityError):
            client.grid_scan(request)
        scan = client.line_scan(request)
        self.assertEqual(scan.focus_session_id, self.id)
        (self.base/sid).mkdir()
        (self.base/sid/"completion.json").write_text(json.dumps(dict(
            scan_type="line_scan", point_count=10, plan=dict(reference=dict(confirmed_z_mm=2.1)))))
        show.return_value = dict(state="SUCCEEDED", session_id=sid, task_id="test", destination="/test")
        result = ihub.GlobusTransfer(self.ctl, show).globus_transfer(
            ihub.TransferRequest(session_id=scan.session_id, focus_id=request.focus_id))
        self.assertIn("10 points", result.message)
        self.assertIn("2.10000 mm", result.message)
        self.assertIn("Globus SUCCEEDED", result.message)

    def test_variable_scan_result_requires_reviewed_total_and_operation(self):
        request = ihub.ScanRequest(session_id=self.id)
        show = Mock()
        client = ihub.Raman(self.ctl, show)
        for op, n in (("line_scan", 30), ("grid_scan", 250)):
            row = dict(state="SAVED_LOCAL", session_id=workflow.session_id(), scan_type=op,
                       point=n, total=n, confirmed_z_mm=2.1)
            show.return_value = row
            run = getattr(client, op)
            self.assertEqual(run(request).point_count, n)
            for change in (dict(total=None), dict(point=n-1), dict(total=n+1), dict(scan_type="other")):
                show.return_value = row | change
                with self.assertRaises(ihub.IntersectCapabilityError):
                    run(request)

    def test_manual_line_edit_length_then_change_axis(self):
        self.prepare_scan()
        self.app.before_operation = Mock(side_effect=lambda ready: ready())
        self.app.launch("Y")
        points = self.field("points")
        review = self.button("Review scan...")
        self.assertEqual(points.get(), "10")
        for invalid in ("", "0", "3.2", "101"):
            points.set(invalid)
            self.assertTrue(review.instate(["disabled"]))
        points.set("30")
        self.field("axis").set("X")
        self.assertEqual(points.get(), "30")
        self.assertTrue(review.instate(["!disabled"]))
        review.invoke()
        plan = self.app.review_plan.call_args.args[0]
        self.assertTrue(plan.manual)
        self.assertEqual((plan.nx, plan.ny, plan.exposure_count), (30, 1, 30))
        self.app.review_plan.call_args.kwargs["completion"].cancel()

    def test_linked_grid_custom_counts(self):
        self.prepare_scan()
        done = self.app.show_acquisition("grid_scan", self.id, "a"*32, "")
        self.button("Check USB").invoke()
        review = self.button("Review scan...")
        self.assertEqual((self.field("nx").get(), self.field("ny").get()), ("10","10"))
        self.field("ny").set("41")
        self.assertTrue(review.instate(["disabled"]))
        self.field("ny").set("25")
        self.assertTrue(review.instate(["!disabled"]))
        self.assertTrue(any("250 points × 1 frame" in str(w["text"]) for w in self.widgets()
                            if w.winfo_class()=="TLabel"))
        review.invoke()
        plan = self.app.review_plan.call_args.args[0]
        self.assertFalse(plan.manual)
        self.assertEqual((plan.nx, plan.ny, plan.exposure_count), (10, 25, 250))
        done.cancel()
