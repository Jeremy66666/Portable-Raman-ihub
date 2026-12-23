"""Optional checks against real Viewer records. No USB or generated spectra."""
import json
import os
from pathlib import Path
import unittest

from raman.analysis import fit_peak, read_viewer_csv


class ViewerRecords(unittest.TestCase):
    def record(self, name):
        folder = os.environ.get("RAMAN_VIEWER_RECORDS")
        if not folder or not (Path(folder) / name).is_file():
            self.skipTest("Set RAMAN_VIEWER_RECORDS to the folder containing the archived CSV.")
        return read_viewer_csv(Path(folder) / name)

    def test_silicon_export(self):
        frame = self.record("Si_1s_50mw_10Cycle_Portable.csv")
        self.assertEqual(frame["frame_count"], 10)
        self.assertEqual(frame["source_nm"], 785.)
        self.assertTrue(frame["dark_subtracted"])
        self.assertEqual(frame["measured_at"], "2026-01-20 15:48:52")
        self.assertLess(frame["axis_residual_header"], 1.e-6)
        axis, counts = frame["shift_cm_1"], frame["counts"]
        self.assertEqual(len(axis), 2048)
        self.assertAlmostEqual(axis[169], 514.523915377353, places=10)
        self.assertAlmostEqual(counts[169], 24931.6, places=4)
        self.assertGreater(frame["max_counts"][169], counts[169])
        for method, center, width in (("Gaussian", 514.378, 8.119),
                                      ("Lorentzian", 514.339, 7.509)):
            fit = fit_peak(axis, counts, 490., 540., method)
            self.assertAlmostEqual(fit["center"], center, places=2)
            self.assertAlmostEqual(fit["fwhm"], width, places=2)
            self.assertGreater(fit["r_squared"], .99)
            self.assertTrue(all(490 <= shift <= 540 for shift, _ in fit["fitted"]))
            json.dumps(fit, allow_nan=False)
        with self.assertRaises(ValueError):
            fit_peak(axis, counts, 512., 518., "Lorentzian")

    def test_spreadsheet_rounding(self):
        frame = self.record("2025_12_09 11_16_48.csv")
        self.assertEqual(frame["frame_count"], 1)
        self.assertGreater(frame["axis_residual_header"], .9)
        self.assertEqual(frame["shift_cm_1"][0], 57.42448267)
        self.assertLess(min(frame["counts"]), 0)

    def test_raw_saturation(self):
        frame = self.record("2025_09_10 14_27_57_30s_r6g.csv")
        self.assertFalse(frame["dark_subtracted"])
        self.assertTrue(frame["saturated_pixels"])
        self.assertEqual(max(frame["counts"]), 65535.)
