"""Checks from original C15471 exports. No generated spectra or device access.

RAMAN_VIEWER_SI points to the January 20 ten-frame silicon Viewer CSV.
RAMAN_RECORDS optionally selects the station's existing sessions directory.
"""
import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from raman import calibration


class CalibrationRecords(unittest.TestCase):
    def setUp(self):
        self.base = json.loads(Path(calibration.__file__).with_name("axis.json").read_text())
        self.records = Path(os.environ.get("RAMAN_RECORDS", Path(__file__).resolve().parents[2]/"sessions"))

    def silicon(self):
        filename = os.getenv("RAMAN_VIEWER_SI")
        if not filename:
            self.skipTest("Set RAMAN_VIEWER_SI to the archived silicon Viewer CSV.")
        with Path(filename).open(encoding="utf-8-sig", newline="") as fp:
            reader = csv.reader(fp)
            meta = {}
            for row in reader:
                if row and row[0] == "Ramanshift[cm-1]":
                    break
                if len(row) >= 2:
                    meta[row[0]] = row[1]
            columns = list(zip(*(map(float, row) for row in reader if row)))
        self.assertTrue(meta["Dark name"])
        self.assertEqual(float(meta["Source wave length"]), 785.)
        self.assertEqual(len(columns), 11)
        self.assertEqual(len(columns[0]), len(self.base))
        return columns[0], columns[1:]

    def test_reference_and_recalibration(self):
        axis, frames = self.silicon()
        self.assertLess(max(abs(a-b) for a, b in zip(axis, self.base)), 1.e-6)
        for frame in frames:
            proposal = calibration.propose(axis, frame, None)
            self.assertAlmostEqual(proposal["peak_cm_1"], 514.523915377353)
            self.assertAlmostEqual(proposal["excitation_nm"], 784.625755, places=5)
            corrected = calibration.apply_axis(self.base, proposal)
            self.assertAlmostEqual(corrected[169], 520.6, places=5)
            updated = calibration.propose(corrected, frame, None)
            self.assertAlmostEqual(updated["offset_cm_1"], proposal["offset_cm_1"], places=5)
            with self.assertRaises(ValueError):
                calibration.apply_axis(corrected, updated)
            fit = calibration.propose(axis, frame, None, fit=True)
            self.assertEqual(fit["method"], "Lorentzian")
            self.assertAlmostEqual(fit["peak_cm_1"], 514.34, delta=.2)
            self.assertAlmostEqual(fit["peak_cm_1"]+fit["offset_cm_1"], 520.6, places=5)

    def test_isolated_profile_storage(self):
        axis, frames = self.silicon()
        proposal = calibration.propose(axis, frames[0], None)
        with TemporaryDirectory() as temp:
            path = Path(temp)/"profile.json"
            self.assertIsNone(calibration.load_profile(path, "archive"))
            saved = calibration.save_profile(path, "archive", proposal, "Archive test")
            self.assertEqual(calibration.load_profile(path, "archive"), saved)
            self.assertIsNone(calibration.load_profile(path, "other"))
            calibration.reset_profile(path, "other")
            self.assertEqual(calibration.load_profile(path, "archive"), saved)
            calibration.reset_profile(path, "archive")
            self.assertIsNone(calibration.load_profile(path, "archive"))
        self.assertEqual(calibration.apply_axis(self.base, None), self.base)

    def test_reject_weak_records(self):
        folder = self.records/os.environ.get("RAMAN_Z_RECORD", "archived_z_search")
        if not folder.is_dir():
            self.skipTest("Original incomplete Z search unavailable.")
        dark = json.loads((folder/"dark.json").read_text(encoding="utf-8"))
        self.assertIs(dark["simulated"], False)
        frames = list(folder.glob("focus_*.json"))
        self.assertEqual(len(frames), 108)
        for path in frames:
            frame = json.loads(path.read_text(encoding="utf-8"))
            self.assertIs(frame["simulated"], False)
            with self.assertRaisesRegex(ValueError, "too weak"):
                calibration.propose(dark["shift_cm_1"], frame["counts"], dark["counts"])
