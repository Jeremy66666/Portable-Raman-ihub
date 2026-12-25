"""No external effects. Hardware, wall clock delays and transfer clients are replaced."""
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from raman import workflow as w
from raman.controller import Controller
from raman.ihub import GlobusTransfer, Raman, schema
from raman import motion, transfer


class FastCancel(threading.Event):
    def wait(self, timeout=None):
        return self.is_set()


class WorkflowFixture(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.folder = self.base/w.session_id()
        self.plan = replace(w.DEMO, nx=1, ny=1, limits={**w.DEMO.limits, "Z": [0., 12.]})
        self.cancel = FastCancel()
        self.ctl = Controller(self.base)
        self.ctl.cancel = self.cancel
        self.stage = w.DemoStage(self.plan)
        self.sensor = w.DemoSensor(self.stage)
        self.sensor.info.update(model=w.ID[0], serial=w.ID[1], laser_enabled=False,
                                adc_bits=16,pixels=2048)
        self.sensor.last_steps = []
        self.sensor.verify_off = Mock()
        ready = self.stage.check_ready

        def feedback():
            rows = ready()
            for row in rows.values():
                row.update(model="KDC101", homed=True, moving=False, enabled=True, travel_mode=1,
                           status_bits=0x80000400, counts=round(row["mm"] * w.COUNTS_PER_MM),
                           faults=[], age_ms=10, controller_configuration=motion.Z_HOME_PROFILE.copy(),
                           stage_min_counts=0, stage_max_counts=863874)
            return rows

        def home(reviewed, verify_off, *, diagnostics):
            verify_off()
            self.stage.pos["Z"] = 0.
            return feedback()

        self.stage.check_ready = feedback
        self.stage.home_for_focus = Mock(side_effect=home)
        self.ctl.usb = dict(usb_ok=True, axes=feedback(), sensor=self.sensor.info.copy())
        self.ctl.last_probe = time.monotonic()

    def run_mock(self):
        w.acquire(self.folder, self.plan, False, self.cancel, self.ctl.report,
                  hardware=(self.stage, self.sensor),
                  reviewed_home=motion.home_snapshot(self.stage.check_ready(), from_zero=False))

    def approve(self):
        return self.ctl.approve(self.plan, self.ctl.review_home(self.plan))


class WorkflowTests(WorkflowFixture):
    def test_default_grid_trajectory(self):
        self.assertEqual(list(w.DEMO.grid()), [(6., 8.), (6.05, 8.), (6.05, 8.05), (6., 8.05)])

    def test_retired_simulation_is_unavailable_for_acquisition_and_transfer(self):
        self.assertFalse(hasattr(self.ctl, "simulate"))
        self.folder.mkdir()
        w.save(self.folder / "completion.json", dict(status="COMPLETED", simulated=True,
                                                     session_id=self.folder.name))
        with self.assertRaisesRegex(transfer.TransferError, "Only completed instrument scans"):
            transfer._files(self.folder)

    def test_step_sequence(self):
        real_move = self.stage.move
        real_capture = self.sensor.capture
        seq = []
        def move(axis,value):
            self.assertEqual(len(list(self.folder.glob("focus_*.json")))+len(list(self.folder.glob("point_*.json"))),seq.count("shot"))
            seq.append(axis)
            return real_move(axis,value)
        def capture(*,dark):
            seq.append("dark" if dark else "shot")
            return real_capture(dark=dark)
        self.sensor.capture = capture
        self.stage.move = move
        self.run_mock()
        self.stage.home_for_focus.assert_called_once()
        self.assertEqual(seq[0],"dark")
        self.assertEqual(seq.count("shot"),11)
        self.assertEqual(self.stage.pos['Z'],self.plan.clearance)
        self.assertIn(self.folder/"point_0001.json", transfer._files(self.folder))

    def test_single_automatic_mode(self):
        self.assertEqual(self.plan.validate().focus_mode, "multi_metric")

    def test_loss_of_signal_on_repeat_is_a_failure(self):
        original = self.sensor.capture
        calls = []
        def capture(*, dark):
            calls.append(dark)
            if not dark and calls.count(False)==11:
                return [3800]*2048
            return original(dark=dark)
        self.sensor.capture=capture
        with self.assertRaises(RuntimeError):
            self.run_mock()
        self.assertEqual(calls,[True]+[False]*11)
        self.assertFalse((self.folder/"completion.json").exists())

    def test_stationary_xy_zero_stays_fixed_and_z_zero_is_rejected(self):
        limits = {a:[0.,8.] for a in "XYZ"}
        self.plan = replace(self.plan,origin=dict(X=0.,Y=0.,Z=4.),limits=limits)
        self.stage.pos = dict(self.plan.origin)
        sensor = w.DemoSensor(w.DemoStage(w.DEMO))
        def capture(*,dark):
            sensor.stage.pos["Z"]=self.stage.pos["Z"]
            return sensor.capture(dark=dark)
        self.sensor.capture=capture
        with patch.object(self.stage,"move",wraps=self.stage.move) as moves:
            self.run_mock()
            self.assertTrue(moves.call_args_list)
            self.assertTrue(all(c.args[0]=="Z" for c in moves.call_args_list))
        with self.assertRaises(ValueError):
            replace(self.plan,origin=dict(X=0.,Y=0.,Z=0.)).validate()
        with self.assertRaises(ValueError):
            replace(self.plan,nx=2).validate()

    def test_drift_during_dark_stops_before_any_light(self):
        calls=[]
        def capture(*,dark):
            calls.append(dark)
            self.stage.pos["Z"]+=.0005
            return [3800]*2048
        self.sensor.capture=capture
        with self.assertRaisesRegex(RuntimeError,"changed during capture"):
            self.run_mock()
        self.assertEqual(calls,[True])

    def test_stop_does_not_hide_unconfirmed_shutdown(self):
        def fail(*args, **kwargs):
            self.ctl.stop()
            raise RuntimeError("Laser OFF is unconfirmed")
        with patch("raman.controller.acquire",side_effect=fail):
            self.ctl.start(self.approve())
            self.ctl.thread.join(5)
        self.assertEqual(self.ctl.snapshot()["state"],"ERROR")
        self.assertIn("unconfirmed",self.ctl.snapshot()["message"])

    def test_saturated_stops(self):
        self.sensor.capture = lambda *,dark: [10 if dark else 65535]*2048
        with self.assertRaisesRegex(RuntimeError,'saturated'):
            self.run_mock()
        self.assertFalse((self.folder/"completion.json").exists())
        self.assertTrue((self.folder/"incomplete.json").exists())

    def test_signal_failure_never_moves_to_next_xy(self):
        self.plan = replace(self.plan, nx=2, ny=2)
        self.sensor.capture=lambda *,dark:[3800]*2048
        with self.assertRaises(RuntimeError):
            self.run_mock()
        self.assertTrue(list(self.folder.glob('focus_*.json')))
        self.assertEqual(self.stage.pos["X"],self.plan.origin["X"])
        self.assertEqual(self.stage.pos["Y"],self.plan.origin["Y"])
        self.assertFalse((self.folder/"completion.json").exists())

    def test_cancel_while_collecting(self):
        def report(**kwargs):
            if 'frame' in kwargs:
                self.cancel.set()
        self.ctl.report=report
        with self.assertRaises(InterruptedError):
            self.run_mock()
        self.assertEqual(len(list(self.folder.glob("focus_*.json"))),1)
        self.assertFalse((self.folder/"completion.json").exists())

    def test_invalid_plans(self):
        for kw in [dict(dx=float("nan")),dict(radius=.0001),dict(nx=0),dict(ny=101),
                   dict(focus_mode="unknown"),dict(clearance=4.001),
                   dict(nx=100,ny=100),dict(dx=25,nx=2),dict(ny=2,dy=0),
                   dict(clearance=4,ny=2),dict(clearance=14),dict(radius=float("inf")),
                   dict(limits={**self.plan.limits,'Z':[1,21]})]:
            with self.assertRaises(ValueError):
                replace(self.plan,**kw).validate()

    def test_wrong_device(self):
        self.sensor.info['serial']='other'
        with self.assertRaisesRegex(RuntimeError,'serial number'):
            self.run_mock()
        self.assertEqual(self.stage.pos,self.plan.origin)

    def test_stale_position(self):
        self.stage.pos["Z"] += .05
        with self.assertRaisesRegex(RuntimeError,'Position changed'):
            self.run_mock()

    def test_approval_not_reusable_and_recoverable_transfer(self):
        code=self.approve()
        with self.assertRaises(RuntimeError):
            self.ctl.review_home(self.plan)
        with self.assertRaises(RuntimeError):
            self.ctl.start("R-XXXXXXXXXX")
        with patch("raman.workflow.Kinesis",return_value=self.stage), \
             patch("raman.workflow.Spectrometer",return_value=self.sensor), \
             patch("raman.transfer.upload",side_effect=RuntimeError('offline')) as upload:
            result=self.ctl.start(code)
            self.ctl.thread.join(4)
            self.assertEqual(self.ctl.snapshot()['state'],"SAVED_LOCAL")
            upload.assert_not_called()
            folder=self.base/result['session_id']
            self.ctl.retry(folder)
            self.ctl.thread.join(4)
            self.assertEqual(self.ctl.snapshot()['state'],"UPLOAD_PENDING")
            upload.assert_called_once()
            self.assertTrue((folder/"completion.json").exists())
            with self.assertRaises(RuntimeError):
                self.ctl.start(code)
        with patch("raman.transfer.upload",return_value=dict(task_id="abc",status="SUCCEEDED",
                   destination=transfer.DESTINATION+folder.name+"/")):
            self.ctl.retry(folder)
            self.ctl.thread.join(4)
            self.assertEqual(self.ctl.snapshot()['state'],"SUCCEEDED")

    def test_revocation_expiry_and_homing(self):
        code=self.approve()
        self.ctl.stop()
        with self.assertRaises(RuntimeError):
            self.ctl.start(code)
        code=self.approve()
        with patch('raman.controller.time.monotonic',return_value=time.monotonic()+320):
            with self.assertRaises(RuntimeError):
                self.ctl.start(code)
        self.ctl.usb['axes']['Z']['homed']=False
        with self.assertRaises(RuntimeError):
            self.approve()

    def test_ihub_optional_link_and_session_id(self):
        doc = schema(Raman)
        endpoints = doc['capabilities']['Portable_Raman']['endpoints']
        self.assertEqual(set(endpoints), {"open_controller", "calibration", "auto_focus", "line_scan", "grid_scan"})
        self.assertNotIn("payload", endpoints["open_controller"]["subscribe"]["message"])
        expected = {"calibration": {"session_id"}, "auto_focus": {"focus_id","calibration_id"},
                    "line_scan": {"focus_id","session_id","calibration_id"},
                    "grid_scan": {"focus_id","session_id","calibration_id"}}
        for method, fields in expected.items():
            with self.subTest(method=method):
                payload = endpoints[method]["subscribe"]["message"]["payload"]
                request = doc["components"]["schemas"][payload["$ref"].split("/")[-1]]
                self.assertFalse(request["additionalProperties"])
                self.assertEqual(set(request["properties"]), fields)
                for field in request["properties"].values():
                    self.assertEqual(field["default"], "")
        doc = schema(GlobusTransfer)
        transfer = doc['capabilities']['Globus_Transfer']['endpoints']
        self.assertEqual(set(transfer), {"globus_transfer"})
        payload = transfer["globus_transfer"]["subscribe"]["message"]["payload"]
        request = doc["components"]["schemas"][payload["$ref"].split("/")[-1]]
        self.assertFalse(request["additionalProperties"])
        self.assertEqual(set(request["properties"]), {"session_id", "focus_id"})
        self.assertEqual(request["properties"]["focus_id"]["default"], "")
        self.assertEqual(request["properties"]["session_id"]["default"], "")
