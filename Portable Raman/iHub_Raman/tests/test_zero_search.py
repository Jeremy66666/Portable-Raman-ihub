"""From-zero sample-independent search through the acquisition loop, using only test doubles."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from raman import workflow as w
from raman.zero_focus import ZeroPlan, ZERO_DEMO
from raman import transfer
from tests.test_workflow import FastCancel


class Stage(w.DemoStage):
    def __init__(self, plan):
        super().__init__(plan)
        self.moves = []
        self.home_calls = 0

    def check_ready(self):
        rows = super().check_ready()
        for row in rows.values():
            row.update(homed=True, moving=False, enabled=True, status_bits=0x90300500,
                       counts=round(row["mm"] * w.COUNTS_PER_MM), faults=[], age_ms=10)
        return rows

    def home_for_focus(self, reviewed, verify_off, *, diagnostics):
        if self.moves or self.home_calls:
            raise AssertionError("Expected exactly one Z Home before all moves")
        verify_off()
        self.home_calls += 1
        self.pos["Z"] = 0.
        return self.check_ready()

    def move(self, axis, target):
        self.moves.append((axis, target))
        return super().move(axis, target)


class Detector(w.DemoSensor):
    """Exercise the trajectory and abort paths without a material-specific band."""
    def __init__(self, stage, case):
        super().__init__(stage)
        self.info.update(model=w.ID[0], serial=w.ID[1], laser_enabled=False,
                         adc_bits=16, pixels=len(w.AXIS))
        self.case = case
        self.lights = []
        self.fine_frames = 0
        self.last_steps = []
        self.profile = [math.exp(-.5*((x-1002)/5)**2) for x in w.AXIS]

    def verify_off(self):
        if self.info["laser_enabled"]:
            raise AssertionError("Unexpected laser-enable state")

    def capture(self, *, dark):
        if self.stage.home_calls != 1:
            raise AssertionError("Capture before Z Home")
        if dark:
            return [3800]*len(w.AXIS)
        z = self.stage.pos["Z"]
        self.lights.append(z)
        if self.case == "drift":
            self.stage.pos["X"] += .005
        if self.case == "saturated":
            return [65535]*len(w.AXIS)
        center = 1.2 if self.case == "edge" else .654
        peak = 1500*math.exp(-((z-center)/.038)**2)
        if self.case == "spike":
            peak = 1500 if abs(z-.64) < .0001 else 0
        if self.case == "missing" or (self.case == "lost repeat" and self.fine_frames >= 11):
            peak = 0
        return [3800 + round(peak * strength) for strength in self.profile]


class ZeroSearchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(w, "Kinesis", side_effect=AssertionError("Unexpected USB")))
        self.enterContext(patch.object(w, "Spectrometer", side_effect=AssertionError("Unexpected USB")))
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.plan = ZeroPlan(origin=dict(X=0., Y=0., Z=0.), maximum=1.2, step=.04)

    def acquire(self, case):
        self.folder = self.base / w.session_id()
        self.stage = Stage(self.plan)
        self.sensor = Detector(self.stage, case)
        self.phases = []
        cancel = FastCancel()

        def report(**event):
            if "frame" in event:
                phase = event["frame"]["phase"]
                self.phases.append(phase)
                if phase == "fine":
                    self.sensor.fine_frames += 1
                if case == "cancel" and phase == "coarse":
                    cancel.set()

        w.acquire(self.folder, self.plan, False, cancel, report, hardware=(self.stage, self.sensor),
                  reviewed_home={"counts": {axis: 0 for axis in "XYZ"}})

    def test_sweep_from_home_holds_the_confirmed_repeat_position(self):
        self.acquire("normal")
        self.assertEqual(self.stage.home_calls, 1)
        self.assertEqual(self.sensor.lights[0], 0)
        self.assertEqual(self.phases, ["coarse"]*31 + ["fine"]*11 + ["point"])
        for count, z in zip(self.plan.coarse_counts(), self.sensor.lights[:31]):
            self.assertAlmostEqual(z, count / w.COUNTS_PER_MM, delta=.00004)
        self.assertTrue(all(a == "Z" and 0 <= z <= 1.2 for a, z in self.stage.moves))
        self.assertEqual(self.stage.pos, dict(X=0., Y=0., Z=self.sensor.lights[-1]))
        result = json.loads((self.folder/"completion.json").read_text(encoding="utf-8"))
        self.assertEqual(result["plan"]["focus_mode"], "multi_metric")
        summary = result["zero_search"]
        self.assertEqual(summary["final_z_mm"], summary["confirmed_z_mm"])
        self.assertAlmostEqual(self.plan.clearance * w.COUNTS_PER_MM, 35)
        self.assertAlmostEqual(summary["confirmed_z_mm"], .654, delta=.01)
        self.assertLess(0., summary["first_detection_mm"])
        self.assertLess(summary["first_detection_mm"], summary["confirmed_z_mm"])
        self.assertAlmostEqual(self.sensor.lights[-1], summary["confirmed_z_mm"], delta=.0011)
        self.assertEqual((result["focus_count"], result["point_count"]), (42, 1))
        self.assertEqual(len(list(self.folder.glob("focus_*.json"))), 42)
        self.assertTrue((self.folder/"point_0001.json").is_file())
        self.assertGreater((self.folder/"z_search.csv").stat().st_size, 0)
        self.assertIn(self.folder/"z_search.csv", transfer._files(self.folder))

    def test_bounded_sample_grid_and_operator_limits(self):
        plan=ZERO_DEMO.validate()
        self.assertEqual(plan.focus_mode, "multi_metric")
        coarse=plan.coarse_counts()
        self.assertEqual(len(coarse),249)
        self.assertEqual(plan.exposure_count,261)
        self.assertGreaterEqual(coarse[0]/w.COUNTS_PER_MM,.1)
        self.assertLessEqual(coarse[-1]/w.COUNTS_PER_MM,10.)
        self.assertTrue(all(x<y for x,y in zip(coarse,coarse[1:])))
        from dataclasses import replace
        for change in (dict(maximum=0),dict(maximum=21),dict(maximum=float("nan")),
                       dict(start=.001),dict(start=10),dict(step=.001),dict(step=.2),
                       dict(maximum=.11),dict(maximum=20,step=.02),
                       dict(origin=dict(X=0,Y=0,Z=4))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(plan,**change).validate()

    def test_first_light_is_at_requested_start_and_no_motion_after_repeat(self):
        self.plan=ZeroPlan(dict(X=0.,Y=0.,Z=0.),1.2,start=.1)
        self.acquire("normal")
        self.assertAlmostEqual(self.sensor.lights[0],.1,delta=.00004)
        self.assertTrue(all(.1<=z<=1.2 for z in self.sensor.lights))
        self.assertEqual(self.stage.moves[-1],("Z",self.sensor.lights[-1]))
        self.assertEqual(len(self.sensor.lights),self.plan.exposure_count)

    def test_unconfirmed_peaks_or_invalid_readings_never_complete(self):
        for case in ("missing", "spike", "edge", "saturated", "lost repeat", "drift", "cancel"):
            with self.subTest(case=case):
                with self.assertRaises((RuntimeError, InterruptedError)):
                    self.acquire(case)
                self.assertFalse((self.folder/"completion.json").exists())
                self.assertTrue((self.folder/"incomplete.json").is_file())
                self.assertTrue(all(a == "Z" and 0 <= z <= 1.2 for a, z in self.stage.moves))
                if case in ("saturated", "drift", "cancel"):
                    self.assertEqual(self.sensor.lights, [0.])
                if case == "lost repeat":
                    self.assertEqual(self.sensor.fine_frames, 11)
