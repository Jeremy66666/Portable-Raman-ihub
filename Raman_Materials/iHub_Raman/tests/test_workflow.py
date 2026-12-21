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
            with self.assertRaises(RuntimeError):
                w.choose([(z,v,2) for z,v in enumerate(levels)],True)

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
