"""No external effects. Hardware, wall clock delays and transfer clients are replaced."""
import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from raman import workflow as w
from raman.controller import Controller
from raman.ihub import schema, Request
from raman import transfer


class FastCancel(threading.Event):
    def wait(self, timeout=None):
        return self.is_set()


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.folder = self.base/w.session_id()
        self.plan = replace(w.DEMO,nx=1,ny=1)
        self.cancel = FastCancel()
        self.ctl = Controller(self.base)
        self.ctl.cancel = self.cancel
        self.stage = w.DemoStage(self.plan)
        self.sensor = w.DemoSensor(self.stage)
        self.sensor.info.update(model=w.ID[0], serial=w.ID[1], laser_enabled=False,
                                adc_bits=16,pixels=2048)
        self.ctl.usb = dict(usb_ok=True, axes={a:dict(r,homed=True,moving=False)
                                              for a,r in self.stage.check_ready().items()})
        self.ctl.last_probe = time.monotonic()

    def run_mock(self):
        w.acquire(self.folder, self.plan,False,self.cancel, self.ctl.report,
                  hardware=(self.stage,self.sensor))

    def test_full_simulation_and_trajectory(self):
        with patch("raman.workflow.Kinesis",side_effect=AssertionError), \
             patch("raman.workflow.Spectrometer",side_effect=AssertionError), \
             patch("raman.transfer.upload",side_effect=AssertionError) as upload:
            self.ctl.simulate()
            self.ctl.thread.join(5)
            self.assertEqual(self.ctl.snapshot()['state'],'SIMULATED')
            upload.assert_not_called()
        p = self.base/"simulation"/self.ctl.state["session_id"]
        self.assertEqual(len(list(p.glob("focus_*.json"))),40)
        pts = [json.loads(f.read_text(encoding='utf-8'))['position_mm']
               for f in sorted(p.glob("point_*.json"))]
        self.assertEqual([(r['X'],r['Y']) for r in pts],list(w.DEMO.grid()))
        for r in pts:
            self.assertAlmostEqual(r['Z'],4.02,delta=.011)
        self.assertEqual(len((p/'spectra.csv').read_text().splitlines()),8193)
        with self.assertRaises(transfer.TransferError):
            transfer._files(p)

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
        self.assertEqual(seq[0],"dark")
        self.assertEqual(seq.count("shot"),11)
        self.assertEqual(self.stage.pos['Z'],self.plan.clearance)
        self.assertEqual(len(transfer._files(self.folder)),14)

    def test_flat_low_and_edge_rejection(self):
        for levels in ([300]*5,[1,1,3,1,1],[300,200,100,50,0]):
            for coarse in (True,False):
                with self.assertRaises(RuntimeError):
                    w.choose([(z,v,2) for z,v in enumerate(levels)],coarse)

    def test_silicon_focus_rejects_the_stronger_interfering_peak(self):
        with patch("raman.workflow.Kinesis",side_effect=AssertionError), \
             patch("raman.workflow.Spectrometer",side_effect=AssertionError), \
             patch("raman.transfer.upload",side_effect=AssertionError):
            self.ctl.simulate("silicon")
            self.ctl.thread.join(8)
        status = self.ctl.snapshot()
        self.assertEqual(status["state"],"SIMULATED",status)
        p = self.base/"simulation"/status["session_id"]
        meta = json.loads((p/"completion.json").read_text())
        self.assertEqual((meta["focus_count"],meta["point_count"]),(40,4))
        self.assertEqual(meta["plan"]["focus_mode"],"silicon")
        interfering = json.loads((p/"focus_0002.json").read_text())
        for f in p.glob("point_*.json"):
            point = json.loads(f.read_text(encoding="utf-8"))
            self.assertTrue(point["silicon"]["detected"])
            self.assertTrue(point["simulated"])
            self.assertLess(max(point["counts"]), max(interfering["counts"]))
            self.assertGreater(point["score"],interfering["score"])
            self.assertAlmostEqual(point["position_mm"]["Z"],4.02,places=5)

    def test_no_silicon_never_falls_back_to_unrelated_peaks(self):
        self.plan = replace(self.plan,focus_mode="silicon")
        with self.assertRaisesRegex(RuntimeError,"No resolved silicon"):
            self.run_mock()
        self.assertEqual(len(list(self.folder.glob("focus_*.json"))),5)
        self.assertFalse((self.folder/"completion.json").exists())

    def test_loss_of_silicon_on_repeat_is_a_failure(self):
        self.plan = replace(self.plan,focus_mode="silicon")
        base = w.SiliconDemoSensor(self.stage)
        calls = []
        def capture(*, dark):
            calls.append(dark)
            if not dark and calls.count(False)==11:
                return [3800]*2048
            return base.capture(dark=dark)
        self.sensor.capture=capture
        with self.assertRaisesRegex(RuntimeError,"Repeat signal"):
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
            self.ctl.start(self.ctl.approve(self.plan))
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
        self.plan = w.DEMO
        self.sensor.capture=lambda *,dark:[3800]*2048
        with self.assertRaisesRegex(RuntimeError,'too weak'):
            self.run_mock()
        self.assertEqual(self.stage.pos["X"],self.plan.origin["X"])
        self.assertFalse((self.folder/"completion.json").exists())

    def test_cancel_while_collecting(self):
        def report(**kwargs):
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
        code=self.ctl.approve(self.plan)
        with self.assertRaises(RuntimeError):
            self.ctl.simulate()
        with self.assertRaises(RuntimeError):
            self.ctl.start("R-XXXXXXXXXX")
        with patch("raman.workflow.Kinesis",return_value=self.stage), \
             patch("raman.workflow.Spectrometer",return_value=self.sensor), \
             patch("raman.transfer.upload",side_effect=RuntimeError('offline')) as upload:
            result=self.ctl.start(code)
            self.ctl.thread.join(4)
            self.assertEqual(self.ctl.snapshot()['state'],"UPLOAD_PENDING")
            upload.assert_called_once()
            folder=self.base/result['session_id']
            self.assertTrue((folder/"completion.json").exists())
            with self.assertRaises(RuntimeError):
                self.ctl.start(code)
        with patch("raman.transfer.upload",return_value=dict(task_id="abc",status="SUCCEEDED",
                   destination=transfer.DESTINATION+"mock.zip")):
            self.ctl.retry(folder)
            self.ctl.thread.join(4)
            self.assertEqual(self.ctl.snapshot()['state'],"SUCCEEDED")

    def test_revocation_expiry_and_homing(self):
        code=self.ctl.approve(self.plan)
        self.ctl.stop()
        with self.assertRaises(RuntimeError):
            self.ctl.start(code)
        code=self.ctl.approve(self.plan)
        with patch('raman.controller.time.monotonic',return_value=time.monotonic()+320):
            with self.assertRaises(RuntimeError):
                self.ctl.start(code)
        self.ctl.usb['axes']['Z']['homed']=False
        with self.assertRaises(RuntimeError):
            self.ctl.approve(self.plan)

    def test_ihub_schema_rejects_position_or_power(self):
        self.assertEqual(set(schema()['capabilities']['Portable_Raman']['endpoints']),
                          {'get_status','simulate','start_scan','stop_scan'})
        with self.assertRaises(ValueError):
            Request(run_code="R-12345678AB",z=8,power='HIGH')
