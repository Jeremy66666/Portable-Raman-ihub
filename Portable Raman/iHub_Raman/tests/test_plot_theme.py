"""Check the displayed Tk canvas, including overlays, without opening USB."""
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from raman.plot import Chart, SPECTRUM_BLUE


class ChartThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.addClassCleanup(cls.root.destroy)

    def setUp(self):
        self.chart = Chart(self.root)
        self.addCleanup(self.chart.destroy)
        self.enterContext(patch.object(self.chart, "winfo_width", return_value=820))
        self.enterContext(patch.object(self.chart, "winfo_height", return_value=450))

    def assert_theme(self, blue_trace):
        c = self.chart
        self.assertEqual(c.winfo_rgb(c["background"]), c.winfo_rgb("white"))
        colored = []
        for item in c.find_all():
            if c.type(item) == "text":
                font = c.itemcget(item, "font")
                self.assertEqual(c.tk.call("font", "actual", font, "-family"), "Times New Roman")
                self.assertEqual(c.tk.call("font", "actual", font, "-weight"), "normal")
            options = ("fill", "outline") if c.type(item) in ("oval", "rectangle") else ("fill",)
            for key in options:
                value = c.itemcget(item, key)
                if value and len(set(c.winfo_rgb(value))) > 1:
                    colored.append((c.type(item), key, value))
        self.assertEqual(colored, [("line", "fill", SPECTRUM_BLUE)] if blue_trace else [])

    def test_spectrum_with_annotations_and_mouse_probe(self):
        for kind in ("Acquisition", "Simulation", "Saved simulation"):
            with self.subTest(kind=kind):
                self.chart.update_frame(dict(phase="point", counts=[3000]*2048), kind, [])
                self.chart.markers = [(374, 80)]
                self.chart.render()
                self.chart.probe(SimpleNamespace(x=420, y=200))
                self.assertTrue(self.chart.find_withtag("cursor"))
                self.assert_theme(True)

    def test_clipping_title_for_live_and_older_saved_xy(self):
        for n in (1, 10, 11, 0):
            frame = dict(phase="point", xy_index=2, saturated=bool(n),
                         saturated_pixels=list(range(n)), counts=[65535]*n + [3000]*(2048-n))
            for kind in ("Saved", "Acquisition"):
                if kind == "Acquisition":
                    frame["saturation_warning"] = n > 10
                self.chart.update_frame(frame, kind, [])
                self.chart.render()
                texts = [self.chart.itemcget(i, "text") for i in self.chart.find_all()
                         if self.chart.type(i) == "text"]
                title = next(t for t in texts if "XY 2" in t)
                self.assertEqual("SATURATED" in title, n > 10)

    def test_empty_dark_and_focus_charts_are_monochrome(self):
        self.chart.render()
        self.assert_theme(False)
        self.chart.update_frame(dict(phase="dark", counts=[300]*2048), "Dark reference", [])
        self.assert_theme(False)
        self.chart.update_frame(dict(phase="fine", counts=[3000]*2048), "Simulation",
                                [(3.97, 20), (4.0, 40), (4.03, 20)])
        self.chart.switch(True)
        self.chart.probe(SimpleNamespace(x=420, y=200))
        self.assert_theme(False)
