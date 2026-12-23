import unittest
from station import parse_plan
from raman.workflow import DEMO, DemoStage, DemoSensor
from raman.plot import peaks, nice_scale


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.values = dict(nx="4", ny="5", dx="0.04", dy="-0.08",
                           radius="0.08", clearance="3.5",
                           Xlo="1", Xhi="10", Ylo="1", Yhi="10", Zlo="1", Zhi="9")
        self.rows = {a:dict(mm=v,homed=True) for a,v in DEMO.origin.items()}

    def test_line_restricts_unselected_axis(self):
        xs = list(parse_plan(self.values,self.rows,"X").grid())
        ys = list(parse_plan(self.values,self.rows,"Y").grid())
        self.assertEqual(len(xs),4)
        self.assertEqual(len(ys),5)
        self.assertTrue(all(y==8 for x,y in xs))
        self.assertTrue(all(x==6 for x,y in ys))
        self.assertEqual(len(list(parse_plan(self.values,self.rows).grid())),20)

    def test_reject_unhomed_or_invalid(self):
        for axis in ("X","Y",None):
            with self.assertRaises(ValueError):
                parse_plan(dict(self.values,Zlo=""),self.rows,axis)
            with self.assertRaises(ValueError):
                parse_plan(self.values,dict(self.rows,Z={"homed":False}),axis)

    def test_grid_and_lines_use_the_same_automatic_focus_score(self):
        for axis in (None,"X","Y"):
            self.assertEqual(parse_plan(self.values,self.rows,axis).focus_mode,"multi_metric")

    def test_local_peak_summary(self):
        stage=DemoStage(DEMO)
        spectrum=DemoSensor(stage).capture(dark=False)
        from raman.workflow import AXIS
        strongest=[AXIS[i] for i,delta in peaks(spectrum)[:2]]
        self.assertAlmostEqual(strongest[0],1002,delta=4.)
        self.assertAlmostEqual(strongest[1],1580,delta=4.)
        self.assertEqual(peaks([10]*2048),[])

    def test_scale_encloses_data(self):
        for lo,hi in [(0,1),(256,1080),(3780,6385),(4.02,4.04)]:
            bottom,top,step=nice_scale(lo,hi,7)
            self.assertLessEqual(bottom,lo)
            self.assertGreaterEqual(top,hi)
            self.assertGreater(step,0)
