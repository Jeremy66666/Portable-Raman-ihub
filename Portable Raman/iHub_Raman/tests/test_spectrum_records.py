"""Measurement-only integration checks. Reads archived files, without USB access."""
import json
import os
from pathlib import Path
import unittest

from raman import calibration, focus
from raman.plot import peaks
from raman.spectrum_data import display_values, load_frame, reference_proposal
from raman.workflow import AXIS


class ArchiveReview(unittest.TestCase):
    def test_station_trace_uses_its_own_dark(self):
        path=Path(os.environ.get("RAMAN_RECORDS",Path(__file__).resolve().parents[2]/"sessions"))
        folder=path/os.environ.get("RAMAN_Z_RECORD", "archived_z_search")
        if not folder.is_dir():
            self.skipTest("Set RAMAN_RECORDS to the local measurements folder.")
        dark=load_frame(folder/"dark.json")
        self.assertEqual(dark["phase"],"dark")
        self.assertEqual(display_values(dark,True)[1],"Dark")
        files=list(folder.glob("focus_*.json"))
        self.assertEqual(len(files),108)
        for file in files:
            frame=load_frame(file)
            self.assertIs(frame["simulated"],False)
            raw=json.loads(file.read_text())["counts"]
            subtracted,label=display_values(frame,True)
            self.assertEqual(label,"Dark subtracted")
            self.assertEqual(subtracted,[v-d for v,d in zip(raw,dark["counts"])])
            self.assertEqual(display_values(frame,False)[0],raw)
            self.assertEqual(frame["shift_cm_1"],dark["shift_cm_1"])
            self.assertFalse(focus.measure(AXIS,raw,dark["counts"]).detected)
            with self.assertRaises(ValueError):
                reference_proposal(frame,True)

    def test_viewer_review_preserves_pixels_and_axis(self):
        filename=os.environ.get("RAMAN_VIEWER_SI")
        if not filename:
            self.skipTest("Set RAMAN_VIEWER_SI to the ten-frame Viewer reference.")
        frame=load_frame(filename)
        axis=frame["shift_cm_1"].copy()
        counts=frame["counts"].copy()
        self.assertEqual(display_values(frame,True),display_values(frame,False))
        proposal=reference_proposal(frame,False)
        adjusted=calibration.apply_axis(AXIS,proposal)
        selected=peaks(counts,axis,(480,560))
        self.assertEqual(selected[0][0],169)
        # A fixed numerical window samples different pixels after calibration.
        shift=proposal["offset_cm_1"]
        self.assertEqual(selected,peaks(counts,adjusted,(480+shift,560+shift)))
        self.assertAlmostEqual(adjusted[169],520.6,places=5)
        self.assertAlmostEqual(reference_proposal(frame,True)["peak_cm_1"],514.34,delta=.1)
        self.assertEqual(frame["shift_cm_1"],axis)
        self.assertEqual(frame["counts"],counts)
